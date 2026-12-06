#!/usr/bin/env python3
"""Bundle the dashboard into one self-contained HTML file.

Useful when there is no server at all: the file opens from disk, runs the full
pipeline in the browser, and needs no build step or network. The Pages build
keeps using ES modules; this is a convenience artefact.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "web" / "assets"
OUT = ROOT / "dist" / "ledgermind-swarm.html"

IMPORT_RE = re.compile(r'^import\s+[\s\S]*?from\s+"[^"]+";[ \t]*$', re.M)


def strip_module(source: str) -> str:
    source = IMPORT_RE.sub("", source)
    return re.sub(r"^export ", "", source, flags=re.M)


def main() -> None:
    css = (ASSETS / "styles.css").read_text(encoding="utf-8")
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")

    parts = []
    for name in ("data.js", "parse.js", "engine.js"):
        parts.append(strip_module((ASSETS / name).read_text(encoding="utf-8")))
    app = strip_module((ASSETS / "app.js").read_text(encoding="utf-8"))
    # engine.js and app.js both declare a local `sleep`; rename in the app copy.
    app = re.sub(r"\bsleep\b", "appSleep", app)
    parts.append(app)

    html = html.replace(
        '<link rel="stylesheet" href="./assets/styles.css" />',
        f"<style>\n{css}\n</style>",
    )
    html = re.sub(
        r'<link rel="icon"[^>]*/>',
        '<link rel="icon" href="data:image/svg+xml,'
        "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E"
        "%3Crect width='32' height='32' fill='%230a0b0d'/%3E"
        "%3Cpath d='M6 7h8v18H6z' fill='%23e3a44c'/%3E"
        "%3Cpath d='M18 7h8v10h-8z' fill='%238b94a3'/%3E"
        "%3Cpath d='M18 20h8v5h-8z' fill='%233fbf9a'/%3E%3C/svg%3E\" />",
        html,
        flags=re.S,
    )
    html = html.replace(
        '<script type="module" src="./assets/app.js"></script>',
        "<script>\n" + "\n\n".join(parts) + "\n</script>",
    )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
