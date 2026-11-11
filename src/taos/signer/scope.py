"""Membangun `rules.Scope`: akun token milik wallet yang boleh/tidak boleh disentuh."""

from solders.pubkey import Pubkey

from taos.config.signer_schema import SignerConfig, SignerMintConfig
from taos.signer import programs as p
from taos.signer import rules
from taos.signer.protocol import SignContext
from taos.signer.txview import TxView


def mint_program(entry: SignerMintConfig) -> Pubkey:
    return p.TOKEN_2022 if entry.token_2022 else p.TOKEN


def build_scope(
    view: TxView, context: SignContext, wallet: Pubkey, config: SignerConfig
) -> rules.Scope:
    registered = {Pubkey.from_string(e.mint): mint_program(e) for e in config.mints.values()}
    ata_mints = {rules.ata_address(wallet, m, prog): m for m, prog in registered.items()}
    token_accounts = {
        prog: frozenset(a for a, m in ata_mints.items() if registered[m] == prog)
        for prog in p.TOKEN_PROGRAMS
    }
    input_mint = Pubkey.from_string(context.input_mint)
    output_mint = Pubkey.from_string(context.output_mint)
    input_ata = rules.ata_address(wallet, input_mint, registered[input_mint])
    output_ata = rules.ata_address(wallet, output_mint, registered[output_mint])
    return rules.Scope(
        wallet=wallet,
        purpose=context.purpose,
        input_mint=input_mint,
        output_mint=output_mint,
        input_ata=input_ata,
        output_ata=output_ata,
        input_program=registered[input_mint],
        output_program=registered[output_mint],
        token_accounts=token_accounts,
        ata_mints=ata_mints,
        foreign_accounts=_foreign_accounts(view, wallet, registered) - {input_ata, output_ata},
        max_cu_price=config.max_compute_unit_price_micro_lamports,
        max_cu_limit=config.max_compute_unit_limit,
    )


def _foreign_accounts(
    view: TxView, wallet: Pubkey, registered: dict[Pubkey, Pubkey]
) -> frozenset[Pubkey]:
    """ATA wallet (Token dan Token-2022) untuk setiap mint yang terlihat di transaksi.

    Kandidat mint: mint terdaftar + semua kunci statis + semua kunci dari ALT (sudah dibaca lewat
    RPC). Mint yang tidak muncul di transaksi sama sekali tetap tidak terlihat; itu ditutup oleh
    pin posisi akun token user di leg AMM (`jupiter_rules`).
    """
    candidates = set(registered) | set(view.all_keys())
    found: set[Pubkey] = set()
    for mint in candidates:
        found |= rules.wallet_atas(wallet, mint)
    return frozenset(found)
