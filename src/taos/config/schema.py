"""Skema `config.yaml` profil. Semua model frozen; angka finansial bertipe `Decimal`.

`description` tiap field ikut ditulis sebagai komentar di `config.yaml` oleh `taos init`.
"""

import ipaddress
import re
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self, cast
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    model_validator,
)

from taos.config.automation_schema import SchedulerConfig, WebhookConfig
from taos.config.autopilot_schema import AutopilotConfig
from taos.config.browser_schema import BrowserChannelConfig
from taos.config.datahub_schema import DataHubConfig
from taos.config.marketdata_schema import MarketDataConfig
from taos.config.net import TAILSCALE_RANGE, TAILSCALE_V6, HostName, trusted_plain_host
from taos.config.signer_schema import SignerConfig
from taos.domain.evm import DEFAULT_FEE_TIERS, UNISWAP_V3_FEE_TIERS, is_checksum_address
from taos.domain.onchain import is_mint

Mode = Literal["paper", "shadow", "live_micro", "live"]
BaseCurrency = Literal["USDT", "IDR", "USDC"]  # USDC: collateral perps Hyperliquid (F6)
# Mata uang dasar berpatok USD: batas berdenominasi USD bisa dibandingkan langsung (B50).
USD_BASES: frozenset[str] = frozenset({"USDT", "USDC"})
# Lantai notional live_micro (R8): 1.25 x min_notional venue.
MICRO_NOTIONAL_FLOOR = Decimal("1.25")
VenueType = Literal["paper", "ccxt", "solana"]  # solana: venue DEX live (F7-3)
Market = Literal["spot", "perp"]
SolanaCluster = Literal["devnet", "mainnet"]
# F7: venue DEX; bagi Risk Engine tetap `market: spot` (B44). base = EVM, Uniswap v3 (B47).
Chain = Literal["solana", "base"]
EVM_DEX_DEFAULTS: dict[str, object] = {"quote_ttl_s": 5}
NotifyLevel = Literal["all", "trades", "errors", "none"]


def _reject_float(value: object) -> object:
    # float sudah kehilangan presisi sebelum sampai ke sini; loader YAML mengirim teks.
    if isinstance(value, float):
        raise ValueError("float is not allowed for financial values; write it as a number in YAML")
    return value


Money = Annotated[Decimal, BeforeValidator(_reject_float)]
_FROZEN = ConfigDict(frozen=True, extra="forbid")


LlmProvider = Literal["anthropic", "openai_compat"]


class ModelPrice(BaseModel):
    model_config = _FROZEN

    input_per_mtok: Money = Field(ge=0, description="USD per 1 juta token input")
    output_per_mtok: Money = Field(ge=0, description="USD per 1 juta token output")
    cache_read_per_mtok: Money | None = Field(
        default=None, ge=0, description="USD per 1 juta token baca cache (default = harga input)"
    )
    cache_write_per_mtok: Money | None = Field(
        default=None, ge=0, description="USD per 1 juta token tulis cache (default = harga input)"
    )


class FallbackConfig(BaseModel):
    model_config = _FROZEN

    provider: LlmProvider = Field(description="provider cadangan")
    model: str = Field(min_length=1, description="model di provider cadangan")


class LlmConfig(BaseModel):
    model_config = _FROZEN

    provider: LlmProvider = Field(default="anthropic", description="anthropic atau openai_compat")
    model: str = Field(default="claude-sonnet-5-5", min_length=1, description="model utama agent")
    base_url: str | None = Field(
        default=None,
        pattern=r"^https?://\S+$",
        description="ganti base URL provider (mis. server OpenAI-compatible lokal)",
    )
    aux: dict[str, str] = Field(
        default_factory=lambda: {"summarize": "claude-haiku-5-5", "compress": "claude-haiku-5-5"},
        description="model pembantu per tugas",
    )
    fallback: FallbackConfig | None = Field(
        default=None, description="provider cadangan jika provider utama terus gagal"
    )
    context_window: int = Field(
        default=200_000,
        ge=8_000,
        le=2_000_000,
        strict=True,
        description="jendela konteks model (token); kompresi dipicu di 50% (FR-CORE-08)",
    )
    pricing: dict[str, ModelPrice] = Field(
        default_factory=dict[str, ModelPrice],
        description="harga per model; isi sendiri dari halaman harga provider",
    )
    live_budget_usd: Money | None = Field(
        default=None,
        gt=0,
        description="anggaran LLM harian mode live (USD) untuk mata uang dasar non-USD (IDR);"
        " wajib di sana karena rasio ekuitas tidak bisa dikonversi tanpa kurs",
    )
    research_budget_usd: Money = Field(
        default=Decimal("20"),
        ge=0,
        description="budget LLM harian (USD) untuk paper/shadow/live_micro",
    )
    cost_ratio_monthly: Money = Field(
        default=Decimal("10"), description="live: budget LLM = modal x persen ini / 30 per hari"
    )


def _check_mint(value: str) -> str:
    if not is_mint(value):
        raise ValueError("mint must be a base58 32-byte Solana address")
    return value


def _check_address(value: str) -> str:
    if not is_checksum_address(value):
        raise ValueError(
            "address must be an EIP-55 checksummed 0x + 40 hex contract address"
            " (copy it as published, mixed case)"
        )
    return value


class TokenConfig(BaseModel):
    """Satu token di registry venue DEX (F7). Token yang tidak terdaftar ditolak.

    Solana: `mint` (base58). EVM (`chain: base`): `address` kontrak ERC-20 ber-checksum EIP-55;
    ETH native didaftarkan sebagai WETH (pool Uniswap v3 hanya memegang ERC-20).
    """

    model_config = _FROZEN

    mint: Annotated[str, AfterValidator(_check_mint)] | None = Field(
        default=None, description="Solana: alamat mint token (base58)"
    )
    address: Annotated[str, AfterValidator(_check_address)] | None = Field(
        default=None, description="EVM: alamat kontrak ERC-20 (EIP-55, mis. WETH/USDC di Base)"
    )
    decimals: int = Field(strict=True, ge=0, le=18, description="desimal token on-chain")
    reference: str | None = Field(
        default=None,
        pattern=r"^[A-Z0-9]+/[A-Z0-9]+$",
        description="simbol Binance acuan candle (BASE/QUOTE), wajib untuk token base",
    )

    @model_validator(mode="after")
    def _one_identifier(self) -> Self:
        if (self.mint is None) == (self.address is None):
            raise ValueError("set exactly one of mint (Solana) or address (EVM)")
        return self

    @property
    def token_id(self) -> str:
        """Mint (Solana) atau alamat kontrak (EVM)."""
        return self.mint or self.address or ""


SOLANA_RPC_URLS: dict[str, str] = {
    "devnet": "https://api.devnet.solana.com",
    "mainnet": "https://api.mainnet-beta.solana.com",
}


class VenueConfig(BaseModel):
    model_config = _FROZEN

    type: VenueType = Field(description="paper, ccxt, atau solana (DEX live, F7-3)")
    exchange: str | None = Field(
        default=None, min_length=1, description="nama exchange (wajib untuk ccxt)"
    )
    market: Market = Field(default="spot", description="spot atau perp")
    min_notional: Money | None = Field(
        default=None, gt=0, description="notional minimum order di venue, dalam mata uang dasar"
    )
    testnet: bool = Field(
        default=False, description="pakai testnet venue (mis. Binance Spot Testnet)"
    )
    base_url: str | None = Field(
        default=None, pattern=r"^https://\S+$", description="ganti base URL REST venue (opsional)"
    )
    withdraw_permission_acknowledged: bool = Field(
        default=False,
        description=(
            "operator mengonfirmasi kunci tanpa izin withdraw bila venue tak bisa dicek"
            " (Hyperliquid: API wallet yang registrasi agent-nya tak terverifikasi)"
        ),
    )
    market_slippage_pct: Money = Field(
        default=Decimal("0.5"),
        gt=0,
        le=100,
        description=(
            "Hyperliquid: harga limit IOC order market = mid +- persen ini"
            " (<= risk.emergency_slippage_pct)"
        ),
    )
    dead_man_interval_s: int = Field(
        default=60, strict=True, gt=0, description="Hyperliquid: jeda perbarui scheduleCancel (s)"
    )
    dead_man_deadline_s: int = Field(
        default=180,
        strict=True,
        ge=5,
        description="Hyperliquid: venue membatalkan order bila tak diperbarui selama ini (s)",
    )
    chain: Chain | None = Field(
        default=None,
        description="DEX (F7): chain venue; solana = Jupiter, base = Uniswap v3 (EVM, B47)",
    )
    tokens: dict[str, TokenConfig] = Field(
        default_factory=dict[str, TokenConfig],
        description="DEX: registry token (mint, decimals, reference); simbol TAOS BASE/QUOTE",
    )
    slippage_bps: int = Field(
        default=50,
        strict=True,
        gt=0,
        le=1000,
        description="DEX: batas price impact/slippage swap pembuka (bps)",
    )
    quote_notional: Money = Field(
        default=Decimal(500),
        gt=0,
        description="DEX: ukuran acuan quote bid/ask dan kedalaman book R13, dalam token quote",
    )
    book_multiples: tuple[StrictInt, ...] = Field(
        default=(1,),
        min_length=1,
        max_length=4,
        description="DEX: level book sintetis = quote_notional x kelipatan (budget laju: 1 level)",
    )
    quote_ttl_s: int = Field(
        default=10,
        strict=True,
        gt=0,
        description="DEX: umur cache quote Jupiter (s); >= 10 agar muat budget laju API gratis",
    )
    priority_fee_lamports: int = Field(
        default=50_000,
        strict=True,
        ge=0,
        description="DEX Solana: fee prioritas per swap (lamport), di atas fee dasar 5000",
    )
    rpc_url: str | None = Field(
        default=None,
        pattern=r"^https://\S+$",
        description="DEX EVM: RPC JSON-RPC (read-only eth_call); Solana live: SATU endpoint"
        " konsisten; kosong = RPC publik chain/cluster; kunci API lewat rpc_url_env (.env)",
    )
    quoter_address: Annotated[str, AfterValidator(_check_address)] | None = Field(
        default=None,
        description="DEX EVM: kontrak Uniswap v3 QuoterV2; kosong = deployment resmi chain",
    )
    fee_tiers: tuple[StrictInt, ...] = Field(
        default=DEFAULT_FEE_TIERS,
        min_length=1,
        max_length=4,
        description="DEX EVM: tier fee pool Uniswap v3 yang dicoba (dari 100/500/3000/10000;"
        " tiap tier menambah 2 item RPC per quote)",
    )

    @model_validator(mode="before")
    @classmethod
    def _evm_dex_defaults(cls, data: object) -> object:
        # Budget RPC publik Base (20 item/s: feed 10 + order 10; quote default 5 item): quote
        # 5 s memakai 10 item feed per 5 s per simbol dan cukup segar untuk batas basi default
        # risk (10 s). Book tetap 1 level (fill + potongan exit = 10 item order). Nilai eksplisit
        # menang.
        if not isinstance(data, dict):
            return data
        fields = cast("dict[str, object]", data)
        if fields.get("chain") == "base":
            return {**EVM_DEX_DEFAULTS, **fields}
        return fields

    cluster: SolanaCluster = Field(
        default="devnet",
        description="Solana live: devnet (default) atau mainnet (harus ditulis eksplisit)",
    )
    live_swaps_acknowledged: bool = Field(
        default=False,
        description=(
            "Solana live: operator mengizinkan swap sungguhan (juga butuh signer.allow_swap);"
            " mati = order ditolak, posisi DEX ditutup manual"
        ),
    )
    confirm_timeout_s: int = Field(
        default=45,
        strict=True,
        ge=5,
        le=120,
        description="Solana live: tunggu konfirmasi swap selama ini sebelum status 'belum pasti'",
    )
    rpc_url_env: Literal["SOLANA_RPC_URL"] | None = Field(
        default=None,
        description="Solana live: baca URL RPC (berkunci penyedia) dari .env profil, bukan config",
    )
    stuck_swap_alert_min: int = Field(
        default=10,
        strict=True,
        ge=1,
        description="Solana live: peringatan operator bila swap belum pasti selama ini (menit)",
    )
    sol_fee_reserve: Money = Field(
        default=Decimal("0.01"),
        ge=0,
        description="Solana live: SOL yang tidak pernah dijual, untuk fee transaksi",
    )

    @property
    def solana_rpc_url(self) -> str:
        """URL dari config/cluster; `rpc_url_env` dibaca dari .env oleh perakitan live."""
        return self.rpc_url or SOLANA_RPC_URLS[self.cluster]

    @model_validator(mode="after")
    def _one_rpc_url_source(self) -> Self:
        if self.rpc_url is not None and self.rpc_url_env is not None:
            raise ValueError("set either rpc_url or rpc_url_env, not both")
        return self

    @model_validator(mode="after")
    def _dead_man_renews_before_deadline(self) -> Self:
        # Diperbarui setelah tenggat lewat = venue membatalkan order saat TAOS masih hidup.
        if self.dead_man_interval_s >= self.dead_man_deadline_s:
            raise ValueError("dead_man_interval_s must be smaller than dead_man_deadline_s")
        return self

    @model_validator(mode="after")
    def _testnet_without_override(self) -> Self:
        # Testnet dengan base URL lain bisa diam-diam mengirim order ke produksi (review #60).
        if self.testnet and self.base_url is not None:
            raise ValueError("testnet and base_url cannot be combined")
        return self

    @model_validator(mode="after")
    def _book_multiples_ascending(self) -> Self:
        multiples = self.book_multiples
        if any(m <= 0 for m in multiples) or list(multiples) != sorted(set(multiples)):
            raise ValueError("book_multiples must be positive and strictly ascending")
        return self

    @model_validator(mode="after")
    def _fee_tiers_known(self) -> Self:
        tiers = self.fee_tiers
        if any(t not in UNISWAP_V3_FEE_TIERS for t in tiers) or list(tiers) != sorted(set(tiers)):
            raise ValueError(
                f"fee_tiers must be ascending, unique values from {list(UNISWAP_V3_FEE_TIERS)}"
            )
        return self

    @model_validator(mode="after")
    def _ccxt_needs_exchange(self) -> Self:
        if self.type == "ccxt" and self.exchange is None:
            raise ValueError("exchange is required when type is 'ccxt'")
        return self


def _default_venues() -> dict[str, VenueConfig]:
    return {"paper": VenueConfig(type="paper", market="spot")}


class RiskConfig(BaseModel):
    model_config = _FROZEN

    allowlist: dict[str, tuple[str, ...]] = Field(
        default_factory=dict, description="simbol yang boleh ditradingkan per venue"
    )
    max_order_pct: Money = Field(
        default=Decimal("2"), description="ukuran order maks, % ekuitas (R8)"
    )
    max_micro_order_usd: Money = Field(
        default=Decimal("15"), gt=0, description="plafon order live_micro (USD)"
    )
    max_micro_order_quote: Money | None = Field(
        default=None,
        gt=0,
        description="plafon order live_micro dalam mata uang dasar profil; wajib bila mata uang"
        " dasar bukan USD (mis. IDR) karena TAOS tidak punya kurs",
    )
    max_asset_exposure_pct: Money = Field(
        default=Decimal("10"), description="eksposur maks per aset, % ekuitas"
    )
    max_gross_exposure_pct: Money = Field(
        default=Decimal("30"), description="eksposur bruto maks, % ekuitas"
    )
    max_leverage: Money = Field(default=Decimal("3"), description="leverage maks (>= 1)")
    max_gross_exposure_perp_pct: Money = Field(
        default=Decimal("100"),
        gt=0,
        description="eksposur notional bruto maks perps, % ekuitas (R10)",
    )
    liquidation_atr_mult: Money = Field(
        default=Decimal("3"),
        gt=0,
        description="jarak entry ke likuidasi minimum, x ATR harian (R12)",
    )
    max_risk_per_trade_pct: Money = Field(
        default=Decimal("1"), description="rugi maks per trade sampai stop, % ekuitas"
    )
    daily_loss_pct: Money = Field(default=Decimal("3"), description="rugi harian maks, % ekuitas")
    max_drawdown_pct: Money = Field(
        default=Decimal("10"), description="drawdown maks, % ekuitas puncak"
    )
    max_price_age_s: int = Field(
        default=10, strict=True, gt=0, description="umur harga maks sebelum dianggap basi (detik)"
    )
    emergency_slippage_pct: Money = Field(
        default=Decimal("3"), description="slippage maks order darurat/panic, %"
    )
    require_stop_loss: bool = Field(
        default=True, description="setiap order pembuka wajib punya stop loss"
    )
    min_stop_atr_mult: Money = Field(
        default=Decimal("0.5"), gt=0, description="jarak stop minimum, kelipatan ATR"
    )
    stop_attach_timeout_s: int = Field(
        default=10,
        strict=True,
        gt=0,
        description="batas waktu stop proteksi aktif setelah fill (detik)",
    )
    max_price_deviation_pct: Money = Field(
        default=Decimal("1"), description="deviasi harga limit/slippage maks dari mid, % (R7)"
    )
    max_book_share_pct: Money = Field(
        default=Decimal("5"), description="ukuran maks sebagai % kedalaman book +-1% (R13)"
    )
    micro_asset_exposure_pct: Money = Field(
        default=Decimal("20"), description="eksposur maks per aset di live_micro, % ekuitas (R9)"
    )
    max_orders_per_minute: int = Field(
        default=6, strict=True, gt=0, description="laju order maks per menit (R14)"
    )
    max_orders_per_day: int = Field(
        default=100, strict=True, gt=0, description="laju order maks per hari (R14)"
    )
    transient_cooldown_s: int = Field(
        default=60, strict=True, gt=0, description="jeda order baru setelah penolakan transient"
    )
    reconcile_kill_after_s: int = Field(
        default=300,
        strict=True,
        gt=0,
        description="selisih rekonsiliasi non-dust selama ini mengaktifkan kill switch (PRD 8.3)",
    )
    max_clock_drift_s: int = Field(
        default=5,
        strict=True,
        gt=0,
        description="pergeseran jam sistem maks terhadap jam venue sebelum kill switch (PRD 8.3)",
    )


# Chat lewat Telegram: data pasar/akun/journal; `trade` opt-in (tetap lewat Risk Engine -> OMS).
GatewayToolset = Literal["market", "account", "journal", "memory", "skill", "delegate", "trade"]


class TelegramConfig(BaseModel):
    model_config = _FROZEN

    allowed_user_ids: tuple[StrictInt, ...] = Field(
        default=(), description="user ID Telegram yang diizinkan"
    )
    notify_level: NotifyLevel = Field(
        default="trades", description="all, trades, errors, atau none"
    )
    daily_summary_at: str = Field(
        default="07:00",
        pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$",
        description="jam WIB (HH:MM) ringkasan harian hari kemarin dikirim",
    )
    base_url: str = Field(
        default="https://api.telegram.org",
        pattern=r"^https?://\S+$",
        description="alamat Bot API (relay milik operator bila api.telegram.org diblokir, B27)",
    )
    poll_interval_s: int = Field(
        default=3, strict=True, ge=1, le=60, description="jeda antar short-poll (detik)"
    )
    toolsets: tuple[GatewayToolset, ...] = Field(
        default=("market", "account", "journal", "memory", "skill", "delegate"),
        description="toolset agent untuk chat bebas; 'trade' harus ditambahkan eksplisit",
    )

    @model_validator(mode="after")
    def _http_only_on_trusted_paths(self) -> Self:
        # Token ada di URL dan perintah kill/panic lewat jalur ini: http polos hanya untuk relay
        # di mesin ini atau lewat Tailscale (terenkripsi WireGuard), bukan LAN/internet (#77).
        parts = urlsplit(self.base_url)
        if parts.scheme == "http" and not trusted_plain_host(parts.hostname or ""):
            raise ValueError(
                "gateway.telegram.base_url: use https; plain http is allowed only for loopback"
                " or Tailscale (100.64.0.0/10) relays"
            )
        return self


class GatewayConfig(BaseModel):
    model_config = _FROZEN

    telegram: TelegramConfig = Field(default_factory=TelegramConfig, description="gateway Telegram")


class PipelineConfig(BaseModel):
    """Papan pipeline multi-agent (F8, B49): hanya analisis/usulan, tidak pernah order."""

    model_config = _FROZEN

    enabled: bool = Field(default=True, description="jalankan pekerja papan di taos run")
    workers: int = Field(default=2, ge=1, le=4, description="tugas papan bersamaan")
    # Pekerja memperpanjang lease tiap sepertiga lease selama tugas berjalan (heartbeat); lease
    # hanya menentukan seberapa cepat tugas milik pekerja yang mati diambil alih.
    lease_s: int = Field(default=600, ge=300, le=3600, description="lease klaim tugas, detik")
    # Kolam iterasi Delegator papan per jendela 15 menit (default = ITERATION_POOL agents/delegate);
    # minimal 8 = iterasi satu child, di bawahnya tidak ada analis yang bisa berjalan.
    delegate_iteration_pool: int = Field(
        default=40, ge=8, le=400, description="iterasi child analis papan per 15 menit"
    )
    max_run_age_h: int = Field(
        default=24, ge=1, le=168, description="run terbuka lebih lama dari ini ditutup failed"
    )
    breaker_failures: int = Field(
        default=3, ge=1, le=20, description="kegagalan beruntun yang membuka pemutus per jenis"
    )
    breaker_window_s: int = Field(
        default=900, ge=60, le=86400, description="jendela penghitungan kegagalan, detik"
    )
    breaker_cooldown_s: int = Field(
        default=600, ge=30, le=86400, description="lama pemutus terbuka sebelum percobaan, detik"
    )
    # Shadow/live (B57): papan berprioritas lebih rendah dari agent trading, jadi hanya boleh
    # memakai sebagian budget LLM harian profil; sisanya selalu tersedia untuk agent/strategi.
    live_budget_share: Money = Field(
        default=Decimal("0.5"),
        gt=0,
        le=1,
        description="shadow/live: bagian budget LLM harian yang boleh dipakai papan (0-1]",
    )
    inline_live: bool = Field(
        default=False,
        description="izinkan `taos board run --inline` di shadow/live_micro (B57)",
    )


class HeartbeatConfig(BaseModel):
    model_config = _FROZEN

    url: str | None = Field(
        default=None,
        pattern=r"^https://\S+$",
        description="URL dead-man heartbeat (https), opsional; HEARTBEAT_URL di .env menang",
    )
    interval_s: int = Field(
        default=60, ge=30, le=3600, strict=True, description="jeda ping heartbeat (detik)"
    )
    timeout_s: int = Field(
        default=10, ge=1, le=25, strict=True, description="batas waktu satu ping (detik)"
    )


class ShutdownConfig(BaseModel):
    model_config = _FROZEN

    cancel_open_entries: bool = Field(
        default=False,
        description="batalkan order pembuka (non reduce-only) saat shutdown rapi; stop tidak",
    )


_OPERATOR_LOGIN = re.compile(r"[A-Za-z0-9._%+@-]{1,128}")
_NODE_ID = re.compile(r"n[A-Za-z0-9]{3,40}")


class DashboardConfig(BaseModel):
    """Dashboard web hanya-baca (F8, B46). Alamat lain (mis. LAN) hanya lewat `--bind` eksplisit."""

    model_config = _FROZEN

    bind: str = Field(
        default="127.0.0.1", description="alamat bind: loopback atau IP Tailscale (100.64.0.0/10)"
    )
    port: int = Field(default=8787, ge=1, le=65535, description="port HTTP dashboard")
    allowed_hosts: tuple[HostName, ...] = Field(
        default=(),
        max_length=10,
        description="nama Host tambahan yang diterima, mis. nama MagicDNS Tailscale",
    )
    # B58: TLS opsional karena browser ponsel memaksa https; akses tetap hanya lewat Tailscale.
    tls_cert: Path | None = Field(default=None, description="sertifikat PEM (path absolut)")
    tls_key: Path | None = Field(default=None, description="kunci PEM (path absolut, izin 600)")
    # B58: `tailnet` = tanpa token/login; identitas hanya alamat peer socket Tailscale.
    auth: Literal["token", "tailnet"] = Field(
        default="token", description="token (per profil) atau tailnet (anggota Tailscale saja)"
    )
    allowed_peers: tuple[str, ...] = Field(
        default=(),
        max_length=50,
        description="alamat Tailscale perangkat operator (mode tailnet); kosong = seluruh tailnet",
    )

    trust_loopback: bool = Field(
        default=False,
        description="mode tailnet: terima proses lokal (loopback/alamat sendiri); hanya untuk test"
        " lokal atau proxy lokal yang disengaja",
    )
    # U3 (B60): aksi tulis web hanya untuk login Tailscale di sini (identitas dari `whois`).
    operators: tuple[str, ...] = Field(
        default=(),
        max_length=20,
        description="login Tailscale yang boleh beraksi tulis (mode tailnet); kosong = tidak ada",
    )
    operator_nodes: tuple[str, ...] = Field(
        default=(),
        max_length=20,
        description="opsional: StableID node Tailscale yang boleh beraksi (mempersempit operators)",
    )
    tailscale_socket: Path = Field(
        default=Path("/var/run/tailscale/tailscaled.sock"),
        description="socket LocalAPI tailscaled untuk `whois` (path absolut)",
    )
    # U3 review M2: chat web punya toolset sendiri (irisan dengan toolset Telegram), tanpa
    # trade kecuali diizinkan eksplisit; delegate/skill tidak pernah untuk web.
    chat_toolsets: tuple[GatewayToolset, ...] = Field(
        default=("market", "account", "journal", "memory"),
        description="toolset chat operator dari web (irisan dengan gateway.telegram.toolsets)",
    )
    chat_allow_trade: bool = Field(
        default=False, description="izinkan toolset 'trade' di chat web (usulan tetap lewat Risk)"
    )

    @model_validator(mode="after")
    def _operators_valid(self) -> Self:
        for login in self.operators:
            if not _OPERATOR_LOGIN.fullmatch(login) or login == "tagged-devices":
                raise ValueError(f"dashboard.operators: {login!r} is not a Tailscale login")
        for node in self.operator_nodes:
            if not _NODE_ID.fullmatch(node):
                raise ValueError(f"dashboard.operator_nodes: {node!r} is not a node StableID")
        if not self.tailscale_socket.is_absolute():
            raise ValueError("dashboard.tailscale_socket must be an absolute path")
        banned = sorted(set(self.chat_toolsets) & {"delegate", "skill"})
        if banned:
            raise ValueError(
                f"dashboard.chat_toolsets: {', '.join(banned)} are not allowed for web chat"
            )
        if "trade" in self.chat_toolsets and not self.chat_allow_trade:
            raise ValueError(
                "dashboard.chat_toolsets: 'trade' needs dashboard.chat_allow_trade: true"
            )
        return self

    @model_validator(mode="after")
    def _peers_are_tailscale(self) -> Self:
        for peer in self.allowed_peers:
            try:
                address = ipaddress.ip_address(peer)
            except ValueError:
                raise ValueError(
                    f"dashboard.allowed_peers: {peer!r} is not an IP address"
                ) from None
            if address not in TAILSCALE_RANGE and address not in TAILSCALE_V6:
                raise ValueError(
                    f"dashboard.allowed_peers: {peer} is not a Tailscale address"
                    " (100.64.0.0/10 or fd7a:115c:a1e0::/48)"
                )
        return self

    @model_validator(mode="after")
    def _tls_pair(self) -> Self:
        if (self.tls_cert is None) != (self.tls_key is None):
            raise ValueError("dashboard.tls_cert and dashboard.tls_key must be set both or neither")
        for path in (self.tls_cert, self.tls_key):
            if path is not None and not path.is_absolute():
                raise ValueError(f"dashboard TLS path {path} must be absolute")
        return self

    @model_validator(mode="after")
    def _loopback_or_tailscale(self) -> Self:
        # Token dikirim lewat HTTP polos: hanya aman di mesin ini atau di dalam WireGuard Tailscale.
        try:
            ipaddress.ip_address(self.bind)
        except ValueError:
            raise ValueError("dashboard.bind must be an IP address") from None
        if not trusted_plain_host(self.bind):
            raise ValueError(
                "dashboard.bind: only loopback or a Tailscale address (100.64.0.0/10) is allowed"
                " in config; pass --bind explicitly for anything else"
            )
        return self


class FeedChannelConfig(BaseModel):
    """Kanal feed riset `rss` / `calendar` (B53): mati secara default, host wajib eksplisit."""

    model_config = _FROZEN

    enabled: bool = Field(default=False, description="aktifkan kanal (feed publik gratis)")
    allowed_hosts: tuple[HostName, ...] = Field(
        default=(),
        max_length=50,
        description="host HTTPS yang boleh dibaca (persis, tanpa wildcard), mis. feed berita",
    )
    max_items: int = Field(default=20, ge=1, le=100, strict=True, description="item maks per feed")
    max_bytes: int = Field(
        default=1_048_576, ge=1024, le=5_242_880, strict=True, description="ukuran feed maks"
    )
    timeout_s: int = Field(
        default=20, ge=1, le=60, strict=True, description="tenggat baca feed (detik)"
    )

    @model_validator(mode="after")
    def _explicit_hosts(self) -> Self:
        for host in self.allowed_hosts:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                continue
            raise ValueError(f"allowed_hosts: {host} is an IP address; list DNS names")
        if self.enabled and not self.allowed_hosts:
            raise ValueError("enabled feed channel needs at least one host in allowed_hosts")
        return self


class ResearchConfig(BaseModel):
    model_config = _FROZEN

    web_search: bool = Field(
        default=False,
        description="pencarian web bebas (butuh BRAVE_API_KEY); mati secara default (PRD Q6)",
    )
    max_calls: int = Field(
        default=20, gt=0, le=500, strict=True, description="panggilan riset maks per jendela"
    )
    window_minutes: int = Field(
        default=15, gt=0, le=1440, strict=True, description="panjang jendela anggaran riset"
    )
    rss: FeedChannelConfig = Field(
        default_factory=FeedChannelConfig, description="kanal RSS/Atom terkurasi (B53)"
    )
    calendar: FeedChannelConfig = Field(
        default_factory=FeedChannelConfig, description="kanal kalender makro ICS/JSON (B53)"
    )
    browser: BrowserChannelConfig = Field(
        default_factory=BrowserChannelConfig, description="kanal browser hanya-baca (B65)"
    )


class MemoryConfig(BaseModel):
    model_config = _FROZEN

    review_every: int = Field(
        default=10,
        ge=0,
        le=1000,
        strict=True,
        description="review latar belakang tiap N giliran chat (FR-MEM-04); 0 = mati",
    )


class AgentConfig(BaseModel):
    model_config = _FROZEN

    max_iterations: int = Field(
        default=50, gt=0, le=500, strict=True, description="anggaran iterasi per giliran"
    )
    max_output_tokens: int = Field(
        default=4096, gt=0, le=64000, strict=True, description="batas token output per panggilan"
    )
    toolsets: tuple[str, ...] = Field(
        default=("debug",), description="toolset aktif untuk sesi agent"
    )
    # Masuk ke prompt sistem, jadi hanya nama bahasa polos (tanpa kalimat/instruksi tambahan).
    language: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z][A-Za-z ()-]{1,39}$",
        description="bahasa balasan agent, mis. Indonesian (kosong: ikuti bahasa operator)",
    )


class TaosConfig(BaseModel):
    model_config = _FROZEN

    mode: Mode = Field(default="paper", description="paper, shadow, live_micro, atau live")
    base_currency: BaseCurrency = Field(
        default="USDT", description="mata uang dasar profil: USDT atau IDR"
    )
    equity_allocation: Money = Field(
        default=Decimal("300"), gt=0, description="modal yang dialokasikan, dalam mata uang dasar"
    )
    llm: LlmConfig = Field(default_factory=LlmConfig, description="model dan budget LLM")
    agent: AgentConfig = Field(default_factory=AgentConfig, description="perilaku agent loop")
    memory: MemoryConfig = Field(default_factory=MemoryConfig, description="memori agent (F5)")
    research: ResearchConfig = Field(
        default_factory=ResearchConfig, description="toolset riset (hanya baca, sumber publik)"
    )
    marketdata: MarketDataConfig = Field(
        default_factory=MarketDataConfig, description="sumber data pasar"
    )
    datahub: DataHubConfig = Field(
        default_factory=DataHubConfig, description="Data Hub riwayat pasar (parquet bersama)"
    )
    venues: dict[str, VenueConfig] = Field(
        default_factory=_default_venues, description="venue per nama"
    )
    risk: RiskConfig = Field(default_factory=RiskConfig, description="batas Risk Engine")
    gateway: GatewayConfig = Field(default_factory=GatewayConfig, description="gateway operator")
    scheduler: SchedulerConfig = Field(
        default_factory=SchedulerConfig, description="penjadwal job (F4-5)"
    )
    pipeline: PipelineConfig = Field(
        default_factory=PipelineConfig, description="papan pipeline multi-agent (F8)"
    )
    heartbeat: HeartbeatConfig = Field(
        default_factory=HeartbeatConfig, description="dead-man notification"
    )
    shutdown: ShutdownConfig = Field(
        default_factory=ShutdownConfig, description="perilaku shutdown rapi (FR-CLI-04)"
    )
    signer: SignerConfig = Field(
        default_factory=SignerConfig,
        description="kebijakan signer Solana (hanya dibaca proses taos signer, F7-2)",
    )
    dashboard: DashboardConfig = Field(
        default_factory=DashboardConfig, description="dashboard web hanya-baca (F8)"
    )
    webhook: WebhookConfig = Field(
        default_factory=WebhookConfig,
        description="webhook masuk (B54): hanya membangunkan agent/monitor; mati secara default",
    )
    autopilot: AutopilotConfig = Field(
        default_factory=AutopilotConfig, description="A1 (B66): autopilot strategi; mati default"
    )

    @model_validator(mode="after")
    def _monitors_fit_the_venue(self) -> Self:
        # Funding hanya ada di perps; monitor yang tak mungkin bekerja ditolak saat config dimuat.
        funding = [m.name for m in self.scheduler.monitors if m.funding_abs_gte is not None]
        venue = trading_venue(self)
        if funding and (venue is None or venue[1].market != "perp"):
            where = f"venue {venue[0]!r} is spot" if venue else "no trading venue"
            raise ValueError(
                f"monitor {funding[0]!r}: funding_abs_gte needs a perp venue ({where})"
            )
        return self


def trading_venue(config: TaosConfig) -> tuple[str, VenueConfig] | None:
    """Venue yang dipakai `taos run` untuk mode profil: paper = venue paper pertama, selain itu
    venue non-paper pertama (sama dengan urutan pemilihan runtime)."""
    for name, venue in config.venues.items():
        if (venue.type == "paper") == (config.mode == "paper"):
            return name, venue
    return None
