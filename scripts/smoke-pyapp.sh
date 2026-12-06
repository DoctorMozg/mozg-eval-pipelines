#!/usr/bin/env bash
set -euo pipefail

binary=$(cd "$(dirname "${1:?usage: smoke-pyapp.sh BINARY VERSION}")" && pwd)/$(basename "$1")
version=${2:?expected package version}
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

unset MZEVAL_RESULTS MZEVAL_EVENTS MZEVAL_ARTIFACTS MZEVAL_SERVER MZEVAL_TOKEN
export NO_COLOR=1
cd "$work"
cp -R "$root/tests/action-smoke" passing
cp -R passing failing
case_file=memory-note-fire/case.mzeval.yaml
sed 's/skill: memory-note/skill: other-skill/' "passing/$case_file" > "failing/$case_file"
cp "$root/tests/drivers/fixtures/claude_skill_fire.jsonl" stream.jsonl

# Play the real stream fixture without requiring a system Python or agent login.
case "$binary" in
  *.exe)
    agent="$work/claude.cmd"
    printf '%s\r\n' '@echo off' 'if "%~1"=="--version" (' \
      '  echo 2.1.325 ^(Claude Code^)' ') else (' \
      '  more >nul' '  type "%~dp0stream.jsonl"' ')' > "$agent"
    ;;
  *)
    agent="$work/claude"
    cat > "$agent" <<'EOF'
#!/bin/sh
if [ "${1:-}" = "--version" ]; then
  printf '%s\n' '2.1.325 (Claude Code)'
else
  cat >/dev/null
  cat "$(dirname "$0")/stream.jsonl"
fi
EOF
    chmod +x "$agent"
    ;;
esac

test "$("$binary" --version | tr -d '\r')" = "mzeval $version"
"$binary" lint passing
"$binary" schema > case-schema.json
"$binary" schema --harness > harness-schema.json
grep -q 'mzeval/2' case-schema.json
grep -q 'mzeval-harness/1' harness-schema.json
"$binary" plan passing

status=0
"$binary" run failing --executable "$agent" --junit failing.xml > failing.log || status=$?
cat failing.log
test "$status" = 1
grep -q 'failures="1"' failing.xml
"$binary" run passing --executable "$agent" --junit passing.xml | tee passing.log
grep -q 'failures="0"' passing.xml

baseline=$(sed -n 's/^run \([^:]*\):.*/\1/p' failing.log)
run=$(sed -n 's/^run \([^:]*\):.*/\1/p' passing.log)
test -n "$baseline"
test -n "$run"
"$binary" compare "$run" "$baseline" > comparison.log
grep -Fq 'delta +1.00' comparison.log
"$binary" rejudge "$run" passing > rejudge.log
grep -q 'rejudged 0 trials' rejudge.log
"$binary" report --run "$run" --out report.html
test -s report.html
test -f .mzeval/mzeval.db

mkdir legacy claude-config
cat > legacy/case.yaml <<'EOF'
schema_version: "1.1"
name: legacy-case
execution:
  prompt: Say hello.
graders:
  - {name: greeting, type: regex, pattern: hello}
EOF
printf '# Demo instructions\n' > claude-config/CLAUDE.md
"$binary" import claude-plugin-eval legacy --out migrated
"$binary" harness import claude imported --source claude-config
"$binary" lint migrated imported

# The source tests cover the push protocol against an HTTP fixture.
status=0
"$binary" push "$run" > push.log 2>&1 || status=$?
test "$status" = 2
grep -q 'set MZEVAL_SERVER and MZEVAL_TOKEN' push.log
printf 'PyApp %s passed the CLI smoke test\n' "$version"
