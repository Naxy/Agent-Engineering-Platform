"""Inspect the operational status of a Coding Agent run without opening a worker."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path

from agent_engineering import inspect_coding_run


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="existing Coding Agent SQLite database")
    parser.add_argument("run_id")
    args = parser.parse_args()
    try:
        status = inspect_coding_run(args.database, args.run_id)
    except (sqlite3.Error, OSError, ValueError):
        print("Unable to read the Coding Agent database or run status.", file=sys.stderr)
        return 2
    if status is None:
        print("Run ID not found.", file=sys.stderr)
        return 1
    print(json.dumps(asdict(status)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
