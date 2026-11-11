"""Kebijakan signer: memutuskan apakah transaksi boleh ditandatangani (fail-closed).

Aturan (lihat juga `rules.py`):
- fee payer = wallet signer, dan hanya wallet itu yang menandatangani;
- setiap program tingkat atas ada di `signer.allowed_programs` DAN punya aturan di sini;
- mint input/output terdaftar di `signer.mints` dan konsisten dengan akun transaksi;
- `swap`: tepat satu instruksi route Jupiter exact-in; `in_amount` di data instruksi sama
  dengan yang dinyatakan, `min_out` hasil quote/slippage >= yang dinyatakan;
- `transfer_self`: hanya Compute Budget + transfer SOL ke wallet sendiri, tanpa ALT;
- jumlah masuk <= batas per transaksi dan per hari UTC (unit token, `Decimal`);
- harga compute unit <= batas.

Aturan ALT dan risiko sisa yang diterima: `docs/signer-solana.md`.
"""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from solders.instruction import CompiledInstruction
from solders.pubkey import Pubkey

from taos.config.signer_schema import SignerConfig, SignerMintConfig
from taos.signer import jupiter, jupiter_rules, rules
from taos.signer import programs as p
from taos.signer.protocol import SignContext
from taos.signer.scope import build_scope
from taos.signer.txview import PolicyViolation, TxView

Checker = Callable[[TxView, CompiledInstruction, rules.Scope], rules.Effect]
_CHECKERS: dict[Pubkey, Checker] = {
    p.COMPUTE_BUDGET: rules.check_compute_budget,
    p.SYSTEM: rules.check_system,
    p.ASSOCIATED_TOKEN: rules.check_ata,
    p.TOKEN: rules.check_token,
    p.TOKEN_2022: rules.check_token,
    p.JUPITER_V6: jupiter_rules.check_jupiter,
}
_TRANSFER_SELF_PROGRAMS = frozenset({p.COMPUTE_BUDGET, p.SYSTEM})


class DailyUsage(Protocol):
    """Pemakaian hari UTC ini menurut log keputusan."""

    def signed_amount(self, mint: str) -> Decimal: ...

    def fee_lamports(self) -> int: ...


@dataclass(frozen=True)
class Approval:
    input_mint: str
    in_amount: Decimal  # unit token (mis. SOL, bukan lamport)
    min_out: int  # unit terkecil, dari data route Jupiter (0 untuk transfer_self)
    fee_lamports: int  # fee dasar + fee prioritas + rent ATA, perkiraan atas


def evaluate(
    view: TxView,
    context: SignContext,
    wallet: Pubkey,
    config: SignerConfig,
    usage: DailyUsage,
) -> Approval:
    """Approval bila semua aturan lolos; selain itu PolicyViolation dengan alasannya."""
    _check_signers(view, wallet)
    input_cfg = _mint_config(config, context.input_mint, "input_mint")
    _mint_config(config, context.output_mint, "output_mint")
    _check_purpose_shape(view, context, config)
    scope = build_scope(view, context, wallet, config)
    effects = [_check_instruction(view, ix, scope, config) for ix in view.instructions]
    min_out = _check_effects(effects, context)
    fee = _fee_lamports(effects, view.signature_slots)
    amount = Decimal(context.in_amount).scaleb(-input_cfg.decimals)
    _check_limits(amount, input_cfg, usage.signed_amount(context.input_mint))
    _check_fee_limit(fee, config, usage.fee_lamports())
    return Approval(context.input_mint, amount, min_out, fee)


def precheck_swap(view: TxView, wallet: Pubkey) -> None:
    """Pra-cek murah tanpa jaringan sebelum ALT/quote diambil (review L5); `evaluate` tetap
    memeriksa semuanya lagi."""
    _check_signers(view, wallet)
    routes = [ix for ix in view.instructions if view.program_id(ix) == p.JUPITER_V6]
    if len(routes) != 1:
        raise PolicyViolation("swap transaction must contain exactly one Jupiter route")
    jupiter.decode_route(bytes(routes[0].data))


def _check_signers(view: TxView, wallet: Pubkey) -> None:
    if view.fee_payer != wallet:
        raise PolicyViolation("fee payer is not the signer wallet")
    header = view.message.header
    if header.num_required_signatures != 1 or view.signature_slots != 1:
        raise PolicyViolation("transaction must need exactly one signature (the signer wallet)")
    if header.num_readonly_signed_accounts != 0:
        raise PolicyViolation("fee payer must be writable")


def _mint_config(config: SignerConfig, mint: str, field: str) -> SignerMintConfig:
    for entry in config.mints.values():
        if entry.mint == mint:
            return entry
    raise PolicyViolation(f"{field} is not an allowed mint")


def _check_purpose_shape(view: TxView, context: SignContext, config: SignerConfig) -> None:
    if context.in_amount <= 0:
        raise PolicyViolation("in_amount must be positive")
    if context.purpose == "swap":
        if not config.allow_swap:
            raise PolicyViolation("swap purpose is disabled (signer.allow_swap is false)")
        if context.input_mint == context.output_mint:
            raise PolicyViolation("swap input_mint and output_mint must differ")
        return
    wsol = str(p.WRAPPED_SOL_MINT)
    if context.input_mint != wsol or context.output_mint != wsol:
        raise PolicyViolation("transfer_self must declare the wrapped SOL mint for both sides")
    if view.uses_lookup_tables:
        raise PolicyViolation("transfer_self may not use address lookup tables")


def _check_instruction(
    view: TxView, ix: CompiledInstruction, scope: rules.Scope, config: SignerConfig
) -> rules.Effect:
    program = view.program_id(ix)
    if str(program) not in config.allowed_programs:
        raise PolicyViolation(f"program {program} is not allowed")
    if scope.purpose == "transfer_self" and program not in _TRANSFER_SELF_PROGRAMS:
        raise PolicyViolation(f"program {program} is not allowed in transfer_self")
    checker = _CHECKERS.get(program)
    if checker is None:
        raise PolicyViolation(f"program {program} has no signer policy rule")
    return checker(view, ix, scope)


def _check_effects(effects: list[rules.Effect], context: SignContext) -> int:
    """Jumlah dicocokkan dengan konteks; mengembalikan min_out dari route (0 = transfer_self)."""
    for kind in ("cu_limit", "cu_price"):
        if sum(1 for e in effects if e.kind == kind) > 1:
            raise PolicyViolation(f"duplicate compute budget instruction ({kind})")
    swaps = [e for e in effects if e.kind == "swap"]
    lamports = sum(e.amount for e in effects if e.kind == "lamports")
    if context.purpose == "transfer_self":
        if lamports != context.in_amount:
            raise PolicyViolation("transferred lamports differ from the declared in_amount")
        return 0
    if len(swaps) != 1:
        raise PolicyViolation("swap transaction must contain exactly one Jupiter route")
    swap = swaps[0]
    if swap.amount != context.in_amount:
        raise PolicyViolation("Jupiter in_amount differs from the declared in_amount")
    if swap.min_out < context.min_out_amount:
        raise PolicyViolation("Jupiter minimum output is below the declared min_out_amount")
    if lamports > context.in_amount:
        raise PolicyViolation("wrapped SOL exceeds the declared in_amount")
    return swap.min_out


def _fee_lamports(effects: list[rules.Effect], signatures: int) -> int:
    # Tanpa SetComputeUnitLimit, anggap batas maksimum: perkiraan atas, bukan bawah.
    limits = [e.amount for e in effects if e.kind == "cu_limit"]
    prices = [e.amount for e in effects if e.kind == "cu_price"]
    units = limits[0] if limits else p.MAX_COMPUTE_UNITS
    price = prices[0] if prices else 0
    priority = -(-units * price // 1_000_000)  # micro-lamport → lamport, dibulatkan ke atas
    rent = p.ATA_RENT_LAMPORTS * sum(1 for e in effects if e.kind == "ata")
    return p.BASE_FEE_LAMPORTS * signatures + priority + rent


def _check_fee_limit(fee: int, config: SignerConfig, spent_today: int) -> None:
    if spent_today + fee > config.max_fee_lamports_per_day:
        raise PolicyViolation(
            f"fees of {fee} lamports would exceed the daily fee limit "
            f"({spent_today} already used today)"
        )


def _check_limits(amount: Decimal, mint: SignerMintConfig, spent_today: Decimal) -> None:
    if amount > mint.max_in_per_tx:
        raise PolicyViolation(f"in_amount {amount} exceeds the per-transaction limit")
    if spent_today + amount > mint.max_in_per_day:
        raise PolicyViolation(
            f"in_amount {amount} would exceed the daily limit ({spent_today} already signed today)"
        )
