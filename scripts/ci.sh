#!/usr/bin/env bash
# CI lokal: cek yang sama dengan .github/workflows/ci.yml, dijalankan pada commit tertentu di
# worktree bersih (bukan working tree yang mungkin kotor). Dipakai sebagai gerbang merge selama
# GitHub Actions tidak tersedia (kuota menit repo privat habis).
#
#   scripts/ci.sh                 # uji HEAD
#   scripts/ci.sh <ref> [--pr N]  # uji ref; --pr menulis hasilnya sebagai komentar PR
#
# Exit 0 hanya bila SEMUA job lulus.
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
WORK="$(mktemp -d "${TMPDIR:-/tmp}/taos-ci.XXXXXX")"
LOG="$WORK/ci.log"
trap 'git -C "$ROOT" worktree remove --force "$WORK/src" >/dev/null 2>&1; rm -rf "$WORK"' EXIT

git -C "$ROOT" worktree add --detach "$WORK/src" "$SHA" >/dev/null 2>&1 || {
  echo "cannot create worktree for $SHA" >&2; exit 2; }
cd "$WORK/src" || exit 2

declare -a RESULTS=()
FAILED=0

job() {  # job <nama> <perintah...>
  local name="$1"; shift
  local start=$SECONDS
  if "$@" >>"$LOG" 2>&1; then
    RESULTS+=("✅ $name ($((SECONDS - start)) s)")
  else
    RESULTS+=("❌ $name ($((SECONDS - start)) s)")
    FAILED=1
  fi
}

for py in 3.12 3.14; do
  export UV_PROJECT_ENVIRONMENT="$WORK/venv-$py"
  echo "== python $py" >>"$LOG"
  if ! uv sync --locked --all-extras --python "$py" >>"$LOG" 2>&1; then
    RESULTS+=("❌ uv sync (Python $py)"); FAILED=1; continue
  fi
  if [[ "$py" == "3.12" ]]; then
    job "Lint (ruff)" bash -c "uv run --no-sync ruff check . && uv run --no-sync ruff format --check ."
    job "Type (pyright strict)" uv run --no-sync pyright
    job "Architecture (clean-room, lisensi, no-float)" uv run --no-sync pytest tests/architecture -q
  fi
  # Pengaman yang sama dengan CI: test tidak boleh menyentuh ~/.taos.
  job "Test (Python $py)" env TAOS_HOME="$WORK/taos-home-guard-$py" \
    bash -c "uv run --no-sync pytest -q -p no:cacheprovider --cov --cov-report=term && uv run --no-sync taos --version"
  # NFR-05: ambang coverage per paket (scripts/check_coverage.py membaca .coverage di atas).
  job "Coverage per package (Python $py, NFR-05)" uv run --no-sync python scripts/check_coverage.py
done

# FR-SEC-06: audit kerentanan uv.lock (scripts/audit_deps.py); offline -> lulus dengan label skip.
job "Dependency audit (pip-audit, FR-SEC-06)" uv run --no-sync python scripts/audit_deps.py
AUDIT_SKIP="$(grep -m1 '^dependency audit skipped' "$LOG")" && RESULTS+=("⚠️ ${AUDIT_SKIP}")

SUMMARY="$(grep -E '^[0-9]+ passed|^TOTAL' "$LOG" | sed 's/^/    /')"
REPORT="## CI lokal (\`scripts/ci.sh\`)

Commit \`${SHA:0:7}\` · $(uname -sm) · $(date -u '+%Y-%m-%d %H:%M UTC')

$(printf -- '- %s\n' "${RESULTS[@]}")

\`\`\`
$SUMMARY
\`\`\`"

echo "$REPORT"
if [[ $FAILED -ne 0 ]]; then
  echo; echo "--- log (tail) ---"; tail -60 "$LOG"
fi
if [[ -n "$PR" ]]; then
  gh pr comment "$PR" --body "$REPORT" >/dev/null && echo "posted to PR #$PR"
fi
exit $FAILED
