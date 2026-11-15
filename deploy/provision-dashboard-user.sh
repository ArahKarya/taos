#!/usr/bin/env bash
# TAOS U3 (B60): pemisahan hak dashboard. Idempoten; jalankan sebagai root.
#
#   sudo systemctl stop taos-run@<profil> taos-dashboard@<profil>
#   sudo deploy/provision-dashboard-user.sh [--force] [profil ...]   # tanpa profil: semua profil
#
# Membuat user sistem `taos-dash` (tanpa login, tanpa home) dan grup `taos-ui`, lalu mengatur
# izin TAOS_HOME agar dashboard bisa MEMBACA config/skills/logs/journal dan menyambung ke
# rpc-ui.sock, tetapi TIDAK bisa membaca .env/kunci/signer, menyambung ke rpc.sock, atau menulis
# apa pun di profil. Hanya bit izin dan grup yang diubah: isi .env dan kunci tidak pernah dibaca
# atau diubah (.env hanya dipastikan 600). Folder profil diberi setgid (2750) sehingga berkas baru
# otomatis bergrup taos-ui; daemon (`taos run`) menjaga berkas bacaan di 0640 selama folder
# profil berbit setgid.
#
# Keamanan (review U3 M6): skrip ini berjalan sebagai root, jadi ia TIDAK PERNAH mengikuti
# symlink: symlink apa pun di TAOS_HOME/profil membuat skrip berhenti SEBELUM ada yang diubah
# (pesan jelas, operator memeriksa manual), dan chgrp/chown memakai -h. Skrip juga menolak jalan
# selagi unit `taos-run@*` ATAU `taos-dashboard@*` apa pun aktif (daemon bisa membuat berkas di
# tengah jalan; pohon data hub dibagi semua profil) kecuali --force. Urutan henti: daemon dulu,
# lalu dashboard. Tanpa systemd (mis. kontainer) pemeriksaan unit dilewati.
#
# Semua perubahan izin pada pohon milik taos lewat `deploy/share_tree.py` (fd O_NOFOLLOW dari
# TAOS_HOME, fchown/fchmod, berkas satu hardlink; yang ada tetapi ditolak = skrip berhenti), dijalankan
# `/usr/bin/python3 -I`; skrip dan pembantunya harus milik root dan tak bisa ditulis grup/lainnya.
# Butuh `python3` dan `runuser` (util-linux).
#
# Variabel: TAOS_HOME (default /var/lib/taos), TAOS_USER (taos), DASH_USER (taos-dash),
# UI_GROUP (taos-ui). Setelah ini: start taos-run@<profil> lalu taos-dashboard@<profil>.
set -euo pipefail

TAOS_HOME="${TAOS_HOME:-/var/lib/taos}"
TAOS_USER="${TAOS_USER:-taos}"
DASH_USER="${DASH_USER:-taos-dash}"
UI_GROUP="${UI_GROUP:-taos-ui}"
FORCE=0

die() { echo "error: $*" >&2; exit 1; }
say() { echo "provision: $*"; }

PROFILES=()
for arg in "$@"; do
    case "$arg" in
        --force) FORCE=1 ;;
        -*) die "unknown option: $arg" ;;
        *) PROFILES+=("$arg") ;;
    esac
done

[ "$(id -u)" -eq 0 ] || die "run as root (sudo)"
id "$TAOS_USER" >/dev/null 2>&1 || die "daemon user $TAOS_USER does not exist"
[ -d "$TAOS_HOME" ] && [ ! -L "$TAOS_HOME" ] || die "$TAOS_HOME does not exist (or is a symlink)"
[ "$DASH_USER" != "$TAOS_USER" ] || die "DASH_USER must differ from TAOS_USER"

# Skrip ini dan pembantunya dijalankan sebagai root: keduanya (dan folder yang memuatnya) harus
# milik root, tidak bisa ditulis lainnya, dan hanya bisa ditulis grup bila grupnya root (`git
# archive` + tar sebagai root menghasilkan 775 root:root, yang tetap hanya bisa ditulis root).
# PROVISION_TRUSTED_UID/GID hanya untuk test.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SHARE="$HERE/share_tree.py"
PY="/usr/bin/python3"
TRUSTED_UID="${PROVISION_TRUSTED_UID:-0}"
TRUSTED_GID="${PROVISION_TRUSTED_GID:-0}"
[ -x "$PY" ] || die "missing $PY"
"$PY" -I -c 'import os, stat, sys
uid, gid = int(sys.argv[1]), int(sys.argv[2])
for path in sys.argv[3:]:
    info = os.lstat(path)
    group_w = info.st_mode & 0o020 and info.st_gid != gid
    if stat.S_ISLNK(info.st_mode) or info.st_uid != uid or info.st_mode & 0o002 or group_w:
        sys.stderr.write("refusing: %s must be owned by root, not a symlink, not world-writable, group-writable only by group root\\n" % path)
        sys.exit(1)' "$TRUSTED_UID" "$TRUSTED_GID" "$HERE" "$SHARE" || die "untrusted script directory or helper"
[ -f "$SHARE" ] || die "missing $SHARE"

# Berkas di akar profil yang dibaca dashboard (sama dengan taos.config.share.SHARED_FILES).
SHARED_FILES=(config.yaml run.lock research_state.json trades.db trades.db-wal trades.db-shm
              state.db state.db-wal state.db-shm)
SHARED_TREES=(logs skills pipelines)
PRIVATE_FILES=(.env market.duckdb market.duckdb.wal)
HUB="$TAOS_HOME/data"   # Data Hub: riwayat pasar bersama semua profil (data/market)

profile_dirs() {
    if [ "${#PROFILES[@]}" -gt 0 ]; then
        for name in "${PROFILES[@]}"; do
            case "$name" in */*|.*|'') die "bad profile name: $name";; esac
            echo "$TAOS_HOME/profiles/$name"
        done
    else
        find "$TAOS_HOME/profiles" -mindepth 1 -maxdepth 1 ! -name '.*' 2>/dev/null
    fi
}

# --- pemeriksaan awal: SEBELUM apa pun diubah ----------------------------------------------

preflight() {
    local dir="$1" name links
    name="$(basename "$dir")"
    [ ! -L "$dir" ] || die "refusing: $dir is a symlink; fix it by hand first"
    [ -d "$dir" ] || die "profile directory $dir not found"
    links="$(find "$dir" -type l -print -quit)"
    [ -z "$links" ] || die "refusing: symlink found at $links (root must not follow symlinks);" \
        "remove or replace it, then run again"
    # .env tak boleh berakhir terbaca grup/lainnya: bukan milik taos = hentikan SEBELUM apa pun.
    if [ -e "$dir/.env" ] && [ "$(stat -c %U "$dir/.env")" != "$TAOS_USER" ]; then
        die "refusing: $dir/.env is not owned by $TAOS_USER; fix ownership by hand first"
    fi
    if [ "$FORCE" -eq 0 ] && command -v systemctl >/dev/null 2>&1 \
        && systemctl is-active --quiet "taos-run@$name"; then
        die "refusing: taos-run@$name is active; stop it first" \
            "(sudo systemctl stop taos-run@$name) or pass --force"
    fi
}

active_units() {  # semua taos-run@* dan taos-dashboard@* yang aktif (kosong bila tanpa systemd)
    command -v systemctl >/dev/null 2>&1 || return 0
    systemctl list-units --no-legend --plain --state=active 'taos-run@*' 'taos-dashboard@*' \
        2>/dev/null | awk '{print $1}'
}
if [ "$FORCE" -eq 0 ]; then
    running="$(active_units)"
    [ -z "$running" ] || die "refusing: still active: $(echo $running); stop the daemons first," \
        "then the dashboards (sudo systemctl stop 'taos-run@*' 'taos-dashboard@*') or pass --force"
fi
[ ! -L "$TAOS_HOME/profiles" ] || die "refusing: $TAOS_HOME/profiles is a symlink"
[ ! -L "$HUB" ] || die "refusing: $HUB is a symlink; fix it by hand first"
if [ -d "$HUB" ]; then
    links="$(find "$HUB" -type l -print -quit)"
    [ -z "$links" ] || die "refusing: symlink found at $links (root must not follow symlinks)"
fi
DIRS=()
while IFS= read -r dir; do
    [ -n "$dir" ] || continue
    preflight "$dir"
    DIRS+=("$dir")
done < <(profile_dirs)

# --- user dan grup ------------------------------------------------------------------------

if ! getent group "$UI_GROUP" >/dev/null; then
    groupadd --system "$UI_GROUP"
    say "group $UI_GROUP created"
fi
if ! id "$DASH_USER" >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin "$DASH_USER"
    say "user $DASH_USER created"
fi
# Hanya taos-dash di grup UI. User daemon TIDAK perlu (ia pemilik berkas).
usermod -a -G "$UI_GROUP" "$DASH_USER"
if id -nG "$TAOS_USER" | tr ' ' '\n' | grep -qx "$UI_GROUP"; then
    say "note: $TAOS_USER is in $UI_GROUP; not needed (harmless)"
fi

# --- izin: SEMUA perubahan pada pohon milik taos lewat deploy/share_tree.py ------------------
# Pohon itu dimiliki user daemon, yang bisa menukar entri dengan symlink kapan saja; `chmod`,
# `chgrp`, `chown` biasa (sebagai root) mengikuti symlink dan komponen jalur (TOCTOU). Pembantu
# membuka jalur dari TAOS_HOME komponen demi komponen dengan O_NOFOLLOW dan mengubah izin lewat fd
# (fchown/fchmod) hanya pada berkas biasa/folder milik taos (berkas: satu hardlink). Target yang
# ada tetapi ditolak menghentikan skrip. Root hanya mengubah TAOS_HOME sendiri (induknya milik root).

TAOS_UID="$(id -u "$TAOS_USER")"
TAOS_GID="$(id -g "$TAOS_USER")"
DASH_UID="$(id -u "$DASH_USER")"
DASH_GID="$(id -g "$DASH_USER")"
UI_GID="$(getent group "$UI_GROUP" | cut -d: -f3)"
case "$TAOS_UID$TAOS_GID$DASH_UID$DASH_GID$UI_GID" in
    *[!0-9]*|'') die "cannot resolve uid/gid of $TAOS_USER, $DASH_USER or $UI_GROUP";;
esac

share() {  # share <opsi...> <aksi> <jalur...>
    "$PY" -I "$SHARE" --root "$TAOS_HOME" --uid "$TAOS_UID" "$@"
}
share_file() { share --gid "$UI_GID" --lenient file "$1"; }  # berkas bersama milik lain: dilewati
share_tree() { share --gid "$UI_GID" tree "$1"; }

# TAOS_HOME sendiri berada di bawah induk milik root (/var/lib), jadi tak bisa ditukar taos.
chgrp -h "$UI_GROUP" "$TAOS_HOME"
chmod 0750 "$TAOS_HOME"
if [ -d "$TAOS_HOME/profiles" ]; then
    share --gid "$UI_GID" --mode 0750 dir "$TAOS_HOME/profiles"
fi

# Data Hub (docs/data-hub.md): pohon riwayat pasar BERSAMA semua profil. Folder induk 2750 bergrup
# taos-ui dibuat di sini karena daemon tidak bisa memasang setgid (RestrictSUIDSGID); folder dan
# berkas baru di bawahnya mewarisi grup taos-ui, lalu daemon/CLI menjaga berkas di 0640.
# Dibuat SEBAGAI taos (root tak menyentuh jalur di pohon taos), lalu diberi grup + 2750 lewat fd.
runuser -u "$TAOS_USER" -- mkdir -p "$HUB/market"
for d in "$HUB" "$HUB/market"; do share --gid "$UI_GID" dir "$d"; done
share_tree "$HUB"
say "data hub tree $HUB shared read-only with $UI_GROUP"

# Lintasan 1: SEMUA pohon/berkas bersama (semua profil) dulu.
count=0
PREPARED=()
for dir in "${DIRS[@]+"${DIRS[@]}"}"; do
    [ -f "$dir/config.yaml" ] || { say "skip $dir (no config.yaml)"; continue; }
    share --gid "$UI_GID" dir "$dir"
    for f in "${SHARED_FILES[@]}"; do share_file "$dir/$f"; done
    for t in "${SHARED_TREES[@]}"; do share_tree "$dir/$t"; done
    PREPARED+=("$dir")
    count=$((count + 1))
done

# Lintasan 2 (SESUDAH semua pohon, supaya hardlink dari pohon bersama tak melebarkan apa pun):
# rahasia dikencangkan ke 0600 dan grup taos; token diserahkan ke taos-dash; soket 0600.
for dir in "${PREPARED[@]+"${PREPARED[@]}"}"; do
    for f in "${PRIVATE_FILES[@]}"; do
        share --gid "$TAOS_GID" --mode 0600 file "$dir/$f" \
            || die "refusing to leave $dir/$f in an unknown state (see the message above)"
    done
    # Socket penuh tetap 600 milik daemon (dibuat ulang tiap start, tetap 600).
    # (chmod dijalankan SEBAGAI taos: hanya bisa mengubah miliknya sendiri, tak ada eskalasi.)
    if [ -S "$dir/rpc.sock" ]; then runuser -u "$TAOS_USER" -- chmod 0600 "$dir/rpc.sock"; fi
    # Token mode: berkas token dibaca dashboard, jadi milik taos-dash (fd, bukan chown jalur).
    share --to-uid "$DASH_UID" --to-gid "$DASH_GID" --mode 0600 handover "$dir/dashboard.token" \
        || die "refusing to hand over $dir/dashboard.token (see the message above)"
    say "profile $(basename "$dir") shared read-only with $UI_GROUP"
done

say "done ($count profile(s)). Next: systemctl start taos-run@<p>, restart taos-dashboard@<p>;"
say "verify: sudo -u $DASH_USER TAOS_HOME=$TAOS_HOME /opt/taos/.venv/bin/taos dashboard-check-access --profile <p>"
