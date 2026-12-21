"""The line that says where a search is: the core prints "STEP <text>" on stderr and, on the host, links.record draws it
in place. bin/flights turns it on when the command runs in a terminal."""
import itertools
import os
import threading
import time

from letsfly import links
from letsfly.cli import shared

ON = os.environ.get("FLIGHTS_PROGRESS") == "1"
# Seconds to wait for a terminal that is slow to answer
PATIENCE = 1
# Seconds between turns of the spinner
TURN = 0.1
_frames, _ended = itertools.cycle("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"), threading.Event()
_spinner, _text, _start = None, "", 0


def step(text):
    global _spinner, _text, _start
    if not ON:
        return
    _text, _start = text, _start or time.monotonic()
    _draw()
    if not _spinner:
        _spinner = threading.Thread(target=_spin, daemon=True)
        _spinner.start()


def done():
    """Erases the line and waits until it is gone: the result reaches the terminal by another way, which is faster."""
    if not ON:
        return
    _ended.set()
    if _spinner:
        _spinner.join()
    links.say("STEP ")
    shared.answered.wait(PATIENCE)


def _spin():
    while not _ended.wait(TURN):
        _draw()


def _draw():
    links.say(f"STEP {next(_frames)} {_text} · {time.monotonic() - _start:.0f} s")
