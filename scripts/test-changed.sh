#!/usr/bin/env bash
# Runs the tests a change reaches, plus static checks on the changed files.
#
# Usage: scripts/test-changed.sh [--plan] [--base REF] [FILE...]
#   FILE...   the changed files; without them, `git diff --name-only REF` plus untracked files
#   --base    the ref to diff against (default HEAD)
#   --plan    print the selection and the static checks without running them
#
# The tag check (scripts/check-test-tags.py) runs first; an untagged test fails the run.
# A changed file reaches a test file that names its basename. Rules, first match wins:
#   1. a test file                           -> itself
#   2. a file under plugins/reporails/       -> the tests tagged with that module, else the tests of its
#                                               subsystem (scripts/check-test-tags.py --select), plus every
#                                               test that names it (rule 3); no tag or subsystem
#                                               covers it -> FALLBACK full-suite, whoever names it
#   3. any other file some test (or the probe) names -> those tests
#   4. a test helper or fixture              -> FALLBACK full-suite
#   5. anything else                         -> no test reaches it
# The probe needs a logged-in `claude` CLI, so it only runs with RUN_PROBE=1.
# Set PYTEST_WRAPPER to a command to run pytest under (for example a memory cap).
# Exit codes: 0 all green, 1 a check failed, 2 usage error or a git command failed.
set -euo pipefail

TESTS_DIR=plugins/reporails/tests
PROBE=$TESTS_DIR/probe_helper_refusal.sh
PLAN=0
BASE=HEAD
FILES=()

while [ "$#" -gt 0 ]; do
  case "$1" in
    --plan) PLAN=1 ;;
    --base) BASE=${2:?--base needs a ref}; shift ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    -*) echo "Usage: scripts/test-changed.sh [--plan] [--base REF] [FILE...]" >&2; exit 2 ;;
    *) FILES+=("$1") ;;
  esac
  shift
done

cd "$(dirname "${BASH_SOURCE[0]}")/.."
if ! TOP=$(git rev-parse --show-toplevel); then
  echo "git rev-parse --show-toplevel failed" >&2; exit 2
fi
cd "$TOP"

if [ "${#FILES[@]}" -eq 0 ]; then
  if ! tracked=$(git diff --name-only "$BASE"); then
    echo "git diff --name-only $BASE failed" >&2; exit 2
  fi
  if ! untracked=$(git ls-files --others --exclude-standard); then
    echo "git ls-files --others --exclude-standard failed" >&2; exit 2
  fi
  while IFS= read -r f; do
    if [ -n "$f" ]; then FILES+=("$f"); fi
  done < <(printf '%s\n%s\n' "$tracked" "$untracked" | sort -u)
fi

if ! tag_out=$(python3 scripts/check-test-tags.py 2>&1); then
  echo "$tag_out"
  echo "FAIL scripts/check-test-tags.py" >&2
  exit 1
fi

mapfile -t CANDIDATES < <(ls "$TESTS_DIR"/test_*.py "$PROBE" 2>/dev/null)

declare -A SELECTED=()
FALLBACK=0
RUN_STATIC=()

# Prints the candidates whose text names the basename of $1. The tag checker's own test is left out:
# it lists other files' paths as fixture data, so its text names files it does not guard.
named_by() {
  local esc
  esc=$(basename "$1" | sed 's/[][\.*^$/]/\\&/g')
  grep -lE "(^|[^A-Za-z0-9_-])${esc}([^A-Za-z0-9_-]|\$)" "${CANDIDATES[@]}" 2>/dev/null \
    | grep -vxF "$1" | grep -vxF "$TESTS_DIR/test_test_tags.py" || true
}

for f in ${FILES[@]+"${FILES[@]}"}; do
  case "$f" in */__pycache__/*) continue ;; esac
  case "$f" in
    *.sh|*.py|*.js|*.mjs) if [ -f "$f" ]; then RUN_STATIC+=("$f"); fi ;;
  esac
  if [[ "$f" == "$TESTS_DIR"/test_*.py || "$f" == "$PROBE" ]]; then
    echo "rule 1 (test file): $f -> $f"
    SELECTED[$f]=1
    continue
  fi
  if [[ "$f" == "$TESTS_DIR"/* ]]; then
    echo "FALLBACK full-suite: $f (test helper or fixture; any test may use it)"
    FALLBACK=1
    continue
  fi
  if [[ "$f" == plugins/reporails/* ]]; then
    tagged=$(python3 scripts/check-test-tags.py --select "$f")
    if printf '%s\n' "$tagged" | grep -q '^FALLBACK reach-all:'; then
      echo "FALLBACK full-suite: $f (no tag or subsystem covers it)"
      FALLBACK=1
      continue
    fi
    nodes=$(printf '%s\n' "$tagged" | sed -n 's/^NODE //p')
    printf '%s\n' "$tagged" | sed -n 's/^NOTE /rule 2 (tags): /p'
    while IFS= read -r n; do SELECTED[$n]=1; done <<< "$nodes"
    hits=$(named_by "$f")
    if [ -n "$hits" ]; then
      echo "rule 3 (named by test): $f -> $(echo "$hits" | tr '\n' ' ')"
      for h in $hits; do SELECTED[$h]=1; done
    fi
    continue
  fi
  hits=$(named_by "$f")
  if [ -n "$hits" ]; then
    echo "rule 3 (named by test): $f -> $(echo "$hits" | tr '\n' ' ')"
    for h in $hits; do SELECTED[$h]=1; done
  else
    echo "rule 5: no test reaches $f"
  fi
done

PY_TESTS=()
RUN_PROBE_NOW=0
if [ "$FALLBACK" -eq 1 ]; then
  PY_TESTS=("$TESTS_DIR")
else
  if [ "${#SELECTED[@]}" -gt 0 ]; then
    for t in "${!SELECTED[@]}"; do
      if [ "$t" = "$PROBE" ]; then RUN_PROBE_NOW=1; else PY_TESTS+=("$t"); fi
    done
  fi
fi
if [ "${#PY_TESTS[@]}" -gt 0 ]; then
  mapfile -t PY_TESTS < <(printf '%s\n' "${PY_TESTS[@]}" | sort)
fi

if [ "${#PY_TESTS[@]}" -eq 0 ] && [ "$RUN_PROBE_NOW" -eq 0 ]; then
  echo "no tests reach this diff; static legs only"
else
  echo "selected tests: ${PY_TESTS[*]:-none}"
fi
if [ "$RUN_PROBE_NOW" -eq 1 ]; then echo "probe selected: $PROBE"; fi

STATUS=0
static_leg() {  # description, command...
  local desc=$1; shift
  if [ "$PLAN" -eq 1 ]; then echo "static: $desc"; return; fi
  if "$@" >/dev/null; then echo "ok   $desc"; else echo "FAIL $desc"; STATUS=1; fi
}

for f in ${RUN_STATIC[@]+"${RUN_STATIC[@]}"}; do
  case "$f" in
    *.sh) static_leg "bash -n $f" bash -n "$f" ;;
    *.py) static_leg "python -m py_compile $f" uv run python -m py_compile "$f" ;;
    *.js|*.mjs)
      if command -v node >/dev/null 2>&1; then static_leg "node --check $f" node --check "$f"
      else echo "skip node --check $f: node not installed"; fi ;;
  esac
done

if [ -f scripts/check-version.sh ]; then
  if ! command -v jq >/dev/null 2>&1; then
    echo "skip scripts/check-version.sh: jq not installed"
  elif [ "$PLAN" -eq 1 ]; then
    echo "static: scripts/check-version.sh"
  elif out=$(bash scripts/check-version.sh 2>&1); then
    echo "ok   scripts/check-version.sh: $out"
  else
    echo "FAIL scripts/check-version.sh: $out"; STATUS=1
  fi
fi

if [ "$PLAN" -eq 1 ]; then exit 0; fi

if [ "${#PY_TESTS[@]}" -gt 0 ]; then
  # shellcheck disable=SC2086
  ${PYTEST_WRAPPER:-} uv run --with pytest pytest -q "${PY_TESTS[@]}" || STATUS=1
fi
if [ "$RUN_PROBE_NOW" -eq 1 ]; then
  if [ "${RUN_PROBE:-0}" = 1 ]; then
    bash "$PROBE" || STATUS=1
  else
    echo "skip $PROBE: needs a logged-in claude CLI; set RUN_PROBE=1 to run it"
  fi
fi
exit "$STATUS"
