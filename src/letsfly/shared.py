"""The container the terminal's commands share: bin/flights starts it with this module and runs each command in it with
docker exec. It ends after SECONDS with no command, or on SIGTERM once none is left. Usage: python -m letsfly.shared SECONDS"""
import atexit
import contextlib
import fcntl
import os
import signal
import sys
import threading
import time

# bin/flights sets it for the whole container; without it a process keeps to itself (the MCP, the tests)
ON = os.environ.get("FLIGHTS_SHARED") == "1"
# Every command holds a shared lock on it while it runs, and bin/flights touches it just before, which puts the end off;
# once the container is ending it is no longer empty
COMMANDS = "/tmp/flights-commands"
SEARCH = "/tmp/flights-search"
# Tells bin/flights that the container was ending, so nothing ran
ENDING = 75
# Seconds a retired container waits for a command that touched the file and is still starting
LEASE = 3
# Set once something arrives on stdin: bin/flights has links.record write there when the progress line is gone
answered = threading.Event()


def keep(idle, path=COMMANDS, poll=0.2, lease=LEASE):
    fd, retired = _open(path), threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: retired.set())
    while True:
        time.sleep(poll)
        if time.time() - os.fstat(fd).st_mtime < (min(lease, idle) if retired.is_set() else idle):
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            continue
        os.write(fd, b"ending")
        return


def enter(path=COMMANDS):
    """Counts this process as a command until it ends, or exits with ENDING. It also ends when its stdin does, since
    a docker exec that is killed stops nothing inside the container."""
    fd = _open(path)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(ENDING)
    if os.fstat(fd).st_size:
        sys.exit(ENDING)
    atexit.register(os.utime, fd)
    threading.Thread(target=_until_stdin_ends, daemon=True).start()


@contextlib.contextmanager
def one_at_a_time():
    """Waits for the other commands of the container that are inside; alone in its process, for none."""
    if not ON:
        yield
        return
    with open(SEARCH, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _open(path):
    return os.open(path, os.O_RDWR | os.O_CREAT, 0o600)


def _until_stdin_ends():
    # os.read, as a thread inside sys.stdin.read would break the interpreter's exit
    while os.read(0, 65536):
        answered.set()
    os._exit(130)


if __name__ == "__main__":
    keep(float(sys.argv[1]))
