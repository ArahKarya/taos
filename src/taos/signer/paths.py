"""Lokasi berkas signer di folder profil: `signer/` (700) berisi kunci, socket, DB, dan log."""

from dataclasses import dataclass
from pathlib import Path

from taos.config.profile import ProfilePaths

SIGNER_DIR = "signer"


@dataclass(frozen=True)
class SignerPaths:
    root: Path

    @property
    def key(self) -> Path:
        return self.root / "solana.key"

    @property
    def socket(self) -> Path:
        return self.root / "signer.sock"

    @property
    def db(self) -> Path:
        return self.root / "signer.db"

    @property
    def logs(self) -> Path:
        return self.root / "logs"


def signer_paths(paths: ProfilePaths) -> SignerPaths:
    return SignerPaths(paths.root / SIGNER_DIR)
