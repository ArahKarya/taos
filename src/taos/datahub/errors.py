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
