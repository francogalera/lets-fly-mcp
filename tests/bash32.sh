#!/usr/bin/env bash
# Runs bin/flights under bash 3.2, as macOS ships it, with no sha256sum, a readlink without -f and docker stubbed:
# the image tag must match the host's, and a search with no terminal must reach docker run.
#   tests/bash32.sh IMAGE BASH32_IMAGE
set -euo pipefail
if [ "${1:-}" != --inside ]; then
  HERE=$(cd "$(dirname "$0")/.." && pwd)
  tar -c -C "$HERE" --exclude=__pycache__ bin src/letsfly docker tests/bash32.sh |
    docker run --rm -i --pull never --network none --read-only --tmpfs /tmp:size=64m,exec --cap-drop=ALL \
      --security-opt=no-new-privileges --memory=256m --pids-limit=128 --entrypoint sh "$2" \
      -c 'mkdir /tmp/r && tar -x -C /tmp/r && exec bash /tmp/r/tests/bash32.sh --inside "$0"' "$1"
  exit
fi

IMAGE=$2
export BB=$(command -v busybox)
mkdir /tmp/bin
for applet in $("$BB" --list); do
  case "$applet" in sha256sum | readlink) ;; *) ln -s "$BB" "/tmp/bin/$applet" ;; esac
done
stub() { printf '#!/bin/sh\n%s\n' "$2" > "/tmp/bin/$1" && chmod +x "/tmp/bin/$1"; }
stub readlink 'case "$1" in -f) echo "readlink: illegal option -- f" >&2; exit 1 ;; esac; exec "$BB" readlink "$@"'
stub shasum '[ "$1" = -a ] && shift 2; exec "$BB" sha256sum "$@"'
# The budget file's mode when the proxy starts; logs of a dead proxy hold a BUDGET line, which save_log must drop
stub docker 'echo "$*" >> /tmp/docker.log
case "$*" in
  "run -d "*) stat -c %a /tmp/.local/state/flights/metasearch-budget.log >> /tmp/budget-mode ;;
  "ps -a "*) echo "dead 99999999 proxy" ;;
  "run --rm "*) exit "$(cat /tmp/core-exits 2>/dev/null || echo 0)" ;;
  "logs dead") printf "%s\\n" "2026-11-10T12:00:00Z ALLOW www.google.com:443 s" "LISTEN 3128" "BUDGET spend 1.2.3.4" ;;
esac'
# cli.py answers 10, which lets the command run, unless /tmp/cli-exits says otherwise
stub python3 'echo "$*" >> /tmp/python3.log
case "$*" in *letsfly/cli.py*) exit "$(cat /tmp/cli-exits 2>/dev/null || echo 10)" ;; esac
cat > /dev/null'
export PATH=/tmp/bin:/usr/local/bin HOME=/tmp
ln -s /tmp/r/bin/flights /tmp/bin/flights

fail() { echo "FAIL bash 3.2: $1" >&2; exit 1; }
[ "$BASH_VERSION" != "${BASH_VERSION#3.2}" ] || fail "runs on bash $BASH_VERSION"
tag=$(flights image) && [ "$tag" = "$IMAGE" ] || fail "image tag $tag, the host has $IMAGE"
# What cli.py does not let run ends with its code: no command, the MCP server included, starts on --help
asked() {
  local want="$1" rc=0
  echo "$want" > /tmp/cli-exits
  shift
  flights "$@" > /tmp/out 2>&1 || rc=$?
  rm /tmp/cli-exits
  [ "$rc" = "$want" ] && [ ! -s /tmp/out ] && [ ! -e /tmp/docker.log ] || fail "flights $*: $rc $(cat /tmp/out /tmp/docker.log)"
  grep -q "^-I /tmp/r/src/letsfly/cli.py $*\$" /tmp/python3.log || fail "cli.py not asked: $(cat /tmp/python3.log)"
}
for command in mcp build links image images test selftest; do asked 0 "$command" --help; done
asked 2 serch
asked 1 search EZE GRU 2026-12-10
rm /tmp/python3.log
flights help update || fail "flights help update"
[ "$(cat /tmp/python3.log)" = "-I /tmp/r/bin/release.py update --help" ] || fail "help update: $(cat /tmp/python3.log)"
# Some callers carry XDG_STATE_HOME and the service does not: the links must land in one folder anyway
XDG_STATE_HOME=/tmp/state flights search EZE GRU 2026-12-10 2> /tmp/err | cat ||
  fail "search exited $?: $(cat /tmp/err)"
! grep -q 'unbound variable' /tmp/err || fail "$(cat /tmp/err)"
grep -q "^run --rm --init --pull never --name flights-.* $IMAGE python -I -m letsfly search EZE GRU 2026-12-10\$" \
  /tmp/docker.log || fail "no docker run for the search: $(cat /tmp/docker.log)"
# The recorder reads the core's stderr from a process substitution, which can trail the search by a moment
logged() {
  for _ in 1 2 3 4 5 6 7 8 9 10; do grep -q "$1" /tmp/python3.log 2>/dev/null && return; sleep 0.1; done
  false
}
logged "^-I /tmp/r/src/letsfly/links.py ensure\$" || fail "no ensure: $(cat /tmp/python3.log)"
# Created readable by the proxy's user before it starts, mounted read-only, trimmed, and fed by the splitter
[ "$(cat /tmp/budget-mode)" = 644 ] || fail "budget file mode when the proxy started: $(cat /tmp/budget-mode)"
mount=type=bind,src=/tmp/.local/state/flights/metasearch-budget.log,dst=/budget.log,readonly
grep -q "^run -d .* --mount $mount lets-fly-proxy:[0-9a-f]* 3128 [^ ]* flights-[0-9-]* api.turismocity.com\$" /tmp/docker.log ||
  fail "no read-only budget mount on the proxy: $(cat /tmp/docker.log)"
logged "^-I /tmp/r/bin/budget.py trim /tmp/.local/state/flights/metasearch-budget.log\$" ||
  fail "no trim: $(cat /tmp/python3.log)"
logged "^-I /tmp/r/bin/budget.py split flights-[0-9-]* /tmp/.local/state/flights/metasearch-budget.log\$" ||
  fail "no split: $(cat /tmp/python3.log)"
[ "$(cat /tmp/state/flights/egress.log)" = "2026-11-10T12:00:00Z ALLOW www.google.com:443 s" ] ||
  fail "sweep kept in the egress log: $(cat /tmp/state/flights/egress.log)"
# A script learns from the launcher what the core exited with
rc=0
echo 2 > /tmp/core-exits
flights search EZE GRU 2026-12-10 > /dev/null 2>&1 < /dev/null || rc=$?
rm /tmp/core-exits
[ "$rc" = 2 ] || fail "a search whose core exited 2 exited $rc"
# One folder for every checkout, which the one link server reads
logged "^-I /tmp/r/src/letsfly/links.py record /tmp/.local/state/flights/links search-[0-9]* /tmp/state/flights/errors.log\$" ||
  fail "links recorded elsewhere: $(cat /tmp/python3.log)"
# The release number comes from the tar GitHub makes; without it, the folder alone names the version
mkdir -p /tmp/flights/releases/abc123/bin
cp /tmp/r/bin/flights /tmp/flights/releases/abc123/bin/
ln -s releases/abc123 /tmp/flights/current
version=$(/tmp/flights/current/bin/flights --version) && [ "$version" = "flights abc123" ] || fail "version $version"
sed -i 's/\$Format:[^$]*\$/v9.9.9/' /tmp/flights/releases/abc123/bin/flights
version=$(/tmp/flights/current/bin/flights --version) && [ "$version" = "flights v9.9.9 (abc123)" ] || fail "version $version"
# Installed, the launcher runs through current, and its own files must keep that path: an update moves it
ln -s /tmp/r /tmp/current
images=$(/tmp/current/bin/flights images) || fail "flights images"
[ "$(echo "$images" | head -n 1)" = "$IMAGE" ] && echo "$images" | grep -q '^lets-fly-proxy:' ||
  fail "images printed: $images"
/tmp/current/bin/flights update --from . || fail "flights update"
/tmp/current/bin/flights rollback || fail "flights rollback"
logged "^-I /tmp/current/bin/release.py update --from \.\$" || fail "no update: $(cat /tmp/python3.log)"
logged "^-I /tmp/current/bin/release.py rollback\$" || fail "no rollback: $(cat /tmp/python3.log)"
# A version too damaged to hash can still be replaced or left
mkdir -p /tmp/damaged/bin
cp /tmp/r/bin/flights /tmp/damaged/bin/
/tmp/damaged/bin/flights rollback || fail "flights rollback on a damaged version"
logged "^-I /tmp/damaged/bin/release.py rollback\$" || fail "no rollback when damaged: $(cat /tmp/python3.log)"
echo "bash 3.2: ok"
