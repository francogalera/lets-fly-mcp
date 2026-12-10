"""The line that says where a search is: the core prints "STEP <text>" on stderr and, on the host, links.record draws it
in place. bin/flights turns it on when the command runs in a terminal."""
import os

from letsfly import links, shared

ON = os.environ.get("FLIGHTS_PROGRESS") == "1"
# Seconds to wait for a terminal that is slow to answer
PATIENCE = 1


def step(text):
    if ON:
        links.say(f"STEP {text}")


def done():
    """Erases the line and waits until it is gone: the result reaches the terminal by another way, which is faster."""
    if ON:
        links.say("STEP ")
        shared.answered.wait(PATIENCE)
