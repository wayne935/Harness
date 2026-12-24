import argparse
import json
import sys

from . import orders, products, reports, stock  # noqa: F401  (importing them registers their commands)
from .db import connect
from .engine import execute


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="depot")
    p.add_argument("--db", required=True)
    p.add_argument("action", choices=["run"])
    p.add_argument("file", help="commands, one JSON object per line")
    a = p.parse_args()
    db = connect(a.db)
    with open(a.file, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                request = json.loads(line)
            except ValueError:
                request = None  # execute() answers "invalid"
            print(json.dumps(execute(db, request), ensure_ascii=False))
    db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
