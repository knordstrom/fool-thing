#!/usr/bin/env python3
"""Fail when branch coverage is not strictly above the required floor.

Coverage.py's own `fail_under` measures combined line+branch coverage, so the
branch rule from the loop presets needs its own gate. Read the JSON report:

    coverage json
    python scripts/check_branch_coverage.py coverage.json [floor]

The floor defaults to 85.0 and the comparison is strict: 85.0% fails.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

DEFAULT_FLOOR = 85.0


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    floor = float(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_FLOOR
    totals = report.get("totals") or {}
    covered = int(totals.get("covered_branches") or 0)
    total = int(totals.get("num_branches") or 0)
    percent = (covered / total * 100) if total else 0.0
    verdict = "PASS" if percent > floor else "FAIL"
    print(f"branch coverage {percent:.2f}% ({covered}/{total}); required > {floor:.1f}% -> {verdict}")
    return 0 if percent > floor else 1


if __name__ == "__main__":
    raise SystemExit(main())
