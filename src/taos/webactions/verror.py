"""Kesalahan validasi body aksi web (dipakai skema U3 dan U4a tanpa impor melingkar)."""


class ValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
