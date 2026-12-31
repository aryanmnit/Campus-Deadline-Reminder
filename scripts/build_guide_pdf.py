#!/usr/bin/env python3
"""Render docs/project-guide.md to a paginated, bookmarked PDF.

Pure standard library. No pandoc, no LaTeX, no headless browser, no pip install.
The sandbox that produced this file has no reachable package registry, so the
PDF is emitted directly: base-14 fonts (Helvetica, Courier) need no embedding
and give real text operators, so the output is selectable and searchable.

Supported Markdown subset, matching what the guide is written in:
  ## / ### / #### headings, paragraphs, `- ` bullets, `1. ` ordered lists,
  fenced code blocks with a language tag, simple pipe tables, **bold**,
  `inline code`.

Usage:
    python3 scripts/build_guide_pdf.py docs/project-guide.md docs/project-guide.pdf
"""

from __future__ import annotations

import re
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path

# --- Page geometry (A4, points) -----------------------------------------

PAGE_W, PAGE_H = 595.276, 841.890
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 54.0, 62.0, 56.0
CONTENT_W = PAGE_W - 2 * MARGIN_X
TOP_Y = PAGE_H - MARGIN_TOP
BOTTOM_Y = MARGIN_BOTTOM

BODY_SIZE, BODY_LEAD = 9.6, 13.4
CODE_SIZE, CODE_LEAD = 7.9, 10.1
TABLE_SIZE, TABLE_LEAD = 8.6, 11.8

H_SIZES = {1: 21.0, 2: 15.2, 3: 12.2, 4: 10.6}
H_LEAD = {1: 26.0, 2: 20.0, 3: 16.0, 4: 14.4}
H_SPACE_BEFORE = {1: 20.0, 2: 17.0, 3: 12.0, 4: 9.0}
H_SPACE_AFTER = {1: 9.0, 2: 7.0, 3: 5.0, 4: 4.0}

# --- Colours (r, g, b) in 0..1 ------------------------------------------

INK = (0.13, 0.14, 0.16)
HEADING_INK = (0.07, 0.09, 0.13)
RULE = (0.80, 0.82, 0.86)
MUTED = (0.42, 0.45, 0.50)
CODE_BG = (0.965, 0.97, 0.98)
CODE_INK = (0.17, 0.19, 0.22)
ACCENT = (0.14, 0.33, 0.62)

SYN = {
    "keyword": (0.52, 0.12, 0.55),
    "string": (0.11, 0.43, 0.24),
    "comment": (0.45, 0.48, 0.53),
    "number": (0.70, 0.33, 0.07),
    "builtin": (0.14, 0.33, 0.62),
}

# --- Base-14 font metrics (units per 1000) ------------------------------

_HELV = (
    "278 278 355 556 556 889 667 191 333 333 389 584 278 333 278 278 556 556 556 556 556 556 "
    "556 556 556 556 278 278 584 584 584 556 1015 667 667 722 722 667 611 778 722 278 500 667 "
    "556 833 722 778 667 778 722 667 611 722 667 944 667 667 611 278 278 278 469 556 333 556 "
    "556 500 556 556 278 556 556 222 222 500 222 833 556 556 556 556 333 500 278 556 500 722 "
    "500 500 500 334 260 334 584"
)
_HELV_B = (
    "278 333 474 556 556 889 722 238 333 333 389 584 278 333 278 278 556 556 556 556 556 556 "
    "556 556 556 556 333 333 584 584 584 611 975 722 722 722 722 667 611 778 722 278 556 722 "
    "611 833 722 778 667 778 722 667 611 722 667 944 667 667 611 333 278 333 584 556 333 556 "
    "611 556 611 556 333 611 611 278 278 556 278 889 611 611 611 611 389 556 333 611 556 778 "
    "556 556 500 389 280 389 584"
)


def _widths(spec: str) -> dict[str, float]:
    values = [int(v) for v in spec.split()]
    return {chr(32 + i): v / 1000.0 for i, v in enumerate(values)}


W_REG = _widths(_HELV)
W_BOLD = _widths(_HELV_B)
W_MONO = {chr(c): 0.600 for c in range(32, 127)}

FONT_KEY = {"regular": "F1", "bold": "F2", "italic": "F3", "mono": "F4"}
FONT_WIDTHS = {"regular": W_REG, "bold": W_BOLD, "italic": W_REG, "mono": W_MONO}


def text_width(s: str, style: str, size: float) -> float:
    table = FONT_WIDTHS[style]
    default = 0.600 if style == "mono" else 0.556
    return sum(table.get(ch, default) for ch in s) * size


# --- Character sanitising ------------------------------------------------
# WinAnsiEncoding cannot represent box-drawing glyphs or typographic dashes,
# and a missing glyph would silently drop a character out of a diagram.

TRANSLATE = {
    "\u2014": "-", "\u2013": "-", "\u2212": "-", "\u2010": "-", "\u2011": "-",
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"',
    "\u2026": "...", "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u200b": "",
    "\u2192": "->", "\u2190": "<-", "\u2194": "<->", "\u21d2": "=>",
    "\u2265": ">=", "\u2264": "<=", "\u2260": "!=", "\u00d7": "x", "\u00b7": "-",
    "\u2022": "-", "\u25cf": "-", "\u25cb": "o", "\u2713": "yes", "\u2717": "no",
    "\u2500": "-", "\u2501": "-", "\u2502": "|", "\u2503": "|",
    "\u250c": "+", "\u250f": "+", "\u2510": "+", "\u2513": "+",
    "\u2514": "+", "\u2517": "+", "\u2518": "+", "\u251b": "+",
    "\u251c": "+", "\u2523": "+", "\u2524": "+", "\u252b": "+",
    "\u252c": "+", "\u2533": "+", "\u2534": "+", "\u253b": "+",
    "\u253c": "+", "\u254b": "+", "\u2550": "=", "\u2551": "|",
    "\u2588": "#", "\u2591": ".", "\u2592": ":", "\u2593": "#",
    "\u00e9": "e", "\u00e8": "e", "\u00ea": "e",
}


def sanitize(s: str) -> str:
    for src, dst in TRANSLATE.items():
        if src in s:
            s = s.replace(src, dst)
    return "".join(ch if 32 <= ord(ch) < 127 else ("?" if ord(ch) > 126 else ch) for ch in s)


# --- Block model ---------------------------------------------------------


@dataclass
class Block:
    kind: str                      # heading para bullet ordered code table rule
    level: int = 0
    text: str = ""
    items: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    lang: str = ""
    rows: list[list[str]] = field(default_factory=list)


HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
BULLET_RE = re.compile(r"^[-*]\s+(.*)$")
ORDERED_RE = re.compile(r"^(\d+)[.)]\s+(.*)$")
FENCE_RE = re.compile(r"^```\s*([A-Za-z0-9_+-]*)\s*$")
TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def parse_markdown(src: str) -> list[Block]:
    lines = src.replace("\r\n", "\n").split("\n")
    blocks: list[Block] = []
    i, n = 0, len(lines)
    para: list[str] = []
    bullets: list[str] = []
    ordered: list[str] = []

    def flush_para() -> None:
        nonlocal para
        if para:
            blocks.append(Block("para", text=" ".join(x.strip() for x in para)))
            para = []

    def flush_lists() -> None:
        nonlocal bullets, ordered
        if bullets:
            blocks.append(Block("bullet", items=bullets))
            bullets = []
        if ordered:
            blocks.append(Block("ordered", items=ordered))
            ordered = []

    def flush_all() -> None:
        flush_para()
        flush_lists()

    while i < n:
        line = lines[i]

        fence = FENCE_RE.match(line.strip())
        if fence:
            flush_all()
            lang = fence.group(1).lower()
            i += 1
            body: list[str] = []
            while i < n and not FENCE_RE.match(lines[i].strip()):
                body.append(lines[i])
                i += 1
            i += 1
            blocks.append(Block("code", lines=body, lang=lang))
            continue

        heading = HEADING_RE.match(line)
        if heading:
            flush_all()
            level = min(len(heading.group(1)), 4)
            blocks.append(Block("heading", level=level, text=heading.group(2).strip()))
            i += 1
            continue

        # A pipe table needs a separator row directly under its header.
        if line.lstrip().startswith("|") and i + 1 < n and TABLE_SEP_RE.match(lines[i + 1]):
            flush_all()
            rows: list[list[str]] = []
            header = [c.strip() for c in line.strip().strip("|").split("|")]
            rows.append(header)
            i += 2
            while i < n and lines[i].lstrip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            blocks.append(Block("table", rows=rows))
            continue

        if not line.strip():
            flush_all()
            i += 1
            continue

        if line.strip() in {"---", "***", "___"}:
            flush_all()
            blocks.append(Block("rule"))
            i += 1
            continue

        bullet = BULLET_RE.match(line.strip())
        if bullet:
            flush_para()
            if ordered:
                blocks.append(Block("ordered", items=ordered))
                ordered = []
            bullets.append(bullet.group(1).strip())
            i += 1
            # Continuation lines of the same bullet.
            while i < n and lines[i].startswith(("  ", "\t")) and lines[i].strip() \
                    and not BULLET_RE.match(lines[i].strip()) \
                    and not ORDERED_RE.match(lines[i].strip()) \
                    and not FENCE_RE.match(lines[i].strip()):
                bullets[-1] += " " + lines[i].strip()
                i += 1
            continue

        order = ORDERED_RE.match(line.strip())
        if order:
            flush_para()
            if bullets:
                blocks.append(Block("bullet", items=bullets))
                bullets = []
            ordered.append(order.group(2).strip())
            i += 1
            while i < n and lines[i].startswith(("  ", "\t")) and lines[i].strip() \
                    and not BULLET_RE.match(lines[i].strip()) \
                    and not ORDERED_RE.match(lines[i].strip()) \
                    and not FENCE_RE.match(lines[i].strip()):
                ordered[-1] += " " + lines[i].strip()
                i += 1
            continue

        flush_lists()
        para.append(line)
        i += 1

    flush_all()
    return blocks


# --- Inline runs ---------------------------------------------------------

INLINE_RE = re.compile(r"(\*\*.+?\*\*|`[^`]+`|\*[^*\n]+\*)", re.S)


def inline_runs(text: str) -> list[tuple[str, str]]:
    """Split text into (string, style) runs."""
    runs: list[tuple[str, str]] = []
    for part in INLINE_RE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            runs.append((sanitize(part[2:-2]), "bold"))
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            runs.append((sanitize(part[1:-1]), "mono"))
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            runs.append((sanitize(part[1:-1]), "italic"))
        else:
            runs.append((sanitize(part), "regular"))
    return [r for r in runs if r[0]]


def wrap_runs(
    runs: list[tuple[str, str]], size: float, max_width: float
) -> list[list[tuple[str, str]]]:
    """Greedy word wrap that keeps per-word styling."""
    words: list[tuple[str, str]] = []
    for text, style in runs:
        pieces = re.split(r"(\s+)", text)
        for piece in pieces:
            if piece:
                words.append((piece, style))

    out: list[list[tuple[str, str]]] = []
    line: list[tuple[str, str]] = []
    width = 0.0
    for word, style in words:
        if word.isspace():
            if not line:
                continue
            w = text_width(" ", style, size)
            if width + w > max_width:
                out.append(line)
                line, width = [], 0.0
            else:
                line.append((" ", style))
                width += w
            continue
        w = text_width(word, style, size)
        if line and width + w > max_width:
            out.append(line)
            line, width = [], 0.0
        # Hard-break any word wider than the column, whether or not it is first
        # on the line. A long URL in a narrow table cell hits this.
        while w > max_width and len(word) > 1:
            cut = len(word)
            while cut > 1 and text_width(word[:cut], style, size) > max_width:
                cut -= 1
            if line:
                out.append(line)
                line, width = [], 0.0
            out.append([(word[:cut], style)])
            word = word[cut:]
            w = text_width(word, style, size)
        if not word:
            continue
        line.append((word, style))
        width += w
    if line:
        out.append(line)
    return out or [[]]


# --- Syntax highlighting -------------------------------------------------

KEYWORDS = {
    "python": """def class return if elif else for while in not and or is None True False
        import from as with try except finally raise await async yield lambda pass break
        continue global nonlocal assert del self cls""".split(),
    "sql": """SELECT FROM WHERE INSERT INTO VALUES UPDATE SET DELETE JOIN LEFT RIGHT INNER
        OUTER CROSS LATERAL ON AND OR NOT NULL IS AS ORDER BY GROUP LIMIT OFFSET RETURNING
        CONFLICT DO NOTHING FOR LOCKED SKIP CREATE TABLE INDEX UNIQUE CHECK CONSTRAINT
        PRIMARY KEY FOREIGN REFERENCES ALTER DROP CAST INTERVAL COUNT MIN MAX NOW BETWEEN
        EXISTS CASE WHEN THEN END ASC DESC WITH DISTINCT TRUNCATE CASCADE ALL""".split(),
    "ts": """const let var function return if else for while import from export default
        interface type class extends implements new await async try catch finally throw
        typeof instanceof as readonly public private static void null undefined true false
        enum namespace""".split(),
    "bash": """if then else fi for do done while case esac function export set echo cd exit
        return local source sudo apt-get docker git make curl test""".split(),
    "yaml": """true false null yes no on off""".split(),
    "nginx": """server location listen root index proxy_pass resolver set add_header
        try_files expires gzip include return rewrite upstream""".split(),
    "dockerfile": """FROM RUN CMD COPY ADD WORKDIR ENV EXPOSE ENTRYPOINT USER ARG LABEL
        HEALTHCHECK VOLUME SHELL AS""".split(),
}
KEYWORDS["tsx"] = KEYWORDS["ts"]
KEYWORDS["javascript"] = KEYWORDS["ts"]
KEYWORDS["js"] = KEYWORDS["ts"]
KEYWORDS["powershell"] = KEYWORDS["bash"]
KEYWORDS["ini"] = KEYWORDS["yaml"]
KEYWORDS["toml"] = KEYWORDS["yaml"]
KEYWORDS["json"] = KEYWORDS["yaml"]

COMMENT_PREFIX = {
    "python": "#", "bash": "#", "yaml": "#", "nginx": "#", "dockerfile": "#",
    "ini": "#", "toml": "#", "powershell": "#", "sql": "--",
    "ts": "//", "tsx": "//", "javascript": "//", "js": "//",
}

TOKEN_RE = re.compile(r"""("[^"\n]*"|'[^'\n]*'|\b\d[\w.]*\b|\b\w+\b|\s+|.)""")


def highlight(line: str, lang: str) -> list[tuple[str, tuple[float, float, float]]]:
    """Split one code line into coloured spans."""
    line = sanitize(line)
    if not line.strip():
        return [(line, CODE_INK)]

    prefix = COMMENT_PREFIX.get(lang)
    if prefix:
        stripped = line.lstrip()
        if stripped.startswith(prefix):
            return [(line, SYN["comment"])]

    if lang not in KEYWORDS:
        return [(line, CODE_INK)]

    keywords = set(KEYWORDS[lang])
    upper = {k.upper() for k in keywords}
    spans: list[tuple[str, tuple[float, float, float]]] = []
    for token in TOKEN_RE.findall(line):
        if not token:
            continue
        if token[0] in "\"'" and len(token) > 1 and token[-1] == token[0]:
            colour = SYN["string"]
        elif token.isspace():
            colour = CODE_INK
        elif token[0].isdigit():
            colour = SYN["number"]
        elif token in keywords or (lang == "sql" and token.upper() in upper):
            colour = SYN["keyword"]
        elif token in {"await", "async", "self"}:
            colour = SYN["builtin"]
        else:
            colour = CODE_INK
        if spans and spans[-1][1] == colour:
            spans[-1] = (spans[-1][0] + token, colour)
        else:
            spans.append((token, colour))
    return spans


# --- Drawing primitives --------------------------------------------------


def esc(s: str) -> str:
    return s.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


class Canvas:
    """Accumulates content-stream operators for one page."""

    def __init__(self) -> None:
        self.ops: list[str] = []

    def text(self, x: float, y: float, s: str, style: str, size: float,
             colour: tuple[float, float, float]) -> None:
        if not s:
            return
        r, g, b = colour
        self.ops.append(
            f"BT /{FONT_KEY[style]} {size:.2f} Tf {r:.3f} {g:.3f} {b:.3f} rg "
            f"1 0 0 1 {x:.2f} {y:.2f} Tm ({esc(s)}) Tj ET"
        )

    def rect(self, x: float, y: float, w: float, h: float,
             colour: tuple[float, float, float]) -> None:
        r, g, b = colour
        self.ops.append(f"{r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f")

    def line(self, x1: float, y1: float, x2: float, y2: float,
             colour: tuple[float, float, float], width: float = 0.6) -> None:
        r, g, b = colour
        self.ops.append(
            f"{r:.3f} {g:.3f} {b:.3f} RG {width:.2f} w "
            f"{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S"
        )

    def stream(self) -> bytes:
        return "\n".join(self.ops).encode("latin-1", "replace")


# --- Layout --------------------------------------------------------------


class Layout:
    def __init__(self, title: str, subtitle: str, start_page_number: int = 1) -> None:
        self.title = title
        self.subtitle = subtitle
        self.pages: list[Canvas] = []
        self.page_labels: list[int | None] = []
        self.canvas = Canvas()
        self.y = TOP_Y
        self.page_no = start_page_number
        self.headings: list[tuple[int, str, int]] = []
        self.running = ""

    # -- page handling ----------------------------------------------------

    def new_page(self, numbered: bool = True) -> None:
        if self.canvas.ops:
            self.finish_page()
        self.canvas = Canvas()
        self.y = TOP_Y
        self.numbered = numbered

    def finish_page(self) -> None:
        self.draw_furniture()
        self.pages.append(self.canvas)
        self.page_labels.append(self.page_no)
        self.page_no += 1
        self.canvas = Canvas()
        self.y = TOP_Y

    def draw_furniture(self) -> None:
        self.canvas.line(MARGIN_X, BOTTOM_Y - 14, PAGE_W - MARGIN_X, BOTTOM_Y - 14, RULE, 0.5)
        label = str(self.page_no)
        w = text_width(label, "regular", 8.4)
        self.canvas.text(PAGE_W - MARGIN_X - w, BOTTOM_Y - 26, label, "regular", 8.4, MUTED)
        if self.running:
            run = self.running
            while text_width(run, "regular", 8.0) > CONTENT_W - 40:
                run = run[:-2]
            self.canvas.text(MARGIN_X, BOTTOM_Y - 26, run, "regular", 8.0, MUTED)

    def ensure(self, needed: float) -> None:
        if self.y - needed < BOTTOM_Y:
            self.finish_page()

    # -- block rendering --------------------------------------------------

    def heading(self, level: int, text: str) -> None:
        size = H_SIZES[level]
        lead = H_LEAD[level]
        clean = sanitize(text)
        if level <= 2:
            # Keep a heading with at least three lines of what follows.
            self.ensure(H_SPACE_BEFORE[level] + lead + 3 * BODY_LEAD)
        else:
            self.ensure(H_SPACE_BEFORE[level] + lead + 2 * BODY_LEAD)

        if level == 2 and self.y < TOP_Y - 1:
            self.finish_page()

        self.y -= H_SPACE_BEFORE[level]
        self.headings.append((level, clean, self.page_no))
        if level <= 2:
            self.running = clean

        for line in wrap_runs([(clean, "bold")], size, CONTENT_W):
            x = MARGIN_X
            for word, _ in line:
                self.canvas.text(x, self.y - size, word, "bold", size, HEADING_INK)
                x += text_width(word, "bold", size)
            self.y -= lead
        if level <= 2:
            self.canvas.line(MARGIN_X, self.y + 4, PAGE_W - MARGIN_X, self.y + 4, RULE, 0.8)
            self.y -= 4
        self.y -= H_SPACE_AFTER[level]

    def paragraph(self, text: str, indent: float = 0.0, bullet: str = "") -> None:
        runs = inline_runs(text)
        width = CONTENT_W - indent
        lines = wrap_runs(runs, BODY_SIZE, width)
        for index, line in enumerate(lines):
            self.ensure(BODY_LEAD)
            x = MARGIN_X + indent
            if index == 0 and bullet:
                self.canvas.text(
                    MARGIN_X + indent - 13, self.y - BODY_SIZE, bullet,
                    "regular", BODY_SIZE, ACCENT,
                )
            for word, style in line:
                colour = CODE_INK if style == "mono" else INK
                size = BODY_SIZE - 0.4 if style == "mono" else BODY_SIZE
                self.canvas.text(x, self.y - BODY_SIZE, word, style, size, colour)
                x += text_width(word, style, size)
            self.y -= BODY_LEAD
        self.y -= 3.0

    def bullets(self, items: list[str], ordered: bool = False) -> None:
        for index, item in enumerate(items, 1):
            marker = f"{index}." if ordered else "-"
            self.paragraph(item, indent=16.0, bullet=marker)
        self.y -= 2.0

    def code(self, lines: list[str], lang: str) -> None:
        cleaned = [ln.rstrip() for ln in lines]
        while cleaned and not cleaned[0].strip():
            cleaned.pop(0)
        while cleaned and not cleaned[-1].strip():
            cleaned.pop()
        if not cleaned:
            return

        # Wrap over-long code lines at the column edge rather than clipping.
        avail = CONTENT_W - 16
        max_chars = max(20, int(avail / (CODE_SIZE * 0.600)))
        flowed: list[str] = []
        for ln in cleaned:
            if len(ln) <= max_chars:
                flowed.append(ln)
                continue
            pad = len(ln) - len(ln.lstrip())
            indent = " " * min(pad + 2, max_chars - 10)
            flowed.append(ln[:max_chars])
            rest = ln[max_chars:]
            while rest:
                flowed.append(indent + rest[: max_chars - len(indent)])
                rest = rest[max_chars - len(indent):]

        self.y -= 3.0
        index = 0
        while index < len(flowed):
            self.ensure(CODE_LEAD + 10)
            room = int((self.y - BOTTOM_Y - 10) // CODE_LEAD)
            if room < 1:
                self.finish_page()
                continue
            chunk = flowed[index: index + room]
            height = len(chunk) * CODE_LEAD + 9
            self.canvas.rect(MARGIN_X - 4, self.y - height + 4, CONTENT_W + 8, height, CODE_BG)
            self.canvas.rect(MARGIN_X - 4, self.y - height + 4, 2.0, height, (0.78, 0.82, 0.88))
            self.y -= 6
            for ln in chunk:
                x = MARGIN_X + 6
                for span, colour in highlight(ln, lang):
                    self.canvas.text(x, self.y - CODE_SIZE, span, "mono", CODE_SIZE, colour)
                    x += text_width(span, "mono", CODE_SIZE)
                self.y -= CODE_LEAD
            self.y -= 3
            index += room
        self.y -= 5.0

    def table(self, rows: list[list[str]]) -> None:
        if not rows:
            return
        columns = max(len(r) for r in rows)
        rows = [r + [""] * (columns - len(r)) for r in rows]

        # Width proportional to the longest cell, with a floor per column.
        raw = []
        for c in range(columns):
            longest = max(text_width(sanitize(re.sub(r"[*`]", "", r[c])), "regular", TABLE_SIZE)
                          for r in rows)
            raw.append(max(longest, 28.0))
        total = sum(raw)
        widths = [max(34.0, w / total * CONTENT_W) for w in raw]
        scale = CONTENT_W / sum(widths)
        widths = [w * scale for w in widths]

        def row_height(cells: list[str], style_default: str) -> tuple[float, list[list[list[tuple[str, str]]]]]:
            laid: list[list[list[tuple[str, str]]]] = []
            tallest = 1
            for c, cell in enumerate(cells):
                runs = inline_runs(cell) or [("", style_default)]
                if style_default == "bold":
                    runs = [(t, "bold") for t, _ in runs]
                wrapped = wrap_runs(runs, TABLE_SIZE, widths[c] - 10)
                laid.append(wrapped)
                tallest = max(tallest, len(wrapped))
            return tallest * TABLE_LEAD + 6, laid

        self.y -= 4.0
        for index, cells in enumerate(rows):
            default = "bold" if index == 0 else "regular"
            height, laid = row_height(cells, default)
            self.ensure(height + 2)
            if index == 0:
                self.canvas.rect(MARGIN_X, self.y - height + 2, CONTENT_W, height, (0.94, 0.95, 0.97))
            top = self.y
            x = MARGIN_X
            for c, wrapped in enumerate(laid):
                yy = top - 4
                for line in wrapped:
                    cx = x + 5
                    for word, style in line:
                        colour = CODE_INK if style == "mono" else INK
                        size = TABLE_SIZE - 0.3 if style == "mono" else TABLE_SIZE
                        self.canvas.text(cx, yy - TABLE_SIZE, word, style, size, colour)
                        cx += text_width(word, style, size)
                    yy -= TABLE_LEAD
                x += widths[c]
            self.y -= height
            self.canvas.line(MARGIN_X, self.y + 2, PAGE_W - MARGIN_X, self.y + 2, RULE, 0.5)
        self.y -= 7.0

    def rule(self) -> None:
        self.ensure(12)
        self.canvas.line(MARGIN_X, self.y - 4, PAGE_W - MARGIN_X, self.y - 4, RULE, 0.6)
        self.y -= 12

    def render(self, blocks: list[Block]) -> None:
        for block in blocks:
            if block.kind == "heading":
                self.heading(block.level, block.text)
            elif block.kind == "para":
                self.paragraph(block.text)
            elif block.kind == "bullet":
                self.bullets(block.items, ordered=False)
            elif block.kind == "ordered":
                self.bullets(block.items, ordered=True)
            elif block.kind == "code":
                self.code(block.lines, block.lang)
            elif block.kind == "table":
                self.table(block.rows)
            elif block.kind == "rule":
                self.rule()
        if self.canvas.ops:
            self.finish_page()


# --- Front matter --------------------------------------------------------


def title_page(title: str, subtitle: str, facts: list[tuple[str, str]]) -> Canvas:
    c = Canvas()
    c.rect(0, PAGE_H - 232, PAGE_W, 232, (0.11, 0.17, 0.28))
    y = PAGE_H - 108
    for line in title.split("\n"):
        c.text(MARGIN_X, y, sanitize(line), "bold", 25.0, (1.0, 1.0, 1.0))
        y -= 31
    c.text(MARGIN_X, PAGE_H - 196, sanitize(subtitle), "regular", 11.4, (0.78, 0.84, 0.92))

    y = PAGE_H - 300
    c.text(MARGIN_X, y, "AT A GLANCE", "bold", 9.0, MUTED)
    y -= 20
    for key, value in facts:
        c.text(MARGIN_X, y, sanitize(key), "regular", 9.8, MUTED)
        c.text(MARGIN_X + 186, y, sanitize(value), "bold", 9.8, INK)
        y -= 16

    y -= 16
    c.line(MARGIN_X, y, PAGE_W - MARGIN_X, y, RULE, 0.8)
    y -= 22
    for line in [
        "This guide is generated from the repository it documents. Every file path,",
        "function name and code excerpt is quoted from the source tree, and every",
        "performance figure comes from scripts/loadtest.py rather than an estimate.",
    ]:
        c.text(MARGIN_X, y, sanitize(line), "regular", 9.6, INK)
        y -= 14
    return c


def toc_pages(entries: list[tuple[int, str, int]], start_number: int) -> list[Canvas]:
    pages: list[Canvas] = []
    c = Canvas()
    y = TOP_Y
    c.text(MARGIN_X, y - 18, "Contents", "bold", 18.0, HEADING_INK)
    y -= 42

    for level, text, page in entries:
        if level > 3:
            continue
        if y - 16 < BOTTOM_Y:
            pages.append(c)
            c = Canvas()
            y = TOP_Y
        indent = {1: 0.0, 2: 0.0, 3: 16.0}[level]
        style = "bold" if level <= 2 else "regular"
        size = 10.2 if level <= 2 else 9.4
        label = sanitize(text)
        num = str(page)
        num_w = text_width(num, "regular", size)
        avail = CONTENT_W - indent - num_w - 12
        while text_width(label, style, size) > avail and len(label) > 8:
            label = label[:-2]
        c.text(MARGIN_X + indent, y - size, label, style, size, INK)
        label_w = text_width(label, style, size)
        dot_start = MARGIN_X + indent + label_w + 4
        dot_end = PAGE_W - MARGIN_X - num_w - 4
        if dot_end > dot_start:
            dots = "." * max(0, int((dot_end - dot_start) / text_width(".", "regular", size)))
            c.text(dot_start, y - size, dots, "regular", size, RULE)
        c.text(PAGE_W - MARGIN_X - num_w, y - size, num, "regular", size, MUTED)
        y -= 15.5 if level <= 2 else 13.5
    pages.append(c)
    return pages


# --- PDF assembly --------------------------------------------------------


def build_pdf(pages: list[Canvas], outline: list[tuple[int, str, int]], path: Path,
              title: str) -> None:
    objects: list[bytes] = []

    def add(obj: bytes) -> int:
        objects.append(obj)
        return len(objects)

    font_ids = {}
    for key, base in (("F1", "Helvetica"), ("F2", "Helvetica-Bold"),
                      ("F3", "Helvetica-Oblique"), ("F4", "Courier")):
        font_ids[key] = add(
            f"<< /Type /Font /Subtype /Type1 /BaseFont /{base} "
            f"/Encoding /WinAnsiEncoding >>".encode("latin-1")
        )

    resources = "<< /Font << " + " ".join(
        f"/{k} {v} 0 R" for k, v in font_ids.items()
    ) + " >> >>"

    pages_id = add(b"PLACEHOLDER_PAGES")
    page_ids: list[int] = []
    for canvas in pages:
        raw = canvas.stream()
        packed = zlib.compress(raw, 9)
        content_id = add(
            b"<< /Length " + str(len(packed)).encode() + b" /Filter /FlateDecode >>\nstream\n"
            + packed + b"\nendstream"
        )
        page_ids.append(add(
            f"<< /Type /Page /Parent {pages_id} 0 R "
            f"/MediaBox [0 0 {PAGE_W:.2f} {PAGE_H:.2f}] "
            f"/Resources {resources} /Contents {content_id} 0 R >>".encode("latin-1")
        ))

    objects[pages_id - 1] = (
        f"<< /Type /Pages /Count {len(page_ids)} /Kids ["
        + " ".join(f"{pid} 0 R" for pid in page_ids)
        + "] >>"
    ).encode("latin-1")

    # Outline: one top-level entry per `##` heading.
    outline_id = add(b"PLACEHOLDER_OUTLINE")
    items = [(t, p) for lvl, t, p in outline if lvl == 2]
    item_ids = [add(b"PLACEHOLDER_ITEM") for _ in items]
    for index, ((text, page), oid) in enumerate(zip(items, item_ids)):
        target = page_ids[min(page - 1, len(page_ids) - 1)] if page >= 1 else page_ids[0]
        parts = [f"<< /Title ({esc(sanitize(text))}) /Parent {outline_id} 0 R"]
        if index > 0:
            parts.append(f"/Prev {item_ids[index - 1]} 0 R")
        if index < len(items) - 1:
            parts.append(f"/Next {item_ids[index + 1]} 0 R")
        parts.append(f"/Dest [{target} 0 R /XYZ 0 {PAGE_H:.2f} null] >>")
        objects[oid - 1] = " ".join(parts).encode("latin-1")

    if item_ids:
        objects[outline_id - 1] = (
            f"<< /Type /Outlines /Count {len(item_ids)} "
            f"/First {item_ids[0]} 0 R /Last {item_ids[-1]} 0 R >>"
        ).encode("latin-1")
    else:
        objects[outline_id - 1] = b"<< /Type /Outlines /Count 0 >>"

    info_id = add(
        f"<< /Title ({esc(sanitize(title))}) /Creator (build_guide_pdf.py) >>".encode("latin-1")
    )
    catalog_id = add(
        f"<< /Type /Catalog /Pages {pages_id} 0 R /Outlines {outline_id} 0 R "
        f"/PageMode /UseOutlines >>".encode("latin-1")
    )

    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode()
        out += obj
        out += b"\nendobj\n"

    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R "
        f"/Info {info_id} 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode()

    path.write_bytes(bytes(out))


# --- Entry point ---------------------------------------------------------


def main() -> int:
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/project-guide.md")
    dst = Path(sys.argv[2] if len(sys.argv) > 2 else "docs/project-guide.pdf")
    markdown = src.read_text(encoding="utf-8")
    blocks = parse_markdown(markdown)

    title = "Campus Deadline\nReminder System"
    subtitle = "Project study guide: architecture, stack, code and interview preparation"
    facts = [
        ("Repository", "aryanmnit/Campus-Deadline-Reminder"),
        ("Live deployment", "campus-deadlines.duckdns.org"),
        ("Stack", "React, TypeScript, FastAPI, PostgreSQL"),
        ("Endpoints / tables", "17 / 7"),
        ("Backend tests", "331 across 33 files"),
        ("Frontend tests", "55"),
        ("Hypothesis properties", "20"),
        ("Load test", "10,000 reminders, 0 lost, 0 duplicated"),
    ]

    # Two passes: the table of contents changes the body's page numbers, so
    # lay the body out, measure the contents, then lay it out again offset by
    # however many pages the contents occupies.
    toc_len = 2
    for _ in range(4):
        body = Layout(title, subtitle, start_page_number=1 + 1 + toc_len)
        body.render(blocks)
        measured = len(toc_pages(body.headings, 2))
        if measured == toc_len:
            break
        toc_len = measured

    front = [title_page(title, subtitle, facts)]
    contents = toc_pages(body.headings, 2)
    for index, canvas in enumerate(contents):
        label = str(index + 2)
        w = text_width(label, "regular", 8.4)
        canvas.line(MARGIN_X, BOTTOM_Y - 14, PAGE_W - MARGIN_X, BOTTOM_Y - 14, RULE, 0.5)
        canvas.text(PAGE_W - MARGIN_X - w, BOTTOM_Y - 26, label, "regular", 8.4, MUTED)

    pages = front + contents + body.pages
    build_pdf(pages, body.headings, dst, "Campus Deadline Reminder System study guide")

    print(f"markdown : {src}  ({len(markdown.splitlines())} lines)")
    print(f"pdf      : {dst}  ({len(pages)} pages, {dst.stat().st_size / 1024:.0f} KiB)")
    print(f"contents : {len(contents)} page(s), {len(body.headings)} headings")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
