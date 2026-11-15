"""Kesalahan Data Hub. Pesan hanya berisi kode/angka, tidak pernah isi respons jaringan."""


class DataHubError(Exception):
    """Dasar semua kesalahan Data Hub."""


class HubBusyError(DataHubError):
    """Penulis lain sedang memegang lock hub."""


class DataIntegrityError(DataHubError):
    """Data tidak lolos validasi (urutan, duplikat, OHLC, grid waktu)."""


class ArchiveError(DataHubError):
    """Arsip tidak bisa dipakai (zip tidak aman, CSV rusak, jaringan)."""


class ArchiveNotFoundError(ArchiveError):
    """Arsip belum/tidak ada di sumber (HTTP 404)."""


class ChecksumError(ArchiveError):
    """sha256 arsip tidak cocok dengan berkas .CHECKSUM."""


class BanError(DataHubError):
    """Bursa/CDN meminta berhenti (418/429; 403 pada arsip): run dihentikan, ada cooldown."""

    def __init__(self, message: str, *, retry_after_s: int | None, status: int) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s
        self.status = status


class ArchiveBanError(ArchiveError, BanError):
    """403/418/429 dari CDN arsip."""

    def __init__(self, message: str, *, retry_after_s: int | None, status: int) -> None:
        BanError.__init__(self, message, retry_after_s=retry_after_s, status=status)


class CooldownError(DataHubError):
    """Cooldown ban masih berlaku (berkas `.cooldown`); `until_ms` = akhir cooldown (ms epoch)."""

    def __init__(self, until_ms: int) -> None:
        super().__init__("data hub is cooling down after a rate limit or ban")
        self.until_ms = until_ms
