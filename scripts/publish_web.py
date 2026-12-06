#!/usr/bin/env python3
"""Publish web/ to docs/ for GitHub Pages (static, no build step)."""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
DOCS = ROOT / "docs"


def main() -> None:
    if DOCS.exists():
        shutil.rmtree(DOCS)
    shutil.copytree(WEB, DOCS)
    (DOCS / ".nojekyll").write_text("", encoding="utf-8")
    files = sorted(p.relative_to(DOCS) for p in DOCS.rglob("*") if p.is_file())
    print(f"published {len(files)} files to docs/")
    for f in files:
        print(f"  {f}")


if __name__ == "__main__":
    main()
