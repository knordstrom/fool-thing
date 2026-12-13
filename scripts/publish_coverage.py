#!/usr/bin/env python3
"""Turn a coverage.xml into a shields.io endpoint badge for one git branch.

Writes `coverage-<branch>.json` for the branch being built, and
`coverage-main.json` for `main`, under `docs/badges/` in the repository. CI
commits those files to a `bot/coverage-main` branch and proposes them as a pull
request, because `main` is protected.

Usage:
    python scripts/publish_coverage.py coverage.xml <branch> [output-dir]
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def rates(xml_path: Path) -> tuple[float, float]:
    root = ET.parse(xml_path).getroot()
    line = float(root.get("line-rate") or 0.0)
    branch = float(root.get("branch-rate") or 0.0)
    return line, branch


def colour(percent: float) -> str:
    if percent >= 90:
        return "brightgreen"
    if percent >= 80:
        return "green"
    if percent >= 70:
        return "yellowgreen"
    if percent >= 60:
        return "yellow"
    if percent >= 50:
        return "orange"
    return "red"


def slug(branch: str) -> str:
    cleaned = "".join(char if char.isalnum() or char in "-._" else "-" for char in branch)
    return cleaned.strip("-") or "branch"


def badge(branch: str, line: float, branch_rate: float) -> dict:
    return {
        "schemaVersion": 1,
        "label": f"coverage ({branch})",
        "message": f"{line * 100:.1f}% line · {branch_rate * 100:.1f}% branch",
        "color": colour(line * 100),
    }


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    xml_path = Path(sys.argv[1])
    branch = sys.argv[2]
    out_dir = Path(sys.argv[3]) if len(sys.argv) > 3 else Path(".")
    line, branch_rate = rates(xml_path)
    payload = badge(branch, line, branch_rate)

    out_dir.mkdir(parents=True, exist_ok=True)
    targets = [out_dir / f"coverage-{slug(branch)}.json"]
    if branch == "main":
        targets.append(out_dir / "coverage-main.json")
    for target in dict.fromkeys(targets):
        target.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {target}: {payload['message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
