"""`taos journal search|export` untuk operator (FR-JRN-04, FR-CLI-01).

Hanya baca: DB dibuka lewat `taos.dashboard.readonly.open_readonly` (`mode=ro` + `query_only` +
busy timeout), sehingga aman dijalankan saat `taos run` sedang menulis (WAL).
"""
