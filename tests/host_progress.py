#!/usr/bin/env python3
"""What a search says while it runs, with real Docker and a pseudo-terminal, on the host. It runs a copy of the repo with
every site blocked, so no request leaves, the user's own container is left alone and the search ends in an error.
Usage: host_progress.py REPO"""
import fcntl
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import termios
from datetime import date, timedelta

ERASE = b"\r\x1b[K"
# Seconds a search may take, the images already built
TIMEOUT = 90


def main():
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(os.path.realpath(tmp), "flights")
        for part in ("bin", "docker", "src"):
            shutil.copytree(os.path.join(sys.argv[1], part), os.path.join(copy, part),
                            ignore=shutil.ignore_patterns("__pycache__"))
        launcher = os.path.join(copy, "bin", "flights")
        with open(launcher, encoding="utf-8") as f:
            text = f.read()
        allowed = next(line for line in text.splitlines() if line.startswith("ALLOW="))
        with open(launcher, "w", encoding="utf-8") as f:
            f.write(text.replace(allowed, "ALLOW=example.invalid"))
        # The egress and error logs go with the copy
        env = dict(os.environ, XDG_STATE_HOME=os.path.join(tmp, "state"), TERM="xterm")
        # A recorder a tenth of a second behind, so a result that does not wait for it gets ahead every time
        # And no link server to start: without one, as in CI, every command says so on stderr
        slow = os.path.join(tmp, "python3")
        with open(slow, "w", encoding="utf-8") as f:
            f.write(f"""#!/bin/sh
case "$*" in
  *"links.py ensure"*) ;;
  *"links.py record"*) while IFS= read -r line; do sleep 0.1; printf '%s\\n' "$line"; done | {sys.executable} "$@" ;;
  *) exec {sys.executable} "$@" ;;
esac
""")
        os.chmod(slow, 0o755)
        env["PATH"] = f"{tmp}:{env['PATH']}"
        try:
            check(launcher, env)
        finally:
            subprocess.run([launcher, "stop"], capture_output=True, env=env)
    print("progress: ok")


def check(launcher, env):
    start = date.today() + timedelta(days=60)

    def dates(days):
        return [launcher, "dates", "LHR", "JFK", str(start), str(start + timedelta(days=days - 1)), "--json"]

    code, seen = in_terminal(dates(2), env)
    line = seen[:seen.find(b"\n") + 1]
    assert code == 1 and line.startswith(b"Checking every day from "), f"exit {code}, first line: {seen!r}"
    steps, erased, reply = seen[len(line):].partition(ERASE + b"{")
    assert ERASE + b"Google Flights: 2 of 2 dates" in steps, f"no step: {seen!r}"
    assert erased and ERASE not in reply and b"Google Flights: " not in reply, f"the step is not erased first: {seen!r}"

    code, seen = in_terminal(dates(40), env, until=b"Google Flights: ")
    assert code == 130 and seen.endswith(ERASE), f"Ctrl-C: exit {code}, left {seen!r}"

    piped = subprocess.run(dates(2), stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=TIMEOUT)
    assert piped.returncode == 1 and piped.stdout.startswith(b"{") and not piped.stderr, \
        f"without a terminal: exit {piped.returncode}, {piped.stderr!r}"


def in_terminal(command, env, until=None):
    """(exit code, what its terminal got); with until, Ctrl-C once the terminal got that."""
    ours, its = pty.openpty()
    process = subprocess.Popen(command, stdin=its, stdout=its, stderr=its, env=env, start_new_session=True,
                               preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
    os.close(its)
    seen = b""
    try:
        while True:
            try:
                got = os.read(ours, 65536)
            except OSError:  # how Linux says the other end closed
                break
            if not got:
                break
            seen += got
            if until and until in seen:
                os.write(ours, b"\x03")
                until = None
        return process.wait(TIMEOUT), seen
    finally:
        process.kill()
        os.close(ours)


if __name__ == "__main__":
    main()
