#!/usr/bin/env bash
# TAOS U3 (B60): pemisahan hak dashboard. Idempoten; jalankan sebagai root.
#
#   sudo deploy/provision-dashboard-user.sh [profil ...]     # tanpa argumen: semua profil
#
# Membuat user sistem `taos-dash` (tanpa login, tanpa home) dan grup `taos-ui`, lalu mengatur
# izin TAOS_HOME agar dashboard bisa MEMBACA config/skills/logs/journal dan menyambung ke
# rpc-ui.sock, tetapi TIDAK bisa membaca .env/kunci/signer, menyambung ke rpc.sock, atau menulis
# apa pun di profil. Hanya bit izin dan grup yang diubah: isi .env dan kunci tidak pernah dibaca
# atau diubah (.env hanya dipastikan 600). Folder profil diberi setgid (2750) sehingga berkas baru
# otomatis bergrup taos-ui; daemon (`taos run`) menjaga berkas bacaan di 0640 selama folder
# profil berbit setgid.
#
# Variabel: TAOS_HOME (default /var/lib/taos), TAOS_USER (taos), DASH_USER (taos-dash),
# UI_GROUP (taos-ui). Setelah ini: restart taos-run@<profil> lalu taos-dashboard@<profil>.
set -euo pipefail

TAOS_HOME="${TAOS_HOME:-/var/lib/taos}"
TAOS_USER="${TAOS_USER:-taos}"
DASH_USER="${DASH_USER:-taos-dash}"
UI_GROUP="${UI_GROUP:-taos-ui}"

die() { echo "error: $*" >&2; exit 1; }
say() { echo "provision: $*"; }

[ "$(id -u)" -eq 0 ] || die "run as root (sudo)"
id "$TAOS_USER" >/dev/null 2>&1 || die "daemon user $TAOS_USER does not exist"
[ -d "$TAOS_HOME" ] || die "$TAOS_HOME does not exist"
[ "$DASH_USER" != "$TAOS_USER" ] || die "DASH_USER must differ from TAOS_USER"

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

# Berkas di akar profil yang dibaca dashboard (sama dengan taos.config.share.SHARED_FILES).
SHARED_FILES=(config.yaml run.lock research_state.json trades.db trades.db-wal trades.db-shm
              state.db state.db-wal state.db-shm)
SHARED_TREES=(logs skills pipelines)
PRIVATE_FILES=(.env market.duckdb market.duckdb.wal)

share_file() {  # berkas biasa milik TAOS_USER, bukan symlink
    local f="$1"
    [ -f "$f" ] && [ ! -L "$f" ] || return 0
    [ "$(stat -c %U "$f")" = "$TAOS_USER" ] || { say "skip $f (not owned by $TAOS_USER)"; return 0; }
    chgrp "$UI_GROUP" "$f"
    chmod 0640 "$f"
}

share_tree() {
    local t="$1"
    [ -d "$t" ] && [ ! -L "$t" ] || return 0
    # Folder tersembunyi (mis. skills/.backup) tetap privat.
    find "$t" -name '.*' -prune -o -type d ! -type l -user "$TAOS_USER" \
        -exec chgrp "$UI_GROUP" {} + -exec chmod 2750 {} +
    find "$t" -name '.*' -prune -o -type f ! -type l -user "$TAOS_USER" \
        -exec chgrp "$UI_GROUP" {} + -exec chmod 0640 {} +
}

profile_dirs() {
    if [ "$#" -gt 0 ]; then
        for name in "$@"; do
            case "$name" in */*|.*|'') die "bad profile name: $name";; esac
            echo "$TAOS_HOME/profiles/$name"
        done
    else
        find "$TAOS_HOME/profiles" -mindepth 1 -maxdepth 1 -type d ! -name '.*' 2>/dev/null
    fi
}

chgrp "$UI_GROUP" "$TAOS_HOME"
chmod 0750 "$TAOS_HOME"
if [ -d "$TAOS_HOME/profiles" ]; then
    chgrp "$UI_GROUP" "$TAOS_HOME/profiles"
    chmod 0750 "$TAOS_HOME/profiles"
fi

count=0
while IFS= read -r dir; do
    [ -n "$dir" ] || continue
    [ -d "$dir" ] && [ ! -L "$dir" ] || die "profile directory $dir not found"
    [ -f "$dir/config.yaml" ] || { say "skip $dir (no config.yaml)"; continue; }
    chgrp "$UI_GROUP" "$dir"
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
        chown "$DASH_USER:$DASH_USER" "$dir/dashboard.token"
        chmod 0600 "$dir/dashboard.token"
    fi
    say "profile $(basename "$dir") shared read-only with $UI_GROUP"
    count=$((count + 1))
done < <(profile_dirs "$@")

say "done ($count profile(s)). Next: systemctl restart taos-run@<p> taos-dashboard@<p>;"
say "verify: sudo -u $DASH_USER TAOS_HOME=$TAOS_HOME /opt/taos/.venv/bin/taos dashboard-check-access --profile <p>"
