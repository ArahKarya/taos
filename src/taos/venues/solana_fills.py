"""Fill swap Solana dari metadata transaksi (F7-3, #134): sumber kebenaran fill, bukan quote.

Token SPL: jumlah dari `uiTokenAmount.amount` (string bilangan bulat) + `decimals`, eksak.
`uiAmount`/`uiAmountString` tidak pernah dibaca (aturan #3).

SOL (`NATIVE_MINT`) untuk owner =
  perubahan lamport akun owner
  + fee (bila owner fee payer; fee dilaporkan terpisah)
  + perubahan JUMLAH token akun WSOL milik owner yang tercantum di token balances
  + sewa akun token milik owner yang DIBIAYAI owner sendiri (`rent_lamports`).
Sewa hanya dihitung dari instruksi ter-parse: `system.createAccount` dengan `source` = owner
(sewa terkunci) dan `spl-token.closeAccount` dengan `destination` = owner (sewa kembali; untuk
WSOL hanya bagian di luar jumlah token). Sewa yang dibayar pihak lain tidak pernah dikreditkan
ke owner. Batas yang diketahui: ATA yang dibuat lewat jalur pra-danai (transfer + allocate +
assign, bukan createAccount) tidak dikenali sebagai sewa, sehingga sewa itu terbaca sebagai
pengeluaran SOL (konservatif). Akun WSOL sementara yang dibuat dan ditutup di transaksi yang
sama tidak tercantum di token balances dan sudah tercermin di lamport owner.

Transaksi gagal (`meta.err`): semua efek dibatalkan kecuali fee, jadi delta = 0 di luar fee,
`failed` = True, dan `fee_lamports`/`fee_sol` tetap harus dibukukan pemanggil.
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import cast

from taos.venues.solana_codec import (
    NATIVE_MINT,
    SOL_DECIMALS,
    SolanaRpcError,
    malformed,
    raw_amount,
    strict_int,
    to_decimal,
)

Json = dict[str, object]
_TOKEN_PROGRAMS = frozenset({"spl-token", "spl-token-2022"})


@dataclass(frozen=True)
class SwapAmounts:
    signature: str
    slot: int
    input_spent: Decimal
    output_received: Decimal
    fee_lamports: int

    @property
    def fee_sol(self) -> Decimal:
        return to_decimal(self.fee_lamports, SOL_DECIMALS)


@dataclass(frozen=True)
class TxBalanceChanges:
    """Perubahan saldo owner per mint (bertanda, eksak), di luar fee jaringan dan sewa akun."""

    signature: str
    slot: int
    owner: str
    fee_lamports: int
    fee_payer_is_owner: bool
    err: str | None
    deltas: Mapping[str, Decimal]
    rent_lamports: int  # sewa dibiayai owner: + terkunci, - dilepas ke owner

    @property
    def failed(self) -> bool:
        return self.err is not None

    @property
    def fee_sol(self) -> Decimal:
        """Fee jaringan (SOL). Terbayar juga oleh transaksi gagal: selalu bukukan."""
        return to_decimal(self.fee_lamports, SOL_DECIMALS)

    def swap(self, input_mint: str, output_mint: str) -> SwapAmounts:
        for mint in (input_mint, output_mint):
            if mint not in self.deltas:
                raise ValueError(f"mint {mint} was not requested from fills_from_transaction")
        if self.err is not None:
            raise ValueError(f"transaction {self.signature} failed: {self.err}")
        spent, received = -self.deltas[input_mint], self.deltas[output_mint]
        if spent <= 0 or received <= 0:
            raise ValueError(f"transaction {self.signature} is not a swap {input_mint}->"
                             f"{output_mint} for {self.owner}")  # fmt: skip
        return SwapAmounts(self.signature, self.slot, spent, received, self.fee_lamports)


@dataclass(frozen=True)
class _TokenRow:
    index: int
    mint: str
    amount: int
    decimals: int


@dataclass(frozen=True)
class _Tx:
    keys: list[str]
    pre: list[int]
    post: list[int]
    pre_tok: dict[int, _TokenRow]
    post_tok: dict[int, _TokenRow]


def fills_from_transaction(
    tx: object, owner: str, mints: Iterable[str], *, signature: str
) -> TxBalanceChanges:
    """Jumlah yang benar-benar dieksekusi untuk `owner` dari `getTransaction` (jsonParsed).

    `signature` wajib sama dengan `transaction.signatures[0]` (transaksi yang diminta)."""
    try:
        return _changes(cast("Json", tx), owner, tuple(mints), signature)
    except SolanaRpcError:
        raise
    except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
        raise malformed(f"transaction: {type(exc).__name__} {exc}") from None


def _changes(tx: Json, owner: str, mints: tuple[str, ...], signature: str) -> TxBalanceChanges:
    meta_value, transaction = tx["meta"], cast("Json", tx["transaction"])
    if not isinstance(meta_value, dict):
        raise malformed("transaction meta missing")
    meta = cast("Json", meta_value)
    actual = str(cast("list[object]", transaction["signatures"])[0])
    if actual != signature:
        raise malformed(f"transaction signature {actual} != requested {signature}")
    data = _parse(transaction, meta, owner)
    fee, err = strict_int(meta["fee"], "fee"), meta.get("err")
    payer = data.keys[0] == owner
    rent = 0 if err is not None else _owner_rent(tx, meta, owner, data)
    deltas = {mint: _delta(mint, owner, data, (fee if payer else 0) + rent) for mint in mints}
    return TxBalanceChanges(
        signature=actual, slot=strict_int(tx["slot"], "slot"), owner=owner, fee_lamports=fee,
        fee_payer_is_owner=payer, err=None if err is None else json.dumps(err, sort_keys=True),
        deltas=deltas, rent_lamports=rent,
    )  # fmt: skip


def _parse(transaction: Json, meta: Json, owner: str) -> _Tx:
    message = cast("Json", transaction["message"])
    raw_keys = cast("list[object]", message["accountKeys"])
    keys = [str(cast("Json", k)["pubkey"]) if isinstance(k, dict) else str(k) for k in raw_keys]
    return _Tx(
        keys=keys,
        pre=_lamports(meta, "preBalances", len(keys)),
        post=_lamports(meta, "postBalances", len(keys)),
        pre_tok=_token_rows(meta, "preTokenBalances", owner),
        post_tok=_token_rows(meta, "postTokenBalances", owner),
    )


def _lamports(meta: Json, name: str, count: int) -> list[int]:
    values = [strict_int(v, name) for v in cast("list[object]", meta[name])]
    if len(values) != count:
        raise malformed(f"{name} has {len(values)} entries for {count} accounts")
    return values


def _token_rows(meta: Json, name: str, owner: str) -> dict[int, _TokenRow]:
    rows: dict[int, _TokenRow] = {}
    for entry in cast("list[Json]", meta.get(name) or []):
        if entry.get("owner") != owner:
            continue
        ui = cast("Json", entry["uiTokenAmount"])
        index = strict_int(entry["accountIndex"], "accountIndex")
        rows[index] = _TokenRow(index, str(entry["mint"]), raw_amount(ui["amount"], name),
                                strict_int(ui["decimals"], "decimals"))  # fmt: skip
    return rows


def _delta(mint: str, owner: str, data: _Tx, sol_add_back: int) -> Decimal:
    rows = [r for r in (*data.pre_tok.values(), *data.post_tok.values()) if r.mint == mint]
    raw = sum(r.amount for r in data.post_tok.values() if r.mint == mint) - sum(
        r.amount for r in data.pre_tok.values() if r.mint == mint)  # fmt: skip
    if mint != NATIVE_MINT:
        return to_decimal(raw, rows[0].decimals) if rows else Decimal(0)
    index = data.keys.index(owner)
    native = data.post[index] - data.pre[index]
    return to_decimal(native + raw + sol_add_back, SOL_DECIMALS)


def _instructions(tx: Json, meta: Json) -> list[Json]:
    message = cast("Json", cast("Json", tx["transaction"])["message"])
    found = list(cast("list[object]", message.get("instructions") or []))
    for group in cast("list[Json]", meta.get("innerInstructions") or []):
        found += cast("list[object]", group.get("instructions") or [])
    return [cast("Json", i) for i in found if isinstance(i, dict)]


def _owner_rent(tx: Json, meta: Json, owner: str, data: _Tx) -> int:
    """Sewa akun token milik owner yang dibiayai/dikembalikan ke lamport owner."""
    addresses = {data.keys[i]: i for i in {*data.pre_tok, *data.post_tok}}
    rent = 0
    for ix in _instructions(tx, meta):
        parsed, program = ix.get("parsed"), ix.get("program")
        if not isinstance(parsed, dict):
            continue
        kind, info = cast("Json", parsed).get("type"), cast("Json", cast("Json", parsed)["info"])
        if program == "system" and kind == "createAccount" and info.get("source") == owner:
            if info.get("newAccount") in addresses:
                rent += strict_int(info.get("lamports"), "createAccount lamports")
        elif program in _TOKEN_PROGRAMS and kind == "closeAccount":
            index = addresses.get(str(info.get("account")))
            if index is not None and info.get("destination") == owner:
                rent -= _refunded_rent(index, data)
    return rent


def _refunded_rent(index: int, data: _Tx) -> int:
    before = data.pre_tok.get(index)
    wrapped = before.amount if before is not None and before.mint == NATIVE_MINT else 0
    return data.pre[index] - wrapped
