"""Retired production migration executor.

The previous implementation upgraded directly from 0029 to 0046 in one
Alembic invocation. It is intentionally non-operational until replaced by a
revision-at-a-time executor with independent checkpoints and restore gates.
"""

import sys


def main() -> int:
    print(
        "PRODUCTION_MIGRATION=BLOCKED retired one-shot executor; "
        "no database connection or Alembic command was attempted",
        file=sys.stderr,
        flush=True,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
