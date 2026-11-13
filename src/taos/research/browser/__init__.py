"""Kanal riset `browser` (B65, docs/specs/R2-browser.md): Chromium headless hanya-baca lewat CDP.

Pembagian modul: `hosts` (allowlist + penjaga alamat), `netguard` (keputusan per request),
`cdp` (transport pipe + klien), `launch` (proses, profil, grup proses), `snapshot` (skrip statis +
tabel tautan), `steps`/`session` (langkah yang divalidasi), `driver` (CDP konkret), `runner`
(merakit satu sesi).
"""
