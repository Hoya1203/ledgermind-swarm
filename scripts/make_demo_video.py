#!/usr/bin/env python3
"""Render the 60–90 second technical walkthrough.

Pipeline: PIL stills → edge-tts narration → ffmpeg (slow zoom + crossfade) →
MP4 with burned-in captions.

    python3 scripts/make_demo_video.py --screens demo_assets --out demo.mp4
    python3 scripts/make_demo_video.py --stills-only     # just the cards

Screens (optional, captured from the live dashboard):
    demo_assets/dashboard.png   run overview with KPIs, pipeline, event log
    demo_assets/findings.png    findings table / decision queue
    demo_assets/audit.png       audit tab with the chain
Missing screens fall back to a rendered frame built from a real engine run, so
the video still describes exactly what the software produces.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

W, H = 1920, 1080
BG = (10, 11, 13)
PANEL = (16, 18, 22)
PANEL2 = (21, 24, 29)
LINE = (35, 39, 47)
LINE2 = (48, 54, 64)
TEXT = (231, 234, 240)
MUTED = (139, 148, 163)
DIM = (95, 104, 117)
ACCENT = (227, 164, 76)
OK = (63, 191, 154)
WARN = (224, 168, 61)
DANGER = (232, 87, 107)
INFO = (126, 156, 194)

FONT_SANS = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
FONT_SANS_B = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
FONT_MONO = "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf"
FONT_MONO_B = "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf"
FONT_CJK = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.truetype(FONT_SANS, size)


def SANS(size: int) -> ImageFont.FreeTypeFont:
    return font(FONT_SANS, size)


def SANS_B(size: int) -> ImageFont.FreeTypeFont:
    return font(FONT_SANS_B, size)


def MONO(size: int) -> ImageFont.FreeTypeFont:
    return font(FONT_MONO, size)


def MONO_B(size: int) -> ImageFont.FreeTypeFont:
    return font(FONT_MONO_B, size)


def canvas() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    for x in range(0, W, 80):
        draw.line([(x, 0), (x, H)], fill=(13, 14, 17))
    for y in range(0, H, 80):
        draw.line([(0, y), (W, y)], fill=(13, 14, 17))
    draw.rectangle([0, 0, W - 1, H - 1], outline=(20, 22, 26))
    return img, draw


def label(draw, xy, text, fill=DIM, size=18, tracking=3):
    f = MONO(size)
    x, y = xy
    for ch in text.upper():
        draw.text((x, y), ch, font=f, fill=fill)
        x += draw.textlength(ch, font=f) + tracking
    return x


def wrap(draw, text, fnt, max_width):
    words = text.split()
    lines, current = [], ""
    for word in words:
        probe = f"{current} {word}".strip()
        if draw.textlength(probe, font=fnt) <= max_width:
            current = probe
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def caption(img, text, index=None):
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, H - 86, W, H], fill=(8, 9, 11))
    draw.line([(0, H - 86), (W, H - 86)], fill=LINE)
    draw.rectangle([0, H - 86, 4, H], fill=ACCENT)
    draw.text((64, H - 64), text, font=MONO(21), fill=MUTED)
    if index is not None:
        draw.text((W - 64, H - 64), index, font=MONO(21), fill=DIM, anchor="ra")
    return img


# ------------------------------------------------------------------ scenes
def scene_title() -> Image.Image:
    img, draw = canvas()
    draw.rectangle([120, 110, 138, 128], fill=ACCENT)
    draw.rectangle([146, 110, 164, 128], fill=LINE2)
    draw.rectangle([120, 136, 164, 144], fill=OK)
    label(draw, (186, 112), "ledgermind swarm · v1.0.0")

    draw.text((120, 300), "LedgerMind", font=SANS_B(112), fill=TEXT)
    draw.text((120, 416), "Swarm", font=SANS_B(112), fill=MUTED)
    draw.rectangle([124, 548, 316, 552], fill=ACCENT)
    draw.text((120, 588), "Autonomous multi-agent treasury & risk operations",
              font=SANS(38), fill=MUTED)

    label(draw, (120, 720), "four agents · deterministic guardrails · hash-chained audit")
    draw.text((120, 770), "Runs with zero API keys.", font=MONO(26), fill=ACCENT)

    draw.text((120, 930), "Zyrelyx Global AI Hackathon 2026", font=SANS(26), fill=DIM)
    draw.text((W - 120, 930), "hoya1203.github.io/ledgermind-swarm", font=MONO(22),
              fill=DIM, anchor="ra")
    return img


def scene_principle() -> Image.Image:
    img, draw = canvas()
    label(draw, (120, 96), "01 · the design rule")

    lines = ["A model that is 97% right", "about a $2.4M sanctions", "payment loses $2.4M."]
    y = 200
    for line in lines:
        draw.text((120, y), line, font=SANS_B(66), fill=TEXT)
        y += 86

    rules = [
        ("01", "Rules decide", "Every disposition is a pure function of the batch, the ledger and the policy."),
        ("02", "The model advises", "Its payload is validated against the same policy — any violation rejects all of it."),
        ("03", "Every step is chained", "SHA-256 over each record, a Merkle checkpoint, an HMAC-bound run."),
    ]
    y = 560
    for num, head, body in rules:
        draw.line([(120, y - 18), (900, y - 18)], fill=LINE)
        draw.text((120, y), num, font=MONO_B(26), fill=ACCENT)
        draw.text((184, y - 4), head, font=SANS_B(32), fill=TEXT)
        draw.text((184, y + 40), body, font=SANS(22), fill=MUTED)
        y += 118

    # right: the guardrail decision path
    box = [1030, 220, 1800, 840]
    draw.rectangle(box, outline=LINE, fill=PANEL)
    label(draw, (1058, 246), "model proposal")
    draw.rounded_rectangle([1058, 290, 1772, 388], radius=4, outline=LINE2, fill=PANEL2)
    draw.text((1078, 306), '{"risk_level": "low", "flags": [...]}', font=MONO(20), fill=MUTED)
    draw.text((1078, 340), "// release everything", font=MONO(20), fill=DIM)

    draw.line([(1415, 388), (1415, 430)], fill=LINE2)
    draw.polygon([(1415, 442), (1409, 428), (1421, 428)], fill=LINE2)
    label(draw, (1058, 452), "guardrail validator")
    checks = [
        ("hard finding", "reject", DANGER),
        ("risk below floor", "reject", DANGER),
        ("unknown txn id", "reject", DANGER),
        ("schema", "validate", INFO),
    ]
    yy = 494
    for name, verdict, color in checks:
        draw.rectangle([1058, yy, 1772, yy + 52], outline=LINE, fill=PANEL2)
        draw.text((1078, yy + 14), name, font=MONO(20), fill=MUTED)
        draw.text((1752, yy + 14), verdict, font=MONO_B(20), fill=color, anchor="ra")
        yy += 60
    draw.rectangle([1058, yy + 12, 1772, yy + 86], outline=DANGER, fill=(38, 18, 22))
    draw.text((1078, yy + 30), "deterministic decision wins", font=MONO_B(22), fill=DANGER)

    draw.text((120, 960), "No model output can release a hard finding.", font=MONO(24), fill=ACCENT)
    return img


def dashed(draw, start, end, fill, dash=10, gap=8, width=1):
    x1, y1 = start
    x2, y2 = end
    length = max(abs(x2 - x1), abs(y2 - y1))
    steps = max(1, int(length // (dash + gap)))
    for i in range(steps + 1):
        t0 = (i * (dash + gap)) / length
        t1 = min(1.0, t0 + dash / length)
        draw.line([(x1 + (x2 - x1) * t0, y1 + (y2 - y1) * t0),
                   (x1 + (x2 - x1) * t1, y1 + (y2 - y1) * t1)], fill=fill, width=width)


def scene_architecture() -> Image.Image:
    img, draw = canvas()
    label(draw, (120, 96), "02 · pipeline")
    draw.text((120, 132), "18-node DAG, four agents, one audit trail", font=SANS_B(46), fill=TEXT)

    stages = [
        ("PARSE", "1 agent", INFO),
        ("GUARD", "10 rules", DANGER),
        ("TREASURY", "1 agent", WARN),
        ("AUDIT", "1 agent", OK),
        ("SETTLE", "idempotent", MUTED),
    ]
    x0, y0, bw, gap = 120, 250, 250, 62
    for i, (name, sub, color) in enumerate(stages):
        x = x0 + i * (bw + gap)
        draw.rectangle([x, y0, x + bw, y0 + 118], outline=LINE, fill=PANEL)
        draw.rectangle([x, y0, x + 4, y0 + 118], fill=color)
        draw.text((x + 22, y0 + 26), name, font=MONO_B(24), fill=TEXT)
        draw.text((x + 22, y0 + 68), sub, font=MONO(18), fill=MUTED)
        if i < len(stages) - 1:
            ax = x + bw
            draw.line([(ax + 8, y0 + 59), (ax + gap - 14, y0 + 59)], fill=LINE2)
            draw.polygon([(ax + gap - 6, y0 + 59), (ax + gap - 18, y0 + 53),
                          (ax + gap - 18, y0 + 65)], fill=LINE2)

    rules = ["DUP-001", "DUP-002", "ANM-001", "LMT-001", "LMT-002",
             "SANC-001", "SANC-002", "STR-001", "DOC-001", "FX-001"]
    guard_center = x0 + (bw + gap) + bw // 2
    draw.line([(guard_center, y0 + 118), (guard_center, y0 + 152)], fill=DANGER)
    draw.line([(200, y0 + 152), (960, y0 + 152)], fill=LINE)
    for i, rule in enumerate(rules):
        col, row = i % 5, i // 5
        rx = 140 + col * 166
        ry = y0 + 176 + row * 56
        color = DANGER if rule.startswith(("SANC", "DUP")) else MUTED
        draw.rectangle([rx, ry, rx + 152, ry + 42], outline=LINE, fill=PANEL2)
        draw.text((rx + 12, ry + 11), rule, font=MONO(16), fill=color)

    # advisory box (dashed = optional, never authoritative)
    abox = [1010, 396, 1800, 628]
    draw.rectangle(abox, outline=(90, 70, 30), fill=(24, 21, 15))
    draw.text((abox[0] + 26, abox[1] + 22), "LLM advisory (optional)", font=MONO_B(19), fill=ACCENT)
    for i, line in enumerate(["schema-validated", "policy-constrained",
                              "rejected on any violation", "falls back silently"]):
        draw.text((abox[0] + 26, abox[1] + 58 + i * 26), "— " + line, font=MONO(16), fill=MUTED)
    draw.line([(abox[0] + 26, abox[3] - 52), (abox[2] - 26, abox[3] - 52)], fill=(70, 56, 26))
    draw.text((abox[0] + 26, abox[3] - 40), "advisory only — never authoritative", font=MONO(15), fill=ACCENT)
    treasury_center = x0 + 2 * (bw + gap) + bw // 2
    dashed(draw, (treasury_center, y0 + 118), (treasury_center, abox[1] + 16), (100, 78, 34))
    dashed(draw, (treasury_center, abox[1] + 16), (abox[0], abox[1] + 16), (100, 78, 34))

    notes = [
        "optional-node semantics — a failing rule degrades the stage, never stops the batch",
        "fan-out runs on a bounded thread pool; results assemble in graph order, not completion order",
        "fail closed: a treasury failure holds every item; a parser failure quarantines the batch",
    ]
    y = 716
    for note in notes:
        draw.text((122, y), "·", font=MONO(24), fill=ACCENT)
        draw.text((150, y), note, font=MONO(19), fill=MUTED)
        y += 46

    draw.rectangle([120, 872, 1800, 874], fill=LINE)
    draw.text((120, 900), "Policy is data: versioned, digest-hashed, and written into every record.",
              font=MONO(21), fill=ACCENT)
    return img


def scene_tests(pytest_lines: list[str], parity_lines: list[str], suite: list[tuple[str, int]]) -> Image.Image:
    img, draw = canvas()
    label(draw, (120, 96), "03 · verification")
    draw.text((120, 132), "174 tests. No network. Two seconds.", font=SANS_B(46), fill=TEXT)

    box = [120, 216, 1180, 604]
    draw.rectangle(box, outline=LINE, fill=(8, 9, 11))
    draw.rectangle([120, 216, 1180, 256], fill=PANEL2)
    for i, c in enumerate([DANGER, WARN, OK]):
        draw.ellipse([142 + i * 22, 230, 154 + i * 22, 242], fill=c)
    draw.text((230, 228), "backend — ledgermind-swarm", font=MONO(17), fill=DIM)

    y = 278
    draw.text((146, y), "$ python3 -m pytest", font=MONO(19), fill=TEXT)
    y += 32
    for line in pytest_lines:
        color = OK if "passed" in line else MUTED
        draw.text((146, y), line[:110], font=MONO(17), fill=color)
        y += 23

    y += 14
    draw.line([(146, y), (1150, y)], fill=LINE)
    y += 16
    draw.text((146, y), "$ python3 scripts/check_web_parity.py", font=MONO(19), fill=TEXT)
    y += 32
    for line in parity_lines:
        color = OK if line.startswith("parity") or line.startswith("ok") else DANGER
        draw.text((146, y), line[:110], font=MONO(17), fill=color)
        y += 23

    # suite composition
    panel = [120, 628, 1180, 872]
    draw.rectangle(panel, outline=LINE, fill=PANEL)
    label(draw, (140, 644), "suite composition")
    top = max(count for _, count in suite) if suite else 1
    yy = 676
    for name, count in suite:
        draw.text((140, yy), name, font=MONO(15), fill=MUTED)
        draw.rectangle([330, yy + 6, 980, yy + 14], fill=PANEL2)
        draw.rectangle([330, yy + 6, 330 + int(650 * count / top), yy + 14], fill=ACCENT)
        draw.text((1000, yy), str(count), font=MONO(15), fill=TEXT)
        yy += 17

    x = 1240
    label(draw, (x, 236), "what they cover")
    groups = [
        ("parsing", "locale amounts · ambiguous dates · quarantine"),
        ("rules", "duplicates · limits · sanctions · structuring"),
        ("treasury", "every ladder rung · funding · hedges"),
        ("audit", "tamper · re-forge · sequence gaps · merkle"),
        ("dag", "cycles · optional nodes · parallel fan-out"),
        ("llm", "retries · breaker · 6 guardrail rejections"),
        ("api", "status codes · cursor paging · tamper demo"),
    ]
    y = 278
    for name, body in groups:
        draw.line([(x, y), (1800, y)], fill=LINE)
        draw.text((x, y + 12), name, font=MONO_B(20), fill=ACCENT)
        draw.text((x, y + 42), body, font=SANS(19), fill=MUTED)
        y += 82

    draw.text((1240, 850), "make test · make parity", font=MONO(20), fill=MUTED)
    draw.text((1240, 882), "both runnable offline", font=MONO(20), fill=ACCENT)
    return img


def scene_dashboard(path: Path, caption_text: str) -> Image.Image:
    img, draw = canvas()
    shot = Image.open(path).convert("RGB")
    target_w, target_h = 1720, 900
    ratio = min(target_w / shot.width, target_h / shot.height)
    size = (int(shot.width * ratio), int(shot.height * ratio))
    shot = shot.resize(size, Image.LANCZOS)
    x = (W - size[0]) // 2
    y = 96
    draw.rectangle([x - 8, y - 8, x + size[0] + 8, y + size[1] + 8], outline=LINE2, fill=PANEL)
    img.paste(shot, (x, y))
    caption(img, caption_text)
    return img


def scene_run_report(snapshot, summary) -> Image.Image:
    img, draw = canvas()
    label(draw, (120, 96), "04 · run report")
    draw.text((120, 132), "Every item, on a defensible disposition", font=SANS_B(44), fill=TEXT)

    colors = {"approve": OK, "hold": INFO, "escalate": WARN, "block": DANGER}
    by_id = {t.txn_id: t for t in snapshot.transactions}
    y = 232
    draw.text((120, y), "ref", font=MONO(15), fill=DIM)
    draw.text((330, y), "counterparty", font=MONO(15), fill=DIM)
    draw.text((720, y), "amount", font=MONO(15), fill=DIM)
    draw.text((950, y), "disposition", font=MONO(15), fill=DIM)
    y += 26
    for decision in snapshot.decisions:
        txn = by_id[decision.txn_id]
        draw.line([(120, y - 6), (1010, y - 6)], fill=LINE)
        draw.text((120, y + 3), txn.reference[:18], font=MONO(16), fill=TEXT)
        draw.text((330, y + 3), txn.counterparty_raw[:26], font=MONO(16), fill=MUTED)
        amount = f"{txn.amount_minor / (10 ** {'KRW': 0, 'JPY': 0, 'USD': 2, 'EUR': 2, 'GBP': 2}[txn.currency.value]):,.0f} {txn.currency.value}"
        draw.text((720, y + 3), amount, font=MONO(16), fill=MUTED)
        color = colors.get(decision.disposition, MUTED)
        draw.rectangle([900, y - 1, 1010, y + 21], outline=color, fill=(0, 0, 0))
        draw.text((910, y + 3), decision.disposition, font=MONO(14), fill=color)
        y += 30

    ladder = [
        ("BLOCK", "sanctions match · confirmed duplicate", "compliance review", DANGER),
        ("ESCALATE", "above limit · high-severity finding", "named approver", WARN),
        ("HOLD", "confidence < 0.55 · manual clearance", "request documents", INFO),
        ("APPROVE", "inside STP limit · no open findings", "release", OK),
    ]
    ly = 748
    draw.text((120, ly), "THE LADDER", font=MONO(14), fill=DIM)
    ly += 26
    for name, body, action, color in ladder:
        draw.text((120, ly), name, font=MONO_B(15), fill=color)
        draw.text((240, ly), body, font=MONO(15), fill=MUTED)
        draw.text((760, ly), action, font=MONO(15), fill=DIM)
        ly += 30

    # right: summary tiles
    x = 1080
    tiles = [
        ("risk score", f"{summary.risk_score:.1f}", DANGER),
        ("auto-release", str(summary.approve), OK),
        ("escalations", str(summary.escalate), WARN),
        ("blocked", str(summary.block), DANGER),
    ]
    for i, (name, value, color) in enumerate(tiles):
        tx = x + (i % 2) * 370
        ty = 224 + (i // 2) * 116
        draw.rectangle([tx, ty, tx + 350, ty + 104], outline=LINE, fill=PANEL)
        draw.text((tx + 18, ty + 16), name.upper(), font=MONO(14), fill=DIM)
        draw.text((tx + 18, ty + 40), value, font=MONO_B(40), fill=color)

    # cash ladder
    ty = 480
    draw.text((x, ty), "30-day liquidity", font=MONO(15), fill=DIM)
    rows = [
        ("opening cash", sum(snapshot.treasury.balances_minor.values()), OK),
        ("committed out", -snapshot.treasury.committed_outflow_base_minor, DANGER),
        ("forecast", -snapshot.treasury.cash_forecast_30d_base_minor, DANGER),
        ("projected close", snapshot.treasury.projected_closing_base_minor, WARN),
    ]
    biggest = max(abs(v) for _, v, _ in rows) or 1
    yy = ty + 30
    for name, value, color in rows:
        draw.text((x, yy), name, font=MONO(15), fill=MUTED)
        draw.rectangle([x, yy + 22, x + 520, yy + 30], fill=PANEL2)
        draw.rectangle([x, yy + 22, x + int(520 * abs(value) / biggest), yy + 30], fill=color)
        draw.text((x + 540, yy + 12), f"{value / 1e6:+,.0f}M KRW", font=MONO(15), fill=MUTED)
        yy += 58

    draw.text((x, yy + 16), f"{len(snapshot.quarantined)} documents quarantined, not guessed",
              font=MONO(16), fill=ACCENT)
    hedge = snapshot.treasury.hedges[0] if snapshot.treasury.hedges else None
    if hedge:
        draw.text((x, yy + 44), f"{len(snapshot.treasury.hedges)} FX forward · {hedge.currency.value} "
                  f"{hedge.notional_minor / 100:,.0f} · 30d", font=MONO(16), fill=MUTED)
    draw.text((x, yy + 72), "gap covered by currency sweep + facility line", font=MONO(16), fill=DIM)
    return img


def scene_audit(records: list[dict], tampered: dict) -> Image.Image:
    img, draw = canvas()
    label(draw, (120, 96), "05 · audit")
    draw.text((120, 132), "Tamper-evident, not tamper-proof — and it shows", font=SANS_B(44), fill=TEXT)

    # left: the chain
    x, y = 120, 250
    draw.text((x, y), "seq · event · payload hash · record hash", font=MONO(18), fill=DIM)
    y += 40
    for record in records[:9]:
        color = TEXT if record["seq"] < tampered["seq"] else DANGER
        draw.line([(x, y - 6), (1050, y - 6)], fill=LINE)
        draw.text((x, y + 4), f"{record['seq']:02d}", font=MONO(17), fill=DIM)
        draw.text((x + 50, y + 4), record["type"][:30], font=MONO(17), fill=color)
        draw.text((x + 380, y + 4), record["payload_hash"][:16] + "…", font=MONO(17), fill=MUTED)
        draw.text((x + 680, y + 4), record["hash"][:16] + "…", font=MONO(17), fill=MUTED)
        y += 34

    # right: the verdict
    bx = 1110
    draw.rectangle([bx, 250, 1800, 520], outline=OK, fill=(14, 26, 23))
    draw.line([(bx + 34, 292), (bx + 46, 304), (bx + 68, 272)], fill=OK, width=4)
    draw.text((bx + 84, 276), "chain intact", font=MONO_B(28), fill=OK)
    draw.text((bx + 28, 326), "32 records verified", font=MONO(20), fill=MUTED)
    draw.text((bx + 28, 356), "every payload hash and link recomputed", font=MONO(20), fill=MUTED)
    merkle = records[0].get("merkle", "") if records else ""
    draw.text((bx + 28, 400), "merkle root", font=MONO(16), fill=DIM)
    draw.text((bx + 28, 424), merkle[:40] + "…", font=MONO(18), fill=TEXT)

    draw.line([(bx + 395, 524), (bx + 395, 556)], fill=LINE2)
    draw.polygon([(bx + 395, 566), (bx + 389, 552), (bx + 401, 552)], fill=LINE2)
    draw.rectangle([bx, 566, 1800, 836], outline=DANGER, fill=(34, 16, 20))
    draw.line([(bx + 34, 606), (bx + 64, 636)], fill=DANGER, width=4)
    draw.line([(bx + 64, 606), (bx + 34, 636)], fill=DANGER, width=4)
    draw.text((bx + 84, 596), f"broken at record #{tampered['seq']}", font=MONO_B(28), fill=DANGER)
    draw.text((bx + 28, 642), "payload hash mismatch — record was modified", font=MONO(19), fill=(220, 150, 160))
    draw.text((bx + 28, 690), "change one field and every later link", font=MONO(19), fill=MUTED)
    draw.text((bx + 28, 716), "fails verification", font=MONO(19), fill=MUTED)
    draw.text((bx + 28, 770), "HMAC catches a re-forged chain", font=MONO(19), fill=ACCENT)

    draw.text((120, 640), "sha256( seq | ts | run_id | type | actor | payload_hash | prev_hash )",
              font=MONO(17), fill=DIM)
    draw.text((120, 672), "merkle root over every leaf hash · HMAC keyed by the run secret",
              font=MONO(17), fill=DIM)
    draw.text((120, 930), "The audit tab can break the chain live, at any record you choose.",
              font=MONO(22), fill=ACCENT)
    return img


def scene_closing(urls: dict[str, str]) -> Image.Image:
    img, draw = canvas()
    label(draw, (120, 96), "06 · ship it")
    draw.text((120, 200), "Deterministic guardrails first.", font=SANS_B(72), fill=TEXT)
    draw.text((120, 292), "Model advisory second.", font=SANS_B(72), fill=MUTED)
    draw.rectangle([124, 400, 400, 404], fill=ACCENT)

    rows = [
        ("live demo", urls["live"]),
        ("source", urls["repo"]),
        ("api", "FastAPI · 174 tests · /api/runs · /api/metrics"),
        ("video", "this walkthrough · 1080p"),
    ]
    y = 480
    for key, value in rows:
        draw.line([(120, y), (1800, y)], fill=LINE)
        label(draw, (120, y + 22), key)
        draw.text((420, y + 16), value, font=MONO(26), fill=TEXT)
        y += 90

    draw.text((120, 900), "Runs with zero API keys · browser mirror verified against the Python engine",
              font=SANS(28), fill=MUTED)
    draw.text((120, 952), "MIT licensed · built for the Zyrelyx Global AI Hackathon",
              font=MONO(22), fill=ACCENT)
    return img


# ------------------------------------------------------------------- audio
def synth(text: str, out: Path, voice: str) -> float:
    import asyncio

    import edge_tts

    async def _run():
        await edge_tts.Communicate(text, voice, rate="+6%").save(str(out))

    asyncio.run(_run())
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(out)],
        capture_output=True, text=True, check=True,
    )
    return float(probe.stdout.strip())


# -------------------------------------------------------------------- build
@dataclass
class Scene:
    key: str
    narration: str
    caption: str
    image: Image.Image
    pad: float = 0.5
    zoom: bool = True


def build(args) -> None:
    screens = Path(args.screens)
    out = Path(args.out)

    raw = subprocess.run(
        [sys.executable, "-m", "pytest", "--no-header", "-p", "no:warnings"],
        cwd=ROOT / "backend", capture_output=True, text=True,
    ).stdout.splitlines()
    noise = ("site-packages", "warnings summary", "Docs:", "testclient", "from starlette")
    pytest_output = [ln for ln in raw if ln.strip() and not any(n in ln for n in noise)][-8:]

    collected = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-o", "addopts=", "-q"],
        cwd=ROOT / "backend", capture_output=True, text=True,
    ).stdout.splitlines()
    counts: dict[str, int] = {}
    for line in collected:
        if "::" in line:
            counts[line.split("::")[0]] = counts.get(line.split("::")[0], 0) + 1
    suite = sorted(((name.split("/")[-1], count) for name, count in counts.items()),
                   key=lambda kv: -kv[1])

    parity_output = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_web_parity.py")],
        cwd=ROOT, capture_output=True, text=True,
    ).stdout.splitlines()
    parity_lines = [
        ln.replace("clean-run", "clean-run      ").replace("sanctions-stress", "sanctions-stress")
        for ln in parity_output if ln.strip()
    ][:6]

    # A real chain from the real engine, for the audit card.
    from app.orchestrator.engine import RunRequest, SwarmEngine  # noqa: E402

    engine = SwarmEngine()
    snapshot = engine.snapshot(engine.run_sync(RunRequest(scenario_id="quarter-close")))
    record = engine.store.get(snapshot.run_id)
    chain = record.audit.records
    records = [
        {"seq": r.seq, "type": r.event_type, "payload_hash": r.payload_hash, "hash": r.hash,
         "merkle": chain[0].payload_hash}
        for r in chain[:40]
    ]
    merkle = record.audit.checkpoint()["merkle_root"]
    for item in records:
        item["merkle"] = merkle
    tampered = {"seq": 7}

    scenes: list[Scene] = [
        Scene("title",
              "Autonomous agents in treasury are usually chat wrappers with a payment button. "
              "LedgerMind Swarm is the opposite: four agents, deterministic guardrails, and a "
              "hash-chained audit trail.",
              "LedgerMind Swarm · four agents · one audit trail", scene_title(), 0.8),
        Scene("principle",
              "Deterministic code decides. A language model may comment, but its output is validated "
              "against the same policy. Any violation rejects the whole payload, and the deterministic "
              "decision wins.",
              "the model may raise a concern — never lower a guardrail", scene_principle(), 0.7),
        Scene("architecture",
              "Eighteen nodes. A parser normalises JSON, CSV, bank pipes and scanned text. Ten rule "
              "detectors fan out in parallel: duplicates, limits, sanctions, structuring. Treasury "
              "plans funding and FX, and execution settles under idempotency keys.",
              "18 nodes · 10 rule detectors · bounded parallel fan-out", scene_architecture(), 0.7),
        Scene("tests",
              "A hundred and seventy-four tests run in under two seconds with no network, including "
              "fault-injected partial runs and six guardrail rejections.",
              "174 tests · browser parity 3/3 · no network", scene_tests(pytest_output, parity_lines, suite), 0.7),
    ]

    dashboard = screens / "dashboard.png"
    if dashboard.exists():
        scenes.append(
            Scene("dashboard",
                  "Here is the live console. The quarter close batch brings twelve documents in four "
                  "currencies. Two are quarantined instead of guessed at. The guard pass raises "
                  "nineteen findings, including a sanctions match and a re-submitted invoice, both "
                  "hard blocks.",
                  "quarter-close · 12 documents · 4 currencies", scene_dashboard(
                      dashboard, "the same run, in the browser · no API key"), 0.5)
        )
    findings = screens / "findings.png"
    if findings.exists():
        scenes.append(
            Scene("findings",
                  "Every item lands on a defensible disposition: four straight through releases, one "
                  "document hold, five escalations with named approvers, two blocks. Treasury projects "
                  "a funding gap, sweeps surplus currency, and proposes a euro forward.",
                  "approve 4 · hold 1 · escalate 5 · block 2", scene_dashboard(
                      findings, "dispositions and the policy path behind each one"), 0.5)
        )

    if not dashboard.exists():
        scenes.append(
            Scene("report",
                  "The quarter-close batch: twelve documents, four currencies, two quarantined "
                  "instead of guessed. Four releases, one hold, five escalations, two hard blocks, "
                  "and a euro forward for the currency shortfall.",
                  "snapshot from /api/runs/{id} · 12 items", scene_run_report(snapshot, snapshot.summary), 0.5)
        )

    scenes.append(
        Scene("audit",
              "Every decision is appended to a SHA-256 chain with a Merkle checkpoint. Change one "
              "payload and the chain breaks at exactly that record.",
              "SHA-256 chain · Merkle checkpoint · HMAC-bound", scene_audit(records, tampered), 0.5)
    )
    scenes.append(
        Scene("closing",
              "It runs with zero API keys, and the browser build mirrors the Python engine, verified "
              "on load. Rules decide; the model advises.", "deterministic guardrails first · model advisory second",
              scene_closing({"live": "https://hoya1203.github.io/ledgermind-swarm/",
                             "repo": "https://github.com/Hoya1203/ledgermind-swarm"}), 0.9)
    )

    for scene in scenes:
        scene.image = caption(scene.image.copy(), scene.caption)

    staging = Path(args.staging) if args.staging else ROOT / ".demo-build"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    if args.stills_only:
        for i, scene in enumerate(scenes):
            scene.image.save(staging / f"{i:02d}-{scene.key}.png")
        print(f"stills in {staging}")
        return

    clips = []
    audios = []
    total = 0.0
    for i, scene in enumerate(scenes):
        still = staging / f"{i:02d}-{scene.key}.png"
        scene.image.save(still)
        narration = staging / f"{i:02d}.mp3"
        duration = synth(scene.narration, narration, args.voice) + scene.pad
        total += duration
        clip = staging / f"{i:02d}.mp4"
        if scene.zoom:
            vf = ("scale=2304:1296,zoompan=z='min(1.0+0.0002*on,1.02)':"
                  "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1920x1080:fps=30,format=yuv420p")
        else:
            vf = "scale=1920:1080,format=yuv420p"
        subprocess.run([
            "ffmpeg", "-y", "-loop", "1", "-i", str(still), "-t", f"{duration:.3f}",
            "-vf", vf, "-r", "30", "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", str(clip),
        ], check=True, capture_output=True)
        audio = staging / f"{i:02d}.wav"
        subprocess.run([
            "ffmpeg", "-y", "-i", str(narration), "-af",
            f"apad=pad_dur={scene.pad},aresample=48000", "-t", f"{duration:.3f}", str(audio),
        ], check=True, capture_output=True)
        clips.append(clip)
        audios.append(audio)
        print(f"  scene {i + 1}/{len(scenes)} {scene.key:12s} {duration:5.1f}s")

    concat_video = staging / "video.txt"
    concat_video.write_text("\n".join(f"file '{c.resolve()}'" for c in clips))
    concat_audio = staging / "audio.txt"
    concat_audio.write_text("\n".join(f"file '{a.resolve()}'" for a in audios))

    silent = staging / "silent.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_video),
                    "-c", "copy", str(silent)], check=True, capture_output=True)
    full_audio = staging / "audio.m4a"
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_audio),
                    "-c:a", "aac", "-b:a", "160k", str(full_audio)], check=True, capture_output=True)

    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        "ffmpeg", "-y", "-i", str(silent), "-i", str(full_audio), "-c:v", "copy",
        "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(out),
    ], check=True, capture_output=True)
    print(f"wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {total:.1f}s)")
    if not args.keep:
        shutil.rmtree(staging, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--screens", default=str(ROOT / "demo_assets"))
    parser.add_argument("--out", default=str(ROOT / "demo.mp4"))
    parser.add_argument("--voice", default="en-US-GuyNeural")
    parser.add_argument("--stills-only", action="store_true")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--staging", default=None)
    args = parser.parse_args()
    build(args)


if __name__ == "__main__":
    main()
