# Catatan Provenance

- **Sumber yang dipelajari**: Hermes Agent, Nous Research, lisensi MIT.
  Repo: https://github.com/nousresearch/hermes-agent, commit `0aab6dcf` (2026-11-02).
  Salinan lokal hanya untuk referensi: `/Users/yay/rea-work/upstream/hermes-agent` (bukan bagian
  dari repo TAOS).
- **Metode**: clean-room dua fase.
  - **Fase A**: arsitektur dipelajari, lalu ditulis ulang sebagai pola abstrak di
    `01-spesifikasi-cleanroom.md`, tanpa kode, signature, atau nama internal.
  - **Fase B**: implementasi TAOS ditulis hanya dari dokumen spesifikasi dan rancangan.
- **REA** tidak dipakai untuk analisis, karena sumbernya repo source lengkap. Skill REA sendiri
  menetapkan analisis repo source dengan tools repo biasa. Alat analisis tidak mengubah status
  lisensi; yang menentukan adalah apakah kode disalin.
- **Kebijakan**: jangan menyalin atau mem-parafrase kode dari `upstream/` ke `taos/`. Jika kelak
  ada kode yang sengaja diambil, cantumkan copyright notice MIT Nous Research di file tersebut dan
  di `THIRD_PARTY_NOTICES.md`.
- Ini catatan teknis, bukan nasihat hukum.

## Sumber kedua: Agent-Reach (toolset `research`)

- **Sumber yang dipelajari**: Agent-Reach, lisensi MIT. Repo:
  https://github.com/Panniantong/Agent-Reach, tag `v1.6.1`, commit `7a38047a` (2026-11-03).
  Salinan lokal hanya untuk referensi: `/Users/yay/rea-work/upstream/agent-reach` (bukan bagian dari
  repo TAOS). Tidak dipasang dan tidak dijalankan.
- **Metode**: clean-room dua fase yang sama. Fase A dikerjakan agent terpisah yang hanya menulis
  `06-spesifikasi-cleanroom-research.md` (pola R1–R21, tanpa kode). Fase B (implementasi toolset
  `research` di F2) ditulis hanya dari dokumen itu.
- **Kebijakan**: sama seperti di atas. Nama dan path proyek ini juga dicek oleh
  `tests/architecture/test_cleanroom_provenance.py`.

