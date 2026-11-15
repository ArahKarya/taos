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
# selagi `taos-run@<profil>` aktif (daemon bisa membuat berkas di tengah jalan) kecuali --force.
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
    if [ "$FORCE" -eq 0 ] && command -v systemctl >/dev/null 2>&1 \
        && systemctl is-active --quiet "taos-run@$name"; then
        die "refusing: taos-run@$name is active; stop it first" \
            "(sudo systemctl stop taos-run@$name) or pass --force"
    fi
}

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
# Pohon itu dimiliki user daemon, yang bisa menukar entri dengan symlink kapan saja; `chmod` dan
# `chgrp` biasa (sebagai root) mengikuti symlink dan komponen jalur (TOCTOU). Pembantu Python
# mengubah izin lewat fd `O_NOFOLLOW` (fchown/fchmod) dan hanya pada berkas biasa/folder milik
# taos. Root hanya membuat/memperbaiki folder paling atas.

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SHARE="$HERE/share_tree.py"
[ -f "$SHARE" ] && [ ! -L "$SHARE" ] || die "missing $SHARE"
TAOS_UID="$(id -u "$TAOS_USER")"
UI_GID="$(getent group "$UI_GROUP" | cut -d: -f3)"
case "$TAOS_UID$UI_GID" in *[!0-9]*|'') die "cannot resolve uid of $TAOS_USER / gid of $UI_GROUP";; esac

share() {  # share <aksi> [opsi...] <jalur...>
    python3 "$SHARE" --uid "$TAOS_UID" "$@"
}
share_file() { share --gid "$UI_GID" file "$1"; }
share_tree() { share --gid "$UI_GID" tree "$1"; }

# TAOS_HOME sendiri berada di bawah induk milik root (/var/lib), jadi tak bisa ditukar taos.
chgrp -h "$UI_GROUP" "$TAOS_HOME"
chmod 0750 "$TAOS_HOME"
if [ -d "$TAOS_HOME/profiles" ]; then
    share --gid "$UI_GID" --mode 0750 dir "$TAOS_HOME/profiles"  # milik taos: lewat fd
fi

# Data Hub (docs/data-hub.md): pohon riwayat pasar BERSAMA semua profil. Folder induk 2750 bergrup
# taos-ui dibuat di sini karena daemon tidak bisa memasang setgid (RestrictSUIDSGID); folder dan
# berkas baru di bawahnya mewarisi grup taos-ui, lalu daemon/CLI menjaga berkas di 0640.
for d in "$HUB" "$HUB/market"; do
    # Hanya yang BELUM ada dibuat root; yang sudah ada (milik taos) diubah lewat fd, bukan jalur.
    [ -e "$d" ] || { install -d -m 2750 "$d"; chown -h "$TAOS_USER:$UI_GROUP" "$d"; }
    share --gid "$UI_GID" dir "$d"
done
share_tree "$HUB"
say "data hub tree $HUB shared read-only with $UI_GROUP"

count=0
for dir in "${DIRS[@]+"${DIRS[@]}"}"; do
    [ -f "$dir/config.yaml" ] || { say "skip $dir (no config.yaml)"; continue; }
    share --gid "$UI_GID" dir "$dir"
    for f in "${SHARED_FILES[@]}"; do share_file "$dir/$f"; done
    for t in "${SHARED_TREES[@]}"; do share_tree "$dir/$t"; done
    for f in "${PRIVATE_FILES[@]}"; do
        if [ -e "$dir/$f" ] && [ ! -L "$dir/$f" ]; then share --mode 0600 file "$dir/$f"; fi
    done
    # Socket penuh tetap 600 milik daemon (dibuat ulang tiap start, tetap 600).
    # (chmod dijalankan SEBAGAI taos: hanya bisa mengubah miliknya sendiri, tak ada eskalasi.)
    if [ -S "$dir/rpc.sock" ]; then runuser -u "$TAOS_USER" -- chmod 0600 "$dir/rpc.sock"; fi
    # Token mode: berkas token dibaca dashboard, jadi milik taos-dash.
    if [ -f "$dir/dashboard.token" ] && [ ! -L "$dir/dashboard.token" ]; then
        share --mode 0600 file "$dir/dashboard.token"   # selagi milik taos, lalu serahkan
        chown -h "$DASH_USER:$DASH_USER" "$dir/dashboard.token"
    fi
    say "profile $(basename "$dir") shared read-only with $UI_GROUP"
    count=$((count + 1))
done

say "done ($count profile(s)). Next: systemctl start taos-run@<p>, restart taos-dashboard@<p>;"
say "verify: sudo -u $DASH_USER TAOS_HOME=$TAOS_HOME /opt/taos/.venv/bin/taos dashboard-check-access --profile <p>"
