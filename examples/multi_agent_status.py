"""Inspect one multi-agent execution using a read-only SQLite connection."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path

import agent_engineering as ae


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="existing SQLite database")
    parser.add_argument("execution_id", help="execution ID returned by submit")
    args = parser.parse_args()
    coordinator = ae.MultiAgentCoordinator(
        ae.SQLiteTaskExecutionStore(args.database, read_only=True), {}, owner_id="status-reader",
    )
    try:
        status = coordinator.load_status(args.execution_id)
    except (sqlite3.Error, ae.TaskPlanConflict, KeyError, TypeError, ValueError):
        print("Unable to read the registered execution from this database.", file=sys.stderr)
        return 2
    if status is None:
        print("Execution ID not found.", file=sys.stderr)
        return 1
    print(json.dumps(asdict(status)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
