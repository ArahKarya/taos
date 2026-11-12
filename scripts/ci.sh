#!/usr/bin/env bash
# CI lokal: cek yang sama dengan .github/workflows/ci.yml, dijalankan pada commit tertentu di
# worktree bersih (bukan working tree yang mungkin kotor). Dipakai sebagai gerbang merge selama
# GitHub Actions tidak tersedia (kuota menit repo privat habis).
#
#   scripts/ci.sh                 # uji HEAD
#   scripts/ci.sh <ref> [--pr N]  # uji ref; --pr menulis hasilnya sebagai komentar PR
#
# Exit 0 hanya bila SEMUA langkah lulus. Log lengkap run terakhir selalu disimpan di
# $TAOS_CI_LOG (default: <tmp>/taos-ci-last.log) dan path-nya dicetak di akhir, agar exit code
# yang tidak terjelaskan bisa ditelusuri: tiap langkah ditandai `== step: <nama>` dan
# `== exit <kode>: <nama>` di log.
#
# Test dijalankan paralel dengan pytest-xdist. TAOS_TEST_WORKERS mengatur jumlah worker:
# `auto` (default, satu per inti CPU), angka (mis. 6), atau `0` untuk run serial tanpa xdist
# (berguna saat men-debug test yang gagal hanya di salah satu mode).
set -uo pipefail

REF="HEAD"
PR=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --pr) PR="$2"; shift 2 ;;
    *) REF="$1"; shift ;;
  esac
done

ROOT="$(git rev-parse --show-toplevel)"
SHA="$(git -C "$ROOT" rev-parse "$REF")"
TMP_BASE="${TMPDIR:-/tmp}"
TMP_BASE="${TMP_BASE%/}"  # TMPDIR macOS berakhiran "/"
WORK="$(mktemp -d "$TMP_BASE/taos-ci.XXXXXX")"
LOG="$WORK/ci.log"
KEEP_LOG="${TAOS_CI_LOG:-$TMP_BASE/taos-ci-last.log}"

cleanup() {
  cp "$LOG" "$KEEP_LOG" || echo "warning: could not keep the CI log at $KEEP_LOG" >&2
  git -C "$ROOT" worktree remove --force "$WORK/src" >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

: >"$LOG"
git -C "$ROOT" worktree add --detach "$WORK/src" "$SHA" >>"$LOG" 2>&1 || {
  echo "cannot create worktree for $SHA (log: $KEEP_LOG)" >&2; exit 2; }
cd "$WORK/src" || exit 2

WORKERS="${TAOS_TEST_WORKERS:-auto}"
declare -a XDIST=()
if [[ "$WORKERS" != "0" ]]; then
  XDIST=(-n "$WORKERS")
fi

declare -a RESULTS=()
declare -a FAILED_STEPS=()

record() {  # record <nama> <exit> <detik>
  local name="$1" code="$2" secs="$3"
  echo "== exit $code: $name" >>"$LOG"
  if [[ "$code" -eq 0 ]]; then
    RESULTS+=("✅ $name ($secs s)")
  else
    RESULTS+=("❌ $name ($secs s, exit $code)")
    FAILED_STEPS+=("$name (exit $code)")
  fi
}

job() {  # job <nama> <perintah...>
  local name="$1"; shift
  local start=$SECONDS code=0
  echo "== step: $name" >>"$LOG"
  "$@" >>"$LOG" 2>&1 || code=$?
  record "$name" "$code" "$((SECONDS - start))"
  return "$code"
}

for py in 3.12 3.14; do
  export UV_PROJECT_ENVIRONMENT="$WORK/venv-$py"
  job "uv sync (Python $py)" uv sync --locked --all-extras --python "$py" || continue
  if [[ "$py" == "3.12" ]]; then
    job "Lint (ruff)" bash -c "uv run --no-sync ruff check . && uv run --no-sync ruff format --check ."
    job "Type (pyright strict)" uv run --no-sync pyright
    job "Architecture (clean-room, lisensi, no-float)" uv run --no-sync pytest tests/architecture -q
  fi
  # Pengaman yang sama dengan CI: test tidak boleh menyentuh ~/.taos. Coverage di bawah
  # fail_under membuat langkah ini gagal walau semua test lulus: lihat baris "FAIL Required".
  # Baris "nanobind: leaked ..." saat interpreter keluar (duckdb 2.0) tidak mengubah exit code.
  # Dengan xdist, pytest-cov menggabungkan data tiap worker ke satu .coverage sebelum laporan.
  # Bentuk ${XDIST[@]+...}: bash 3.2 (macOS) menganggap array kosong "unbound" di bawah set -u.
  job "Test + coverage (Python $py)" env TAOS_HOME="$WORK/taos-home-guard-$py" \
    uv run --no-sync pytest -q -p no:cacheprovider ${XDIST[@]+"${XDIST[@]}"} \
    --cov --cov-report=term
  # NFR-05: ambang coverage per paket (scripts/check_coverage.py membaca .coverage di atas).
  job "Coverage per package (Python $py, NFR-05)" uv run --no-sync python scripts/check_coverage.py
  job "CLI smoke: taos --version (Python $py)" uv run --no-sync taos --version
done

# FR-SEC-06: audit kerentanan uv.lock (scripts/audit_deps.py); offline -> lulus dengan label skip.
job "Dependency audit (pip-audit, FR-SEC-06)" uv run --no-sync python scripts/audit_deps.py
AUDIT_SKIP="$(grep -m1 '^dependency audit skipped' "$LOG")" && RESULTS+=("⚠️ ${AUDIT_SKIP}")

# Baris ringkasan pytest SELALU disertakan, juga yang gagal ("2 failed, 3034 passed"): dulu hanya
# baris "N passed" yang diambil, sehingga run gagal tampak hijau di ringkasan.
SUMMARY="$(grep -E '^== exit [1-9]|^[0-9]+ (passed|failed)|^=+ .*[0-9]+ (passed|failed)|^TOTAL|FAIL Required|^(FAILED|ERROR) |^coverage ' "$LOG" | sed 's/^/    /')"
REPORT="## CI lokal (\`scripts/ci.sh\`)

Commit \`${SHA:0:7}\` · $(uname -sm) · $(date -u '+%Y-%m-%d %H:%M UTC')

$(printf -- '- %s\n' "${RESULTS[@]}")

\`\`\`
$SUMMARY
\`\`\`"

echo "$REPORT"
FAILED=0
if [[ ${#FAILED_STEPS[@]} -gt 0 ]]; then
  FAILED=1
  echo; echo "--- failed step(s) ---"; printf '  %s\n' "${FAILED_STEPS[@]}"
  echo; echo "--- log (tail) ---"; tail -60 "$LOG"
fi
echo; echo "full log: $KEEP_LOG"
if [[ -n "$PR" ]]; then
  gh pr comment "$PR" --body "$REPORT" >/dev/null && echo "posted to PR #$PR"
fi
exit $FAILED
