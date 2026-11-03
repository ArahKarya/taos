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
