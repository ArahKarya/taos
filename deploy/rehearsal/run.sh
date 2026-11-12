#!/usr/bin/env bash
# Gladi bersih Linux untuk control room U3: "Pi palsu" di Docker (Debian 13 arm64, systemd 257).
#
#   deploy/rehearsal/run.sh                 # uji HEAD cabang ini (git archive), hapus container
#   deploy/rehearsal/run.sh --ref <ref>     # uji ref lain
#   deploy/rehearsal/run.sh --worktree      # uji working tree (termasuk perubahan belum commit)
#   deploy/rehearsal/run.sh --keep          # biarkan container hidup untuk diperiksa
#   deploy/rehearsal/run.sh --skip-suite    # tanpa test suite penuh (lebih cepat, ~5 menit)
#
# Butuh Docker (Desktop) yang berjalan. Internet hanya untuk build image pertama (debian:trixie,
# uv, wheel uv.lock); container berjalan dengan --network none. Exit 0 = semua cek PASS.
# Lihat deploy/rehearsal/README.md.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"
NAME="${TAOS_REHEARSAL_NAME:-taos-rehearsal}"
IMAGE="${TAOS_REHEARSAL_IMAGE:-taos-rehearsal:latest}"
REF="HEAD"; KEEP=0; WORKTREE=0; CHECK_ARGS=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --ref) REF="$2"; shift 2 ;;
        --worktree) WORKTREE=1; shift ;;
        --keep) KEEP=1; shift ;;
        --skip-suite) CHECK_ARGS+=(--skip-suite); shift ;;
        --stable-seconds) CHECK_ARGS+=(--stable-seconds "$2"); shift 2 ;;
        -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

START=$(date +%s)
WORK="$(mktemp -d "${TMPDIR:-/tmp}/taos-rehearsal.XXXXXX")"
OUT="$ROOT/.rehearsal-out"
cleanup() {
    rm -rf "$WORK"
    if [[ "$KEEP" -eq 0 ]]; then docker rm -f "$NAME" >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT
say() { printf '\n== %s (%ss)\n' "$*" "$(( $(date +%s) - START ))"; }

docker info >/dev/null 2>&1 || { echo "Docker is not running" >&2; exit 2; }

# --- 1. kode yang diuji: git archive, persis seperti deploy ---------------------------------
if [[ "$WORKTREE" -eq 1 ]]; then
    # `git stash create` membuat commit sementara dari working tree TANPA menyentuh stack stash.
    SNAP="$(git -C "$ROOT" stash create)"; REF="${SNAP:-HEAD}"
fi
SHA="$(git -C "$ROOT" rev-parse "$REF")"
git -C "$ROOT" archive --format=tar -o "$WORK/taos.tar" "$SHA"
if [[ "$WORKTREE" -eq 0 && -n "$(git -C "$ROOT" status --porcelain -- src tests deploy)" ]]; then
    echo "note: uncommitted changes are NOT tested (use --worktree)" >&2
fi
say "testing $SHA ($(git -C "$ROOT" rev-parse --abbrev-ref HEAD))"

# --- 2. image (di-cache Docker; dibangun ulang bila uv.lock/Dockerfile/image berubah) --------
mkdir -p "$WORK/ctx"
cp "$HERE/Dockerfile" "$WORK/ctx/"
tar -xf "$WORK/taos.tar" -C "$WORK/ctx" pyproject.toml uv.lock README.md
cp -R "$HERE/image" "$WORK/ctx/rehearsal"
say "docker build $IMAGE"
docker build -q -t "$IMAGE" "$WORK/ctx" >/dev/null

# --- 3. Pi palsu: systemd sebagai PID 1, tanpa jaringan ------------------------------------
say "start container $NAME (systemd, --network none)"
docker rm -f "$NAME" >/dev/null 2>&1 || true
# /tmp boleh exec seperti di Pi: tmpfs Docker bawaan `noexec`, padahal test skrip provisi
# (review U3 M6) menjalankan shim perintah root dari tmp_path (gagal "run as root" tanpa ini).
docker run -d --name "$NAME" --hostname pi --privileged --cgroupns=private --network none \
    --tmpfs /run --tmpfs /run/lock --tmpfs /tmp:rw,exec,nosuid,nodev,mode=1777 \
    "$IMAGE" >/dev/null
for _ in $(seq 1 60); do
    state="$(docker exec "$NAME" systemctl is-system-running 2>/dev/null || true)"
    [[ "$state" == running || "$state" == degraded ]] && break
    sleep 1
done
echo "systemd: $state ($(docker exec "$NAME" systemctl --version | head -1))"
docker exec "$NAME" systemctl --failed --no-legend || true
docker cp "$HERE/image/." "$NAME:/usr/local/lib/taos-rehearsal/"
docker cp "$WORK/taos.tar" "$NAME:/root/taos.tar"

# --- 4. deploy seperti runbook, lalu cek ----------------------------------------------------
say "setup (runbook: install, profiles, provision U3, units)"
SETUP_OK=1
docker exec "$NAME" /usr/local/lib/taos-rehearsal/setup.sh /root/taos.tar || SETUP_OK=0

CHECKS_OK=0
if [[ "$SETUP_OK" -eq 1 ]]; then
    say "checks"
    docker exec "$NAME" /usr/local/lib/taos-rehearsal/checks.py /root/taos.tar \
        "${CHECK_ARGS[@]+"${CHECK_ARGS[@]}"}" && CHECKS_OK=1
fi

# --- 5. laporan -----------------------------------------------------------------------------
rm -rf "$OUT"; mkdir -p "$OUT"
docker cp "$NAME:/var/log/taos-rehearsal/." "$OUT/" >/dev/null 2>&1 || true
docker exec "$NAME" bash -c 'journalctl -b --no-pager -o short-iso \
    -u "taos-run@*" -u "taos-dashboard@*" -u "rehearsal-*"' >"$OUT/journal.log" 2>&1 || true
ELAPSED=$(( $(date +%s) - START ))
echo
echo "== TAOS Linux rehearsal: $SHA, $((ELAPSED / 60)) min $((ELAPSED % 60)) s"
if [[ -f "$OUT/results.jsonl" ]]; then
    python3 - "$OUT/results.jsonl" <<'PY'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
for r in rows:
    print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['name']}")
print(f"\n{sum(r['ok'] for r in rows)} PASS, {sum(not r['ok'] for r in rows)} FAIL")
PY
fi
[[ "$SETUP_OK" -eq 1 ]] || echo "FAIL  setup.sh (see $OUT/journal.log)"
echo "details: $OUT/ (results.jsonl, pytest.log, journal.log)"
if [[ "$KEEP" -eq 1 ]]; then
    echo "container kept: docker exec -it $NAME bash   (remove: docker rm -f $NAME)"
fi
[[ "$SETUP_OK" -eq 1 && "$CHECKS_OK" -eq 1 ]]
