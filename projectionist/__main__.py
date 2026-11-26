"""CLI entrypoint (`python -m projectionist`)."""

from __future__ import annotations

import sys

from projectionist.app import main

if __name__ == "__main__":
    sys.exit(main())
