#!/usr/bin/env bash
# Runs bin/flights under bash 3.2, as macOS ships it, with no sha256sum, a readlink without -f and docker stubbed:
# the image tag must match the host's, and a search with no terminal must reach docker exec.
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
  "exec flights-"*" sh -c "*) [ ! -e /tmp/ending ] ;;
  "exec -i "*)
    [ ! -e /tmp/slow ] || exec sleep 60
    exit "$(cat /tmp/core-exits 2>/dev/null || echo 0)" ;;
  "ps -q --filter name="*) [ -e /tmp/core-gone ] || echo core ;;
  "ps --filter label=flights.home="*) cat /tmp/shared 2>/dev/null || true ;;
  "logs dead") printf "%s\\n" "2026-11-10T12:00:00Z ALLOW www.google.com:443 s" "LISTEN 3128" "BUDGET spend 1.2.3.4" ;;
  "network create "*gateway_mode*) [ "$(cat /tmp/old-engine 2>/dev/null)" != rejects ] || exit 1 ;;
  "network inspect -f "*IPAM*)
    if [ -e /tmp/old-engine ]; then echo "[{\"Subnet\":\"172.20.0.0/16\",\"Gateway\":\"172.20.0.1\"}]"
    else echo "[{\"Subnet\":\"172.20.0.0/16\"}]"; fi ;;
esac'
# args.py answers 10, which lets the command run, unless /tmp/cli-exits says otherwise
stub python3 'echo "$*" >> /tmp/python3.log
case "$*" in *letsfly/cli/args.py*) exit "$(cat /tmp/cli-exits 2>/dev/null || echo 10)" ;; esac
cat > /dev/null'
export PATH=/tmp/bin:/usr/local/bin HOME=/tmp
ln -s /tmp/r/bin/flights /tmp/bin/flights

fail() { echo "FAIL bash 3.2: $1" >&2; exit 1; }
[ "$BASH_VERSION" != "${BASH_VERSION#3.2}" ] || fail "runs on bash $BASH_VERSION"
tag=$(flights image) && [ "$tag" = "$IMAGE" ] || fail "image tag $tag, the host has $IMAGE"
# What args.py does not let run ends with its code: no command, the MCP server included, starts on --help
asked() {
  local want="$1" rc=0
  echo "$want" > /tmp/cli-exits
  shift
  flights "$@" > /tmp/out 2>&1 || rc=$?
  rm /tmp/cli-exits
  [ "$rc" = "$want" ] && [ ! -s /tmp/out ] && [ ! -e /tmp/docker.log ] || fail "flights $*: $rc $(cat /tmp/out /tmp/docker.log)"
  grep -q "^-I /tmp/r/src/letsfly/cli/args.py $*\$" /tmp/python3.log || fail "args.py not asked: $(cat /tmp/python3.log)"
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
grep -q "^run --rm --init --pull never -d .* --name flights-.* $IMAGE python -I -m letsfly.cli.shared 900\$" \
  /tmp/docker.log || fail "no shared core: $(cat /tmp/docker.log)"
grep -q "^exec -i flights-[0-9]*-[0-9]*-core python -I -m letsfly search EZE GRU 2026-12-10\$" \
  /tmp/docker.log || fail "the search did not run in it: $(cat /tmp/docker.log)"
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
# Its network has no address on the host. An Engine before 28 rejects that or ignores it: the session opens, and says so
isolated=" -o com.docker.network.bridge.gateway_mode_ipv4=isolated -o com.docker.network.bridge.gateway_mode_ipv6=isolated"
grep -q "^network create --internal --label flights.pid=[0-9]* --label flights.home=/tmp/r$isolated flights-[0-9-]*\$" \
  /tmp/docker.log && ! grep -q 'Docker Engine 28' /tmp/err || fail "network: $(cat /tmp/docker.log /tmp/err)"
for engine in rejects ignores; do
  echo "$engine" > /tmp/old-engine
  : > /tmp/docker.log
  flights airports london > /dev/null 2> /tmp/err && grep -q 'Docker Engine 28' /tmp/err &&
    grep -q "^run .* letsfly.cli.shared 900\$" /tmp/docker.log || fail "an Engine that $engine the mode: $(cat /tmp/err)"
  [ "$engine" = ignores ] ||
    grep -q "^network create --internal --label flights.pid=[0-9]* --label flights.home=/tmp/r flights-[0-9-]*\$" \
      /tmp/docker.log || fail "no network without the mode: $(cat /tmp/docker.log)"
done
# At install, the same check on a network of its own, removed after: quiet here, the warning on an old Engine
for engine in ignores ""; do
  [ -n "$engine" ] || rm /tmp/old-engine
  : > /tmp/docker.log
  flights _isolation > /dev/null 2> /tmp/err || fail "flights _isolation exited $?: $(cat /tmp/err)"
  grep -q "^network create --internal --label flights.pid=[0-9]*$isolated flights-[0-9-]*\$" /tmp/docker.log &&
    grep -q "^network rm flights-[0-9]*-[0-9]*\$" /tmp/docker.log && ! grep -q "^run " /tmp/docker.log ||
    fail "flights _isolation ran: $(cat /tmp/docker.log)"
  if [ -n "$engine" ]; then grep -q 'Docker Engine 28' /tmp/err; else [ ! -s /tmp/err ]; fi ||
    fail "flights _isolation on an Engine that ${engine:-keeps} the mode said: $(cat /tmp/err)"
done
! grep -q "args.py _isolation" /tmp/python3.log || fail "args.py asked about _isolation"
# A script learns from the launcher what the core exited with
rc=0
echo 2 > /tmp/core-exits
flights search EZE GRU 2026-12-10 > /dev/null 2>&1 < /dev/null || rc=$?
rm /tmp/core-exits
[ "$rc" = 2 ] || fail "a search whose core exited 2 exited $rc"
# A session that runs whole is used as it is, and one that runs other code is retired by a build
key=$(sed -n 's/.* --label flights.key=\([0-9a-f]*\) .*/\1/p' /tmp/docker.log | tail -n 1)
printf '%s\n' "flights-1-1-core $key" "flights-1-1-proxy " "flights-2-2-core 0ld" "flights-2-2-proxy " > /tmp/shared
: > /tmp/docker.log
flights airports london > /dev/null 2>&1 || fail "a command in a running session: $?"
grep -q "^exec -i flights-1-1-core " /tmp/docker.log || fail "another session: $(cat /tmp/docker.log)"
! grep -q "^run " /tmp/docker.log || fail "a session too many: $(cat /tmp/docker.log)"
# One that is ending is replaced, with nothing said
touch /tmp/ending
: > /tmp/docker.log
flights airports london > /dev/null 2> /tmp/err && [ ! -s /tmp/err ] || fail "a command in an ending session: $(cat /tmp/err)"
grep -q "^run .* letsfly.cli.shared 900\$" /tmp/docker.log && ! grep -q "^exec -i flights-1-1-core " /tmp/docker.log ||
  fail "an ending session used: $(cat /tmp/docker.log)"
! grep -q "^rm -f flights-1-1-core" /tmp/docker.log || fail "a session that may be busy removed: $(cat /tmp/docker.log)"
rm /tmp/ending
: > /tmp/docker.log
flights build > /dev/null 2>&1 || fail "flights build"
[ "$(grep '^kill ' /tmp/docker.log)" = "kill -s TERM flights-2-2-core" ] || fail "retired: $(cat /tmp/docker.log)"
# Its core gone, the command says so and fails
for exits in 137 128 1; do
  echo "$exits" > /tmp/core-exits
  [ "$exits" != 1 ] || touch /tmp/core-gone
  rc=0
  flights airports london > /dev/null 2> /tmp/err || rc=$?
  [ "$rc" = 1 ] && grep -q "run it again" /tmp/err || fail "a command whose core went: $rc $(cat /tmp/err)"
done
rm /tmp/core-exits /tmp/core-gone
# Stopped, a command ends its docker exec, whose end ends the search inside
touch /tmp/slow
flights airports london > /dev/null 2>&1 &
search=$!
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do pidof sleep > /dev/null && break; sleep 0.1; done
pidof sleep > /dev/null || fail "no docker exec to stop"
kill -TERM "$search"
rc=0
wait "$search" || rc=$?
sleep 0.2
[ "$rc" = 130 ] && ! pidof sleep > /dev/null || fail "a command stopped: $rc, docker exec $(pidof sleep)"
rm /tmp/slow /tmp/shared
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
# As release.py names it, to find the shared session of the version it leaves behind
ln -s /tmp/current/bin/flights /tmp/installed
/tmp/installed airports london > /dev/null 2>&1 || fail "installed, a command: $?"
grep -q "^run .* --label flights.home=/tmp/current " /tmp/docker.log || fail "its home: $(grep '^run ' /tmp/docker.log)"
/tmp/current/bin/flights update --from . || fail "flights update"
/tmp/current/bin/flights rollback || fail "flights rollback"
logged "^-I /tmp/current/bin/release.py update --from \.\$" || fail "no update: $(cat /tmp/python3.log)"
logged "^-I /tmp/current/bin/release.py rollback\$" || fail "no rollback: $(cat /tmp/python3.log)"
# A version too damaged to hash can still be replaced, left or taken out
mkdir -p /tmp/damaged/bin
cp /tmp/r/bin/flights /tmp/damaged/bin/
/tmp/damaged/bin/flights rollback || fail "flights rollback on a damaged version"
/tmp/damaged/bin/flights uninstall || fail "flights uninstall on a damaged version"
logged "^-I /tmp/damaged/bin/release.py uninstall\$" || fail "no uninstall when damaged: $(cat /tmp/python3.log)"
logged "^-I /tmp/damaged/bin/release.py rollback\$" || fail "no rollback when damaged: $(cat /tmp/python3.log)"
echo "bash 3.2: ok"
