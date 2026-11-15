#!/bin/bash
# Pasang TAOS di "Pi palsu" persis seperti runbook (bagian 3, 4, 5, U3). Root, di dalam container.
#
#   setup.sh <taos.tar>      # hasil `git archive` cabang yang diuji
#
# Urutan meniru deploy pertama di Pi: user taos -> /opt/taos dari arsip -> uv sync --frozen
# --no-dev dengan Python sistem -> unit -> taos init profil -> config -> start taos-run (migrasi)
# -> STOP taos-run -> provisi taos-dash -> TLS -> start taos-run + taos-dashboard.
# Satu-satunya penyimpangan dari Pi (khusus gladi): UV_OFFLINE=1 (cache dari image) dan CA gladi
# ditambahkan ke bundle certifi venv agar httpx mempercayai pasar palsu lokal.
set -euo pipefail

ARCHIVE="$1"
HERE=/usr/local/lib/taos-rehearsal
PROFILES=(binance-testnet hl-perps-paper)
export UV_OFFLINE=1 UV_CACHE_DIR=/var/cache/uv UV_PYTHON_DOWNLOADS=never

say() { echo "setup: $*"; }
taos() { sudo -u taos TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos "$@"; }  # runbook bagian 3
as_taos_py() { sudo -u taos TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/python "$@"; }

wait_active() {  # wait_active <unit> <detik>
    local unit="$1" limit="$2" i
    for ((i = 0; i < limit; i++)); do
        systemctl is-active --quiet "$unit" && return 0
        sleep 1
    done
    systemctl status "$unit" --no-pager -l | tail -n 30 >&2 || true
    return 1
}

wait_socket() {  # wait_socket <path> <detik>
    local path="$1" limit="$2" i
    for ((i = 0; i < limit; i++)); do
        [ -S "$path" ] && return 0
        sleep 1
    done
    return 1
}

# --- bagian 3: instalasi -------------------------------------------------------------------
say "user taos"
id taos >/dev/null 2>&1 || useradd --system --home-dir /var/lib/taos --create-home \
    --shell /usr/sbin/nologin taos
chmod 700 /var/lib/taos

say "kode di /opt/taos (git archive) + uv sync --frozen --no-dev --python /usr/bin/python3"
mkdir -p /opt/taos && chown admin /opt/taos
# Seperti deploy di Pi (`git archive | sudo tar -x -C /opt/taos`): kode milik root, hanya .venv
# milik admin. Skrip provisi (dijalankan root) menolak kode yang bukan milik root.
tar -xf - --no-same-owner -C /opt/taos <"$ARCHIVE"
(cd /opt/taos && sudo -u admin env UV_OFFLINE=1 UV_CACHE_DIR=/var/cache/uv \
    UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-dev --python /usr/bin/python3 -q)
CERTIFI="$(/opt/taos/.venv/bin/python -c 'import certifi; print(certifi.where())')"
grep -q 'TAOS rehearsal CA' "$CERTIFI" || {
    printf '\n# TAOS rehearsal CA (fake market, NOT on the Pi)\n' >>"$CERTIFI"
    cat /etc/taos-rehearsal/market/ca.pem >>"$CERTIFI"
}

say "unit"
install -m 644 /opt/taos/deploy/taos-run@.service /etc/systemd/system/
systemctl daemon-reload

# --- bagian 4: profil ---------------------------------------------------------------------
for p in "${PROFILES[@]}"; do
    if [ ! -d "/var/lib/taos/profiles/$p" ]; then
        taos init "$p" >/dev/null
    fi
    install -m 644 "$HERE/profiles/dashboard.yaml" "$HERE/profiles/$p.yaml" /tmp/
    as_taos_py "$HERE/patch_config.py" "/var/lib/taos/profiles/$p/config.yaml" "/tmp/$p.yaml"
    as_taos_py "$HERE/patch_config.py" "/var/lib/taos/profiles/$p/config.yaml" /tmp/dashboard.yaml
    say "profil $p dibuat"
done
# Satu strategi script aktif per profil (tanpa LLM), untuk pause/un-pause dan backtest.
sudo -u taos sed -i 's/^status: draft$/status: active/' \
    /var/lib/taos/profiles/binance-testnet/skills/ema-trend-4h/SKILL.md \
    /var/lib/taos/profiles/hl-perps-paper/skills/ema-trend-perps-4h/SKILL.md

# --- TLS (runbook "TLS opsional": penyalinan pertama manual) -------------------------------
if [ ! -f /var/lib/taos/tls/fullchain.pem ]; then
    work="$(mktemp -d)"
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 90 \
        -subj "/CN=pi.tail-rehearsal.ts.net" -keyout "$work/privkey.pem" -out "$work/fullchain.pem" \
        -addext "subjectAltName=DNS:pi.tail-rehearsal.ts.net,IP:100.100.1.1" 2>/dev/null
    install -d -o taos -g taos -m 700 /var/lib/taos/tls
    install -o taos -g taos -m 644 "$work/fullchain.pem" /var/lib/taos/tls/
    install -o taos -g taos -m 600 "$work/privkey.pem" /var/lib/taos/tls/
    install -m 644 "$work/fullchain.pem" /etc/taos-rehearsal/dashboard-ca.pem
    rm -rf "$work"
fi

# --- bagian 5: layanan (start pertama = migrasi journal) -----------------------------------
for p in "${PROFILES[@]}"; do
    systemctl enable --now "taos-run@$p" 2>/dev/null
    wait_active "taos-run@$p" 90 || { echo "setup: taos-run@$p did not start" >&2; exit 1; }
    wait_socket "/var/lib/taos/profiles/$p/rpc.sock" 90 || {
        echo "setup: taos-run@$p has no rpc.sock" >&2; exit 1; }
done

# --- U3: pemisahan hak (runbook "Aksi tulis dari web", langkah 1) --------------------------
say "U3 provisi: stop taos-run dulu"
for p in "${PROFILES[@]}"; do systemctl stop "taos-run@$p"; done
for p in "${PROFILES[@]}"; do /opt/taos/deploy/provision-dashboard-user.sh "$p"; done
install -m 644 /opt/taos/deploy/taos-dashboard@.service /etc/systemd/system/
systemctl daemon-reload
# Kunci TLS milik taos-dash dan folder bisa dimasuki taos-dash (runbook U3).
chown taos-dash: /var/lib/taos/tls/fullchain.pem /var/lib/taos/tls/privkey.pem
chmod 755 /var/lib/taos/tls

for p in "${PROFILES[@]}"; do
    systemctl restart "taos-run@$p"
done
for p in "${PROFILES[@]}"; do
    wait_active "taos-run@$p" 90 || { echo "setup: taos-run@$p did not restart" >&2; exit 1; }
    wait_socket "/var/lib/taos/profiles/$p/rpc-ui.sock" 90 || {
        echo "setup: taos-run@$p has no rpc-ui.sock" >&2; exit 1; }
done

# --- dashboard: SATU instance untuk kedua profil --------------------------------------------
# Dua instance taos-dashboard@ dengan bind:port yang sama (config identik) bentrok: yang kedua
# gagal "Address already in use". Seperti di Pi: satu instance melayani kedua profil lewat drop-in
# (ExecStart dengan --profile kedua + InaccessiblePaths untuk rahasia profil kedua).
second="${PROFILES[1]}"
install -d /etc/systemd/system/taos-dashboard@${PROFILES[0]}.service.d
cat >/etc/systemd/system/taos-dashboard@${PROFILES[0]}.service.d/profiles.conf <<EOF
[Service]
ExecStart=
ExecStart=/opt/taos/.venv/bin/taos dashboard --profile %i --profile $second
InaccessiblePaths=-/var/lib/taos/profiles/$second/.env -/var/lib/taos/profiles/$second/rpc.sock -/var/lib/taos/profiles/$second/market.duckdb
EOF
systemctl daemon-reload
systemctl enable --now "taos-dashboard@${PROFILES[0]}" 2>/dev/null
wait_active "taos-dashboard@${PROFILES[0]}" 60 || { echo "setup: dashboard did not start" >&2; exit 1; }
for ((i = 0; i < 60; i++)); do
    ip netns exec tailnet-client curl -s -o /dev/null --interface 100.101.1.2 \
        --cacert /etc/taos-rehearsal/dashboard-ca.pem \
        --resolve pi.tail-rehearsal.ts.net:8443:100.100.1.1 \
        https://pi.tail-rehearsal.ts.net:8443/api/v1/session && break
    sleep 1
done
say "selesai: 2 daemon + dashboard berjalan"
