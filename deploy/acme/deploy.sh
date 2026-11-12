#!/bin/sh
# Hook certbot (deploy): salin sertifikat + kunci ke folder milik user layanan, 0600, lalu
# pindahkan sekaligus. Dashboard TAOS memuat ulang sendiri saat berkas berubah (tanpa restart)
# dan menolak symlink serta kunci milik user lain, jadi berkas certbot tidak dipakai langsung.
set -eu
SRC="${RENEWED_LINEAGE:?dijalankan oleh certbot}"
DST="${TAOS_TLS_DIR:-/var/lib/taos/tls}"
OWNER="${TAOS_TLS_OWNER:-taos}"
install -d -m 700 -o "$OWNER" -g "$OWNER" "$DST"
install -m 600 -o "$OWNER" -g "$OWNER" "$SRC/fullchain.pem" "$DST/fullchain.pem.new"
install -m 600 -o "$OWNER" -g "$OWNER" "$SRC/privkey.pem" "$DST/privkey.pem.new"
mv -f "$DST/privkey.pem.new" "$DST/privkey.pem"
mv -f "$DST/fullchain.pem.new" "$DST/fullchain.pem"
