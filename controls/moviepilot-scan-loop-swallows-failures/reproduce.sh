#!/usr/bin/env bash
# Rebuilds the appmap-base and appmap-head branches for this case in ./repo and runs
# the gold trace comparison. With RECORD=1 it also installs, re-records and blesses.
set -euo pipefail
cd "$(dirname "$0")"

UPSTREAM="https://github.com/jxxghp/MoviePilot"
BASE="0e3e42b398d1ed3f9fd50b543926a9a204ff4956"   # first parent of the merge
HEAD="25a481df1247cc36ed1adc08063163aad975980d"   # merge of pull request 4534
GOLD_DIR="gold_traces"          # relative to the repository root
PYTHON="${PYTHON:-python3.12}"  # 3.12 is what the recordings were made with

SKILLS="${SKILLS:-$PWD/../../skills}"
if [ ! -d "$SKILLS/appmap-review" ]; then
  git clone --depth 1 https://github.com/getappmap/skills "$SKILLS"
fi
APPMAP="${APPMAP:-$HOME/.appmap/bin/appmap}"
if ! command -v "$APPMAP" >/dev/null 2>&1 && ! command -v appmap >/dev/null 2>&1; then
  echo "AppMap CLI not found. Install the AppMap IDE extension (it installs ~/.appmap/bin/appmap)" >&2
  echo "or put 'appmap' on PATH, then run again." >&2
  exit 1
fi

if [ ! -d repo/.git ]; then
  git clone --filter=blob:none "$UPSTREAM" repo
fi
cd repo

apply() {  # branch  upstream-sha  files-subdir
  git checkout -q -B "$1" "$2"
  cp -R "../files/$3/." .
  git add -A
  git -c user.name=goldtrace -c user.email=goldtrace@example.invalid commit -q -m "appmap: recording config and gold traces on $3"
}
apply appmap-base "$BASE" base
apply appmap-head "$HEAD" head

if [ "${RECORD:-0}" = "1" ]; then
  # One virtualenv serves both branches: the pinned requirements are identical at
  # BASE and HEAD. The appmap agent and pytest are added on top; the project does
  # not list them. Playwright is installed as a package only, no browsers.
  if [ ! -x .venv/bin/python ]; then
    "$PYTHON" -m venv .venv
    .venv/bin/pip install -q --upgrade pip
    .venv/bin/pip install -q -r requirements.txt
    .venv/bin/pip install -q appmap pytest
  fi
  for b in appmap-base appmap-head; do
    git checkout -q "$b"
    rm -rf tmp/appmap /tmp/moviepilot-pytest
    node "$SKILLS/appmap-gold-traces/assets/manage.mjs" check  --dir "$GOLD_DIR" --record
    node "$SKILLS/appmap-gold-traces/assets/manage.mjs" update --dir "$GOLD_DIR"
    git add -A
    git -c user.name=goldtrace -c user.email=goldtrace@example.invalid commit -q -m "appmap: re-recorded gold traces on $b" || true
  done
fi

git checkout -q appmap-head
node "$SKILLS/appmap-review/assets/review.mjs" compare --base appmap-base --head appmap-head --dir "$GOLD_DIR"
echo
echo "Interpret the compare output with skills/appmap-review/SKILL.md. The review that was written from it is ../REVIEW.md."
