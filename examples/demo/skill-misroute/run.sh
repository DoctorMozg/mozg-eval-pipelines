#!/usr/bin/env bash
# The misroute demo: the eval catches a skill that fires on the wrong prompt, then passes the fix.
# Usage: run.sh [--live | --record]. Default replays recorded Claude sessions and costs nothing.
set -euo pipefail

demo="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$demo/../../.." && pwd)"
mode=replay
case "${1:-}" in
  "") ;;
  --live) mode=live ;;
  --record) mode=record ;;
  *) echo "usage: $0 [--live | --record]" >&2; exit 2 ;;
esac

if [[ -f "$repo/pyproject.toml" ]] && command -v uv >/dev/null; then
  mzeval=(uv run --quiet --frozen --project "$repo" mzeval)
else
  mzeval=(mzeval)
fi

driver=(--driver claude)
if [[ $mode != live ]]; then
  driver+=(--executable "$demo/stand_in_claude.py")
fi
if [[ $mode == record ]]; then
  export MZDEMO_MODE=record
  MZDEMO_CLAUDE="$(command -v claude)"
  export MZDEMO_CLAUDE
  rm -f "$demo"/recordings/*.jsonl "$demo"/recordings/*.exit
fi

work="$(mktemp -d -t mzeval-demo-XXXXXX)"
trap 'rm -rf "$work"' EXIT
cp -r "$demo/plugin" "$demo/cases" "$work/"
mkdir "$work/state"
export MZDEMO_STATE="$work/state"
cd "$work"

bold=$'\e[1m' reset=$'\e[0m'
step() { printf '\n%s== %s%s\n' "$bold" "$1" "$reset"; }

eval_run() {
  local log="$1" code=0
  "${mzeval[@]}" run cases "${driver[@]}" | tee "$log" || code=$?
  echo "exit code $code"
  return 0
}

step "1. Run the evals on the plugin as shipped"
eval_run before.log
step "2. Fix the two skill descriptions"
sed -e $'s/^-[^-].*/\e[31m&\e[0m/' -e $'s/^+[^+].*/\e[32m&\e[0m/' "$demo/fix.diff"
patch -s -p0 <"$demo/fix.diff"
step "3. Run the same evals again"
eval_run after.log
step "4. Compare the fixed run with the broken one"
before_id="$(sed -n 's/^run \([^:]*\):.*/\1/p' before.log)"
after_id="$(sed -n 's/^run \([^:]*\):.*/\1/p' after.log)"
"${mzeval[@]}" compare "$after_id" "$before_id"
