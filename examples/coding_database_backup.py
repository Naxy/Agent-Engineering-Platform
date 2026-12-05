"""Copy a Coding Agent database to a new path and verify the copy."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from agent_engineering import backup_coding_database


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--timeout", type=float, default=30)
    args = parser.parse_args()
    try:
        snapshot = backup_coding_database(
            args.source, args.destination, timeout_seconds=args.timeout,
        )
    except FileExistsError:
        print("Destination already exists.", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, ValueError):
        print("Unable to create a verified Coding Agent database copy.", file=sys.stderr)
        return 1
    print(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
