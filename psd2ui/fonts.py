"""Map PSD PostScript font names to CSS family/weight/style and font files.

Sources, most authoritative first:
  1. a React project's @font-face declarations (src/styles/**/*font*.scss): the family/weight the
     generated SCSS must use, resolved to files under public/ -> PostScript name via fontTools
  2. a fonts directory (every .ttf/.otf/.woff/.woff2): family/weight from the font's own name table
Fonts not found fall back to a guess from the PostScript name and are reported as missing.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont

from . import psd as P

FONT_EXT = {".ttf", ".otf", ".woff", ".woff2"}


@lru_cache(maxsize=32)
def _font(path: str):
    f = TTFont(path, fontNumber=0)
    upm = f["head"].unitsPerEm
    os2, hhea = f["OS/2"], f["hhea"]
    if os2.fsSelection & (1 << 7):  # USE_TYPO_METRICS: browsers take the typo metrics
        asc, desc = os2.sTypoAscender, -os2.sTypoDescender
    else:                           # Chrome on macOS uses hhea otherwise
        asc, desc = hhea.ascent, -hhea.descent
    return f, f.getGlyphSet(), f.getBestCmap(), upm, asc, desc


def runs_metrics(runs: list[tuple[str, str, float, float]]) -> dict | None:
    """Ink/line metrics of one line made of styled runs [(font file, text, size px, letter-spacing px)], in px.
    ascent: tallest content-area ascent (top of a DOM text range sits that far above the baseline);
    adm: max(ascent - descent) over the runs (decides where the baseline sits in a CSS line box:
    baseline = line top + (line-height + adm) / 2); ink_top/ink_bottom: highest/lowest ink vs the baseline;
    ink_left/ink_right: ink extent from the line start; advance: CSS width (letter-spacing after every character).
    None when a character has no glyph or a font cannot be read. Kerning is ignored (1-2 px per pair)."""
    x, l, r, top, bottom, ascent, adm = 0.0, None, None, None, None, 0.0, None
    for path, text, size, ls in runs:
        try:
            f, gs, cmap, upm, asc, desc = _font(path)
        except Exception:
            return None
        s = size / upm
        ascent = max(ascent, asc * s)
        adm = (asc - desc) * s if adm is None else max(adm, (asc - desc) * s)
        for ch in unicodedata.normalize("NFC", text):
            codes = [ord(ch)] if ord(ch) in cmap else [ord(c) for c in unicodedata.normalize("NFD", ch)]
            for code in codes:
                g = cmap.get(code)
                if g is None:
                    return None
                pen = BoundsPen(gs)
                gs[g].draw(pen)
                if pen.bounds:
                    x0, y0, x1, y1 = pen.bounds
                    l = x + x0 * s if l is None else min(l, x + x0 * s)
                    r = x + x1 * s if r is None else max(r, x + x1 * s)
                    top = y1 * s if top is None else max(top, y1 * s)
                    bottom = y0 * s if bottom is None else min(bottom, y0 * s)
                adv = f["hmtx"][g][0] * s
                if adv or not unicodedata.combining(chr(code)):
                    x += adv + ls
    if l is None:
        return None
    return {"ascent": ascent, "adm": adm, "ink_left": l, "ink_right": r, "ink_top": top, "ink_bottom": bottom,
            "advance": x}


def line_metrics(path: str, line: str, size: float, letter_spacing: float = 0.0) -> dict | None:
    """runs_metrics for a line in a single style."""
    return runs_metrics([(path, line, size, letter_spacing)])


def _names(path: Path) -> dict | None:
    try:
        f = TTFont(str(path), lazy=True, fontNumber=0)
    except Exception:
        return None
    name = f["name"]

    def get(i):
        rec = name.getName(i, 3, 1) or name.getName(i, 1, 0)
        return str(rec) if rec else None

    ps = get(6)
    family = get(16) or get(1)
    sub = (get(17) or get(2) or "").lower()
    weight = f["OS/2"].usWeightClass if "OS/2" in f else 400
    italic = "italic" in sub or "oblique" in sub
    if ps is None:
        return None
    return {"postscript": ps, "family": family, "weight": int(weight), "italic": italic, "file": str(path)}


def scan_dir(d: Path) -> dict[str, dict]:
    out = {}
    for p in sorted(d.rglob("*")):
        if p.suffix.lower() in FONT_EXT:
            n = _names(p)
            if n:
                out[n["postscript"]] = n
    return out


FACE = re.compile(r"@font-face\s*{(.*?)}", re.S)


def scan_project(project: Path) -> dict[str, dict]:
    """PostScript name -> {family, weight, italic, file} from the project's @font-face rules."""
    out = {}
    for scss in project.glob("src/styles/**/*.scss"):
        if "font" not in scss.name.lower():
            continue
        for body in FACE.findall(scss.read_text(encoding="utf-8", errors="ignore")):
            fam = re.search(r"font-family:\s*['\"]?([^;'\"]+)", body)
            src = re.search(r"url\(\s*['\"]?([^'\")]+)", body)
            wt = re.search(r"font-weight:\s*([\w]+)", body)
            st = re.search(r"font-style:\s*(\w+)", body)
            if not fam or not src:
                continue
            rel = re.sub(r"#\{[^}]*\}", "", src.group(1)).lstrip("/")
            cands = [project / "public" / rel, project / rel]
            file = next((c for c in cands if c.exists()), None)
            if file is None:
                hits = list((project / "public").rglob(Path(rel).name))
                file = hits[0] if hits else None
            if file is None:
                continue
            n = _names(file)
            if not n:
                continue
            w = wt.group(1) if wt else "400"
            weight = {"normal": 400, "bold": 700}.get(w, int(w) if w.isdigit() else 400)
            out[n["postscript"]] = {"postscript": n["postscript"], "family": fam.group(1).strip(), "weight": weight,
                                    "italic": bool(st and st.group(1) == "italic"), "file": str(file)}
    return out


def resolve(project: Path | None, fonts_dir: Path | None) -> dict[str, dict]:
    table: dict[str, dict] = {}
    if fonts_dir:
        table.update(scan_dir(fonts_dir))
    if project:
        if (project / "public" / "fonts").is_dir() and not fonts_dir:
            table.update(scan_dir(project / "public" / "fonts"))
        table.update(scan_project(project))
    return table


def lookup(table: dict[str, dict], postscript: str) -> tuple[dict, bool]:
    """-> (face, found). Case/space-insensitive match on the PostScript name."""
    if postscript in table:
        return table[postscript], True
    k = postscript.replace(" ", "").lower()
    for ps, face in table.items():
        if ps.replace(" ", "").lower() == k:
            return face, True
    g = P.font_guess(postscript)
    return {"postscript": postscript, "family": g["family"], "weight": g["weight"], "italic": g["italic"],
            "file": None}, False


def font_face_css(faces: list[dict]) -> str:
    seen, out = set(), []
    for f in faces:
        if not f.get("file") or f["file"] in seen:
            continue
        seen.add(f["file"])
        out.append(f"@font-face {{ font-family: \"{f['family']}\"; src: url(\"{Path(f['file']).resolve().as_uri()}\"); "
                   f"font-weight: {f['weight']}; font-style: {'italic' if f['italic'] else 'normal'}; }}")
    return "\n".join(out) + "\n"
