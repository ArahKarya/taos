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

# --- izin (tanpa mengikuti symlink: -h, -type f/d tanpa -L) --------------------------------

share_file() {  # berkas biasa milik TAOS_USER, bukan symlink
    local f="$1"
    [ -f "$f" ] && [ ! -L "$f" ] || return 0
    [ "$(stat -c %U "$f")" = "$TAOS_USER" ] || { say "skip $f (not owned by $TAOS_USER)"; return 0; }
    chgrp -h "$UI_GROUP" "$f"
    chmod 0640 "$f"
}

share_tree() {
    local t="$1"
    [ -d "$t" ] && [ ! -L "$t" ] || return 0
    # Folder tersembunyi (mis. skills/.backup) tetap privat. find tanpa -L tidak mengikuti link.
    find "$t" -name '.*' -prune -o -type d -user "$TAOS_USER" \
        -exec chgrp -h "$UI_GROUP" {} + -exec chmod 2750 {} +
    find "$t" -name '.*' -prune -o -type f -user "$TAOS_USER" \
        -exec chgrp -h "$UI_GROUP" {} + -exec chmod 0640 {} +
}

chgrp -h "$UI_GROUP" "$TAOS_HOME"
chmod 0750 "$TAOS_HOME"
if [ -d "$TAOS_HOME/profiles" ]; then
    chgrp -h "$UI_GROUP" "$TAOS_HOME/profiles"
    chmod 0750 "$TAOS_HOME/profiles"
fi

# Data Hub (docs/data-hub.md): pohon riwayat pasar BERSAMA semua profil. Folder induk 2750 bergrup
# taos-ui dibuat di sini karena daemon tidak bisa memasang setgid (RestrictSUIDSGID); folder dan
# berkas baru di bawahnya mewarisi grup taos-ui, lalu daemon/CLI menjaga berkas di 0640.
install -d -m 2750 "$HUB" "$HUB/market"
chown -h "$TAOS_USER:$UI_GROUP" "$HUB" "$HUB/market"
share_tree "$HUB"
say "data hub tree $HUB shared read-only with $UI_GROUP"

count=0
for dir in "${DIRS[@]+"${DIRS[@]}"}"; do
    [ -f "$dir/config.yaml" ] || { say "skip $dir (no config.yaml)"; continue; }
    chgrp -h "$UI_GROUP" "$dir"
    chmod 2750 "$dir"
    for f in "${SHARED_FILES[@]}"; do share_file "$dir/$f"; done
    for t in "${SHARED_TREES[@]}"; do share_tree "$dir/$t"; done
    for f in "${PRIVATE_FILES[@]}"; do
        if [ -e "$dir/$f" ] && [ ! -L "$dir/$f" ]; then chmod go-rwx "$dir/$f"; fi
    done
    # Socket penuh tetap 600 milik daemon (dibuat ulang tiap start, tetap 600).
    if [ -S "$dir/rpc.sock" ]; then chmod 0600 "$dir/rpc.sock"; fi
    # Token mode: berkas token dibaca dashboard, jadi milik taos-dash.
    if [ -f "$dir/dashboard.token" ] && [ ! -L "$dir/dashboard.token" ]; then
        chown -h "$DASH_USER:$DASH_USER" "$dir/dashboard.token"
        chmod 0600 "$dir/dashboard.token"
    fi
    say "profile $(basename "$dir") shared read-only with $UI_GROUP"
    count=$((count + 1))
done

say "done ($count profile(s)). Next: systemctl start taos-run@<p>, restart taos-dashboard@<p>;"
say "verify: sudo -u $DASH_USER TAOS_HOME=$TAOS_HOME /opt/taos/.venv/bin/taos dashboard-check-access --profile <p>"
