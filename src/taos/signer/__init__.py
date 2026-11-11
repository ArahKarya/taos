"""Signer Solana terpisah (F7-2, FR-SEC-04).

Kunci wallet hanya dimuat `taos.signer.key` di proses `taos signer`. Proses agent/OMS hanya
memakai `taos.signer.client` dan `taos.signer.protocol`, yang tidak menyentuh kunci.
"""
