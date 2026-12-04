"""Allow running bik2mp4 via `python -m bik2mp4`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
