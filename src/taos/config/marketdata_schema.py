"""Skema `marketdata:` profil: sumber REST, polling, data basi, dan transport WebSocket (B51)."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Transport = Literal["rest", "websocket"]
# Bursa yang punya implementasi stream (taos.marketdata.stream_codecs); lainnya tetap REST.
StreamExchange = Literal["binance", "hyperliquid"]
StreamUrl = Annotated[str, Field(pattern=r"^wss://\S+$")]


class MarketDataConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source: Literal["binance_public"] = Field(
        default="binance_public", description="sumber data pasar (REST publik, tanpa kunci)"
    )
    base_url: str | None = Field(
        default=None, pattern=r"^https://\S+$", description="ganti base URL (testnet/mirror)"
    )
    poll_interval_s: int = Field(
        default=2, gt=0, le=60, strict=True, description="jeda polling harga (detik)"
    )
    stale_alert_after_s: int = Field(
        default=120, gt=0, strict=True, description="peringatan jika harga basi selama ini (detik)"
    )
    transport: Transport = Field(
        default="rest",
        description=(
            "rest = polling REST; websocket = stream publik Binance/Hyperliquid dengan fallback"
            " REST otomatis (B51), bursa lain tetap REST"
        ),
    )
    stream_stale_after_s: int = Field(
        default=5,
        gt=0,
        le=60,
        strict=True,
        description="quote stream lebih tua dari ini -> simbol itu kembali ke REST (detik)",
    )
    stream_urls: dict[StreamExchange, StreamUrl] = Field(
        default_factory=dict[StreamExchange, StreamUrl],
        description="ganti URL stream per bursa (wss://), mis. mirror; kosong = bawaan",
    )
