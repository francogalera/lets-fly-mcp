"""python -m letsfly: the terminal, in letsfly.cli.run."""
import sys

from letsfly.cli import run

if __name__ == "__main__":
    sys.exit(run.main())
