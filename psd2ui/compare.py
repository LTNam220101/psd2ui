"""Stage 4 — verify: capture a page and compare it with the PSD reference.

Checks:
  - pixel diff (overall %, heatmap, per-element/per-layer scores, crops of the worst ones)
  - text: for every PSD text, the matching DOM text (by data-psd id, else by content): font size,
    colour, font family and position against the PSD glyph box
Targets come from a unit manifest (layout preview) or from spec.json (a real React page).
Uses the installed Google Chrome through Playwright (no browser download needed).
"""

from __future__ import annotations

import io
import json
import re
import unicodedata
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

FREEZE_JS = """() => {
  for (const a of document.getAnimations()) {
    const end = a.effect && a.effect.getComputedTiming().endTime;
    if (end === Infinity) { a.pause(); a.currentTime = 0; } else { try { a.finish(); } catch (e) {} }
  }
}"""

TEXTS_JS = """(sel) => {
  const root = (sel && document.querySelector(sel)) || document.body;
  const o = root.getBoundingClientRect();
  const out = [];
  const depth = (el) => { let d = 0; while (el) { d++; el = el.parentElement; } return d; };
  for (const el of [root, ...root.querySelectorAll('*')]) {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || +cs.opacity === 0) continue;
    const text = el.innerText;
    if (!text || !text.trim() || (text.length > 5000 && !el.hasAttribute('data-psd'))) continue;
    const r = document.createRange(); r.selectNodeContents(el);
    const b = r.getBoundingClientRect();
    if (!b.width || !b.height) continue;
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let n, se = el; while ((n = w.nextNode())) { if (n.textContent.trim()) { se = n.parentElement; break; } }
    const s = getComputedStyle(se);
    out.push({ text, psd: el.getAttribute('data-psd'), x: b.left - o.left, y: b.top - o.top, w: b.width, h: b.height,
      depth: depth(el), fontSize: parseFloat(s.fontSize), fontFamily: s.fontFamily, fontWeight: s.fontWeight,
      color: s.color, fill: s.webkitTextFillColor, clip: s.webkitBackgroundClip || s.backgroundClip });
  }
  return out;
}"""

IMAGES_JS = """(sel) => {
  const root = (sel && document.querySelector(sel)) || document.body;
  const o = root.getBoundingClientRect();
  const out = [];
  const base = (u) => decodeURIComponent(u.split(/[?#]/)[0].split('/').pop());
  for (const el of [root, ...root.querySelectorAll('*')]) {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const files = [];
    if (el.tagName === 'IMG' && el.currentSrc) files.push(base(el.currentSrc));
    for (const m of cs.backgroundImage.matchAll(/url\\(["']?([^"')]+)["']?\\)/g)) files.push(base(m[1]));
    if (!files.length) continue;
    const b = el.getBoundingClientRect();
    const cls = typeof el.className === 'string' ? el.className.split(/\\s+/)[0] : '';
    for (const f of files) out.push({ file: f, cls, x: b.left - o.left, y: b.top - o.top, w: b.width, h: b.height });
  }
  return out;
}"""


def key(s: str) -> str:
    return "".join(unicodedata.normalize("NFC", s).split()).upper()


def css_hex(c: str | None) -> str | None:
    if not c or not c.startswith("rgb"):
        return None
    v = [float(x) for x in re.findall(r"[\d.]+", c)]
    if len(v) >= 4 and v[3] == 0:
        return None
    return "#%02x%02x%02x" % tuple(round(x) for x in v[:3])


def hex_dist(a: str, b: str) -> float:
    pa = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    pb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return max(abs(x - y) for x, y in zip(pa, pb))


# ---------- targets: what the page is checked against

def targets_from_spec(spec: dict, ref_path: Path) -> tuple[list[dict], list[dict]] | None:
    screen = None
    for s in spec["screens"]:
        if Path(s["reference"]).resolve() == ref_path.resolve() or s["slug"] == ref_path.parent.name:
            screen = s
    if screen is None and len(spec["screens"]) == 1:
        screen = spec["screens"][0]
    if screen is None:
        return None
    texts, regions = [], []

    def walk(nodes, depth, parent_vis):
        for n in nodes:
            vis = parent_vis and n["visible"]
            if vis and "x" in n:
                box = [n["x"], n["y"], n["w"], n["h"]]
                t = n.get("text")
                if t:
                    texts.append({"psd": n["id"], "content": t["content"], "box": box, "size": t["main"]["size"],
                                  "color": None if t.get("gradient") else t["effective_color"],
                                  "family": t["main"]["family"], "align": t["align"]})
                if depth <= 2 and not n.get("adjustment"):
                    regions.append({"id": f"#{n['id']}", "name": n["name"], "box": box})
            walk(n.get("children", []), depth + 1, vis)
    walk(screen["layers"], 0, True)
    return texts, regions


def targets_from_manifest(manifest: dict, font_table: dict | None = None) -> tuple[list[dict], list[dict]]:
    """font_table (fonts.resolve): compare against the family actually used (project @font-face), not the PSD guess."""
    from . import fonts
    texts, regions = [], []

    def walk(nodes):
        for n in nodes:
            if n.get("box") and n["type"] != "background":
                r = {"id": n.get("id") or f"#{n['psd']}", "name": n.get("name", n["type"]), "box": n["box"]}
                if n["type"] == "text":
                    r["psd"] = n["psd"]  # lets reports drop texts whose ink box already checks out
                if n["type"] in ("image", "svg") and n.get("file") and not n.get("error"):
                    r["file"] = Path(n["file"]).name  # checked against the DOM element that shows this file
                regions.append(r)
            if n["type"] == "text":
                c = n["css"]
                t = {"psd": n["psd"], "content": n["content"], "box": n["box"],
                     "size": float(c["font-size"].rstrip("px")),
                     "color": None if c.get("color") == "transparent" else c.get("color"),
                     "family": (fonts.lookup(font_table, n["font_postscript"])[0]["family"] if font_table
                                else c.get("font-family", "")),
                     "align": c.get("text-align", "left")}
                if font_table:  # lets the check compare ink with ink instead of line-box centre with ink centre
                    from . import draft
                    t["metrics"] = draft.ink_metrics(n, font_table, strut=False)
                    t["multiline"] = sum(1 for ln in n["content"].split("\n") if ln.strip()) > 1
                if n.get("runs"):  # mixed sizes in one layer ('X' 32 px + '50' 51 px): any run size is right
                    t["sizes"] = sorted({round(float(r["size"]), 2) for r in n["runs"]})
                    t["colors"] = sorted({r["color"] for r in n["runs"] if r.get("color")})
                texts.append(t)
            walk(n.get("children", []))
    walk(manifest["tree"])
    return texts, regions


# ---------- capture

MOTION_JS = """(kinds) => [...document.querySelectorAll('[data-anim]')].map(el => {
  const cs = getComputedStyle(el), after = getComputedStyle(el, '::after');
  const list = (s) => s.split(',').map(x => x.trim()).filter(x => x && x !== 'none');
  const names = list(cs.animationName), afterNames = list(after.animationName);
  const dur = Math.max(0, ...cs.transitionDuration.split(',').map(parseFloat));
  const presets = el.getAttribute('data-anim').split(/\\s+/).filter(Boolean);
  const problems = [];
  for (const p of presets) {
    const k = kinds[p];
    if (!k) { problems.push(`unknown preset ${p}`); continue; }
    if (p === 'shine') { if (!afterNames.includes('shine')) problems.push('shine: ::after has no shine animation'); continue; }
    if (k === 'hover') { if (!(dur > 0)) problems.push(`${p}: no transition`); continue; }
    if (!names.includes(p)) problems.push(`${p}: animation-name is "${cs.animationName}"`);
  }
  return { anim: presets.join(' '), cls: String(el.className), problems };
})"""


def _launch(p):
    try:
        return p.chromium.launch(channel="chrome", headless=True)
    except Exception:
        return p.chromium.launch(headless=True)  # needs `playwright install chromium`


def _load(page, url: str) -> None:
    page.goto(url, wait_until="load", timeout=60000)
    try:  # dev servers keep sockets open (HMR): networkidle may never come
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    page.evaluate("document.fonts.ready.then(() => true)")


def capture(url: str, size: tuple[int, int], selector: str | None, clicks, wait: int, freeze: bool):
    from playwright.sync_api import sync_playwright

    from . import motion

    notes = []
    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page(viewport={"width": size[0], "height": size[1]}, device_scale_factor=1)
        _load(page, url)
        for sel in clicks or []:
            page.click(sel)
            page.wait_for_timeout(300)
        page.wait_for_timeout(wait)
        anims = page.evaluate(MOTION_JS, {k: v[0] for k, v in motion.PRESETS.items()})
        if freeze:
            page.evaluate(FREEZE_JS)
            page.wait_for_timeout(100)
        sel = selector
        if sel is None:
            for cand in ("#main-body", ".stage"):
                if page.query_selector(cand):
                    sel = cand
                    break
        anim = "disabled" if freeze else "allow"
        png = page.locator(sel).first.screenshot(animations=anim) if sel else page.screenshot(animations=anim)
        texts = page.evaluate(TEXTS_JS, sel)
        images = page.evaluate(IMAGES_JS, sel)
        broken = page.evaluate("() => [...document.images].filter(i => i.src && i.complete && !i.naturalWidth).map(i => i.src)")
        broken += page.evaluate("""() => performance.getEntriesByType('resource')
            .filter(e => e.initiatorType === 'css' && e.responseStatus >= 400).map(e => e.name)""")
        failed_fonts = page.evaluate("() => [...document.fonts].filter(f => f.status === 'error').map(f => f.family)")
        browser.close()
    shot = Image.open(io.BytesIO(png)).convert("RGB")
    if broken:
        notes.append("missing images: " + ", ".join(sorted(set(broken))[:20]))
    if failed_fonts:
        notes.append("fonts failed to load: " + ", ".join(sorted(set(failed_fonts))))
    if sel:
        notes.append(f"captured element {sel}")
    return shot, texts, images, notes, anims


DEFAULT_VIEWPORTS = [(1366, 768), (2560, 1080), (2340, 1080), (1024, 768)]  # laptop, 21:9, phone landscape, 4:3


def parse_viewports(spec: str) -> list[tuple[int, int]]:
    """'default' or '1366x768,2560x1080' -> [(w, h), …]."""
    if spec.strip() == "default":
        return list(DEFAULT_VIEWPORTS)
    out = []
    for part in spec.split(","):
        m = re.fullmatch(r"\s*(\d+)\s*[x×]\s*(\d+)\s*", part)
        if not m:
            raise ValueError(f"viewport {part!r}: expected WxH, e.g. 1366x768")
        out.append((int(m.group(1)), int(m.group(2))))
    return out


def capture_viewports(url: str, viewports, selector: str | None, clicks, wait: int, freeze: bool) -> list[dict]:
    """The page loaded fresh at each viewport (px2res switches vh/vw by media query): stage screenshot, the whole
    viewport (for the bands around the stage), DOM texts/images, the stage rect and the scroll size."""
    from playwright.sync_api import sync_playwright

    out = []
    with sync_playwright() as p:
        browser = _launch(p)
        for vw, vh in viewports:
            page = browser.new_page(viewport={"width": vw, "height": vh}, device_scale_factor=1)
            _load(page, url)
            for sel in clicks or []:
                page.click(sel)
                page.wait_for_timeout(300)
            page.wait_for_timeout(wait)
            if freeze:
                page.evaluate(FREEZE_JS)
                page.wait_for_timeout(100)
            sel = selector or next((c for c in ("#main-body", ".stage") if page.query_selector(c)), None)
            anim = "disabled" if freeze else "allow"
            rect = page.evaluate("(s) => { const r = (s && document.querySelector(s) || document.body)"
                                 ".getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }", sel)
            scroll = page.evaluate("() => { const e = document.scrollingElement || document.documentElement;"
                                   " return [e.scrollWidth, e.scrollHeight]; }")
            full = Image.open(io.BytesIO(page.screenshot(animations=anim))).convert("RGB")
            stage = (Image.open(io.BytesIO(page.locator(sel).first.screenshot(animations=anim))).convert("RGB")
                     if sel else full)
            out.append({"viewport": (vw, vh), "selector": sel, "rect": rect, "scroll": scroll, "full": full,
                        "stage": stage, "texts": page.evaluate(TEXTS_JS, sel), "images": page.evaluate(IMAGES_JS, sel)})
            page.close()
        browser.close()
    return out


def _scaled(entries: list[dict], s: float) -> list[dict]:
    """DOM measurements at a scaled stage -> stage px, so the PSD checks apply unchanged."""
    out = []
    for d in entries:
        e = dict(d)
        for k in ("x", "y", "w", "h"):
            e[k] = d[k] / s
        if "fontSize" in d:
            e["fontSize"] = d["fontSize"] / s
        out.append(e)
    return out


def bands_flat(full: Image.Image, rect) -> str | None:
    """Colour (#rrggbb) when the screen area around the stage is one flat colour (event background not covering
    the viewport), else None. Bands thinner than 4px are rounding, not letterbox."""
    W, H = full.size
    x, y, w, h = (round(v) for v in rect)
    a = np.asarray(full).astype(np.int16)
    parts = [a[:, :max(0, x)], a[:, min(W, x + w):], a[:max(0, y), :], a[min(H, y + h):, :]]
    parts = [p.reshape(-1, 3) for p in parts if p.size and min(p.shape[:2]) >= 4]
    if not parts:
        return None
    px = np.concatenate(parts)
    if float(px.std(axis=0).max()) < 3.0:
        return "#%02x%02x%02x" % tuple(int(v) for v in px.mean(axis=0))
    return None


def viewport_check(ref: Image.Image, base_texts: list[dict], base_images: list[dict], targets, caps: list[dict],
                   out: Path, *,
                   threshold: int, tol: float, cover: bool = True) -> list[dict]:
    """Per viewport: stage scale, pixel mismatch vs the PSD, text/image checks in stage px, texts that wrap
    differently than at 1920x1080, page scrolling, stage cut off, and the bands around the stage."""
    t_texts, t_regions = targets if targets else ([], [])
    base_h = {r["psd"]: r.get("dom_h") for r in base_texts if r.get("dom_h")}
    rows = []
    for c in caps:
        vw, vh = c["viewport"]
        x, y, w, h = c["rect"]
        s = w / ref.width if ref.width else 1.0
        tag = f"{vw}x{vh}"
        d = out / "viewports" / tag
        d.mkdir(parents=True, exist_ok=True)
        shot = c["stage"].resize(ref.size, Image.LANCZOS) if c["stage"].size != ref.size else c["stage"]
        mism = np.abs(np.asarray(ref).astype(np.int16) - np.asarray(shot).astype(np.int16)).max(axis=2) > threshold
        half = (ref.width // 2, ref.height // 2)
        comp = Image.new("RGB", (half[0], half[1] * 2), "black")
        comp.paste(ref.resize(half, Image.LANCZOS), (0, 0))
        comp.paste(shot.resize(half, Image.LANCZOS), (0, half[1]))
        comp.save(d / "compare.png")
        c["full"].save(d / "screen.png")
        issues, notes = [], []
        if abs(h / ref.height - s) > 0.01:
            issues.append(f"stage not scaled uniformly ({w:.0f}x{h:.0f})")
        if x < -1 or y < -1 or x + w > vw + 1 or y + h > vh + 1:
            issues.append(f"stage cut off (at {x:.0f},{y:.0f} size {w:.0f}x{h:.0f})")
        if c["scroll"][0] > vw + 1 or c["scroll"][1] > vh + 1:
            issues.append(f"page scrolls ({c['scroll'][0]}x{c['scroll'][1]})")
        flat = bands_flat(c["full"], c["rect"])
        if flat:
            (issues if cover else notes).append(f"bands around the stage are flat {flat}"
                                                + (": the event background does not cover the screen" if cover
                                                   else " (background fit)"))
        texts = text_check(t_texts, _scaled(c["texts"], s), tol) if t_texts else []
        images = image_check(t_regions, _scaled(c["images"], s)) if t_regions else []
        wraps = [t for t in texts if t.get("dom_h") and base_h.get(t["psd"])
                 and abs(t["dom_h"] - base_h[t["psd"]]) > 0.5 * t["psd_size"]]
        for t in wraps:
            t["issues"].append(f"wraps differently than at 1920x1080 (height {base_h[t['psd']]:.0f} -> {t['dom_h']:.0f})")
        base_ok = {r["psd"] for r in base_texts if not r["issues"]}
        base_ok_i = {r["id"] for r in base_images if not r["issues"]}
        hint = "fine at 1920x1080: a value that does not scale (px instead of px2res?)"
        for t in texts:
            if t["issues"] and t["psd"] in base_ok:
                t["issues"].append(hint)
        for r in images:
            if r["issues"] and r["id"] in base_ok_i:
                r["issues"].append(hint)
        rows.append({"viewport": tag, "scale": round(s, 3), "mismatch_pct": round(float(mism.mean() * 100), 2),
                     "issues": issues, "notes": notes, "texts": [t for t in texts if t["issues"]],
                     "images": [r for r in images if r["issues"]], "n_texts": len(texts), "n_images": len(images)})
    return rows


def record_motion(url: str, size: tuple[int, int], dest: Path, seconds: float = 4.0, fps: int = 8) -> Path:
    """Animated GIF (half size) of the page playing, plus a 6-frame contact sheet (dest .png) for quick review.
    Hovers the first hover-animated element halfway through."""
    from playwright.sync_api import sync_playwright

    frames = []
    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page(viewport={"width": size[0], "height": size[1]}, device_scale_factor=1)
        _load(page, url)  # warm the cache so the recording shows motion, not image loading
        page.reload(wait_until="commit")
        n = int(seconds * fps)
        for i in range(n):
            if i == n // 2:
                h = page.query_selector('[data-anim*="hover"], [data-anim*="press"]')
                if h:
                    h.hover()
            png = page.screenshot()
            frames.append(Image.open(io.BytesIO(png)).convert("RGB").resize((size[0] // 2, size[1] // 2)))
            page.wait_for_timeout(1000 / fps)
        browser.close()
    dest = dest.with_suffix(".gif")
    dest.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(dest, save_all=True, append_images=frames[1:], duration=int(1000 / fps), loop=0, optimize=True)
    pick = [frames[round(i * (len(frames) - 1) / 5)] for i in range(6)]
    tw, th = pick[0].width // 2, pick[0].height // 2
    sheet = Image.new("RGB", (tw * 3, th * 2), "black")
    for i, f in enumerate(pick):
        sheet.paste(f.resize((tw, th)), ((i % 3) * tw, (i // 3) * th))
    sheet.save(dest.with_suffix(".png"))
    return dest


def _nearest(targets: list[dict], cands_of, dist) -> dict[int, dict]:
    """One-to-one target index -> DOM entry, closest pairs first: repeated content ('500.000' in five rows, the
    same icon in a list) is paired with the copy at its own place instead of the first copy in the page."""
    pairs = sorted((dist(t, d), i, j) for i, t in enumerate(targets) for j, d in enumerate(cands_of(t)))
    got, used = {}, set()
    for _, i, j in pairs:
        d = cands_of(targets[i])[j]
        if i not in got and id(d) not in used:
            got[i] = d
            used.add(id(d))
    return got


def _centre_dist(box, d) -> float:
    """Centre distance plus size difference: a wrapper centred on its label (a bar around '500.000') must lose
    against the label itself."""
    x, y, w, h = box
    return (abs(d["x"] + d["w"] / 2 - (x + w / 2)) + abs(d["y"] + d["h"] / 2 - (y + h / 2))
            + 0.5 * (abs(d["w"] - w) + abs(d["h"] - h)))


def text_check(targets: list[dict], dom: list[dict], tol_px: float) -> list[dict]:
    by_psd = {d["psd"]: d for d in sorted(dom, key=lambda c: c["depth"]) if d.get("psd")}  # deepest wins
    partial: set[int] = set()
    cache: dict[int, list[dict]] = {}

    def cands_of(t):
        i = id(t)
        if i not in cache:
            k = key(t["content"])
            if str(t["psd"]) in by_psd:
                c = [by_psd[str(t["psd"])]]
            else:
                c = [d for d in dom if key(d["text"]) == k]
                if not c and k:
                    c = [d for d in dom if k in key(d["text"])]
                    if c:
                        partial.add(i)
                if c:  # an element and its wrappers report the same text: keep the innermost ones
                    deepest = {}
                    for d in c:
                        r = (round(d["x"]), round(d["y"]), round(d["w"]), round(d["h"]))
                        if r not in deepest or d["depth"] > deepest[r]["depth"]:
                            deepest[r] = d
                    c = list(deepest.values())
            cache[i] = c
        return cache[i]

    match = _nearest(targets, cands_of, lambda t, d: _centre_dist(t["box"], d) - 1e6 * (d.get("psd") == str(t["psd"])))
    rows = []
    for ti, t in enumerate(targets):
        row = {"psd": t["psd"], "text": t["content"].replace("\n", "⏎")[:40], "issues": []}
        d = match.get(ti)
        if d is None:
            row["issues"].append("NOT FOUND in page")
            rows.append(row)
            continue
        partial_hit = id(t) in partial
        size = t["size"]
        row["size"] = f"{d['fontSize']:.1f} / {size:.1f}"
        row["dom_h"], row["psd_size"] = round(d["h"], 1), size
        if all(abs(d["fontSize"] - s) > max(1.0, s * 0.03) for s in t.get("sizes") or [size]):
            row["issues"].append(f"font-size {d['fontSize']:.1f}px, PSD {size:.1f}px")
        got = css_hex(d["fill"]) or css_hex(d["color"])
        if (t["color"] and got and hex_dist(t["color"], got) > 24
                and all(hex_dist(c2, got) > 24 for c2 in t.get("colors", []))):
            row["issues"].append(f"color {got}, PSD {t['color']}")
        fam = str(t["family"]).lower().replace(" ", "")
        if fam and fam not in d["fontFamily"].lower().replace(" ", "").replace('"', ""):
            row["issues"].append(f"font-family '{d['fontFamily']}', PSD {t['family']}")
        x, y, w, h = t["box"]
        m = t.get("metrics")
        if m:  # DOM range rect = font content area of the first line; place the ink inside it like the font does
            ink_top = d["y"] + (m["ascent"] - m["ink_top"])
            dy = ink_top - y
            if t["align"] == "center":
                dx = ((d["x"] + d["w"] / 2) - (x + w / 2) if t.get("multiline")
                      else (d["x"] + (m["ink_left"] + m["ink_right"]) / 2) - (x + w / 2))
            elif t["align"] == "right":
                dx = (d["x"] + d["w"]) - (x + w) if t.get("multiline") else (d["x"] + m["ink_right"]) - (x + w)
            else:
                dx = (d["x"] + m["ink_left"]) - x
            how = "ink top / ink edge, font metrics"
        else:
            if t["align"] == "center":
                dx = (d["x"] + d["w"] / 2) - (x + w / 2)
            elif t["align"] == "right":
                dx = (d["x"] + d["w"]) - (x + w)
            else:
                dx = d["x"] - x
            dy = (d["y"] + d["h"] / 2) - (y + h / 2)
            how = f"{t['align']} edge / vertical centre, no font file"
        row["dx"], row["dy"] = round(dx, 1), round(dy, 1)
        tol = max(tol_px, size * 0.12) if not m else max(tol_px, size * 0.06)
        tol_x = max(tol, w * 0.01) if m else tol  # kerning is not modelled: ~1% of a long line
        if abs(dx) > tol_x or abs(dy) > tol:
            row["issues"].append(f"offset dx={dx:+.0f} dy={dy:+.0f}px ({how})")
        if partial_hit:
            row["issues"].append("matched inside a longer text")
        rows.append(row)
    return rows


def image_check(regions: list[dict], dom: list[dict], tol_px: float = 2.0) -> list[dict]:
    """Every PSD image must be shown by an element whose box is the PSD box (within tol_px). Only rows with an
    issue are returned, plus the counts in the report."""
    targets = [r for r in regions if r.get("file")]
    by_file: dict[str, list[dict]] = {}
    for d in dom:
        by_file.setdefault(d["file"], []).append(d)
    match = _nearest(targets, lambda t: by_file.get(t["file"], []), lambda t, d: _centre_dist(t["box"], d))
    rows = []
    for i, t in enumerate(targets):
        row = {"id": t["id"], "file": t["file"], "box": t["box"], "issues": []}
        d = match.get(i)
        if d is None:
            row["issues"].append("NOT FOUND in page (no element shows this file)")
        else:
            row["cls"] = d["cls"]
            got = [round(d["x"], 1), round(d["y"], 1), round(d["w"], 1), round(d["h"], 1)]
            row["page"] = got
            delta = [g - b for g, b in zip(got, t["box"])]
            if any(abs(v) > tol_px for v in delta):
                row["issues"].append("box off by x{:+.0f} y{:+.0f} w{:+.0f} h{:+.0f}px".format(*delta))
        rows.append(row)
    return rows


def run(ref_path: Path, out: Path, *, url: str | None = None, shot_path: Path | None = None,
        targets: tuple[list[dict], list[dict]] | None = None, selector: str | None = None, clicks=(),
        wait: int = 800, freeze: bool = True, threshold: int = 40, tol: float = 4.0, viewports=(),
        cover: bool = True, log=print) -> dict:
    """viewports: extra screen sizes checked after the reference size (the app scales the stage with px2res);
    cover: the event background must fill the screen around the stage."""
    ref = Image.open(ref_path).convert("RGB")
    (out / "regions").mkdir(parents=True, exist_ok=True)
    for f in (out / "regions").glob("*.png"):
        f.unlink()
    notes: list[str] = []
    dom: list[dict] = []
    dom_images: list[dict] = []
    anims: list[dict] = []
    if shot_path:
        shot = Image.open(shot_path).convert("RGB")
    else:
        shot, dom, dom_images, notes, anims = capture(url, ref.size, selector, clicks, wait, freeze)
    if shot.size != ref.size:
        notes.append(f"page capture is {shot.size[0]}x{shot.size[1]}, reference {ref.size[0]}x{ref.size[1]}: "
                     "resized for diffing; check the stage size")
        shot = shot.resize(ref.size, Image.LANCZOS)
    shot.save(out / "shot.png")

    a = np.asarray(ref).astype(np.int16)
    b = np.asarray(shot).astype(np.int16)
    mism = np.abs(a - b).max(axis=2) > threshold
    overall = float(mism.mean() * 100)

    base = (np.asarray(ref.convert("L")).astype(np.float32) * 0.35).astype(np.uint8)
    heat = np.stack([base, base, base], axis=2)
    heat[mism] = [255, 40, 40]
    heat_img = Image.fromarray(heat)
    heat_img.save(out / "diff.png")
    half = (ref.width // 2, ref.height // 2)
    comp = Image.new("RGB", (half[0], half[1] * 3), "black")
    for i, im in enumerate((ref, shot, heat_img)):
        comp.paste(im.resize(half, Image.LANCZOS), (0, i * half[1]))
    comp.save(out / "compare.png")

    regions, texts, images = [], [], []
    if targets:
        t_texts, t_regions = targets
        W, H = ref.size
        for r in t_regions:
            x, y, w, h = r["box"]
            x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
            if (x1 - x0) * (y1 - y0) < 400 or (x1 - x0) * (y1 - y0) > 0.6 * W * H:
                continue
            regions.append({**r, "box": [x0, y0, x1 - x0, y1 - y0],
                            "mismatch_pct": round(float(mism[y0:y1, x0:x1].mean() * 100), 1)})
        regions.sort(key=lambda r: -r["mismatch_pct"])
        for r in [r for r in regions if r["mismatch_pct"] >= 5][:10]:
            x, y, w, h = r["box"]
            box = (max(0, x - 12), max(0, y - 12), min(W, x + w + 12), min(H, y + h + 12))
            pr, ps = ref.crop(box), shot.crop(box)
            tile = Image.new("RGB", (pr.width * 2 + 6, pr.height), "magenta")
            tile.paste(pr, (0, 0))
            tile.paste(ps, (pr.width + 6, 0))
            ImageDraw.Draw(tile).text((4, 2), "PSD", fill="red")
            ImageDraw.Draw(tile).text((pr.width + 10, 2), "PAGE", fill="red")
            tile.save(out / "regions" / f"{str(r['id']).lstrip('#')}.png")
        if dom:
            texts = text_check(t_texts, dom, tol)
        if not shot_path:
            images = image_check(t_regions, dom_images)

    vps = []
    if viewports and url:
        caps = capture_viewports(url, viewports, selector, clicks, wait, freeze)
        vps = viewport_check(ref, texts, images, targets, caps, out, threshold=threshold, tol=tol, cover=cover)

    bad = [t for t in texts if t["issues"]]
    lines = [f"# UI compare — {ref_path}", "",
             f"Overall mismatch: **{overall:.2f}%** of pixels (channel diff > {threshold}).  ",
             "Images: `compare.png` (PSD / page / diff), `diff.png` (red = mismatch), `regions/<id>.png` (PSD | page).",
             ""]
    lines += [f"- {n}" for n in notes]
    if anims:
        bad_m = [a for a in anims if a["problems"]]
        lines += ["", f"## Motion — {len(anims)} animated element(s), {len(bad_m)} with problems", ""]
        lines += [f"- `{a['cls']}` [{a['anim']}]: {'; '.join(a['problems']) or 'ok'}" for a in anims]
    if regions:
        lines += ["", "## Worst elements", "", "| id | name | box x,y,w,h | mismatch |", "|---|---|---|---|"]
        lines += [f"| {r['id']} | {r['name'][:40]} | {','.join(map(str, r['box']))} | {r['mismatch_pct']}% |"
                  for r in regions[:15]]
    if vps:
        bad_v = [v for v in vps if v["issues"] or v["texts"] or v["images"]]
        lines += ["", f"## Viewports — {len(bad_v)} of {len(vps)} with problems "
                  "(stage px; `viewports/<WxH>/compare.png` = PSD / page, `screen.png` = whole screen)", "",
                  "| viewport | scale | mismatch | texts off | images off | issues |", "|---|---|---|---|---|---|"]
        lines += [f"| {v['viewport']} | {v['scale']} | {v['mismatch_pct']}% | {len(v['texts'])}/{v['n_texts']} | "
                  f"{len(v['images'])}/{v['n_images']} | {'; '.join(v['issues'] + v['notes']) or 'ok'} |" for v in vps]
        for v in bad_v:
            det = [f"#{t['psd']} {t['text']}: {'; '.join(t['issues'])}" for t in v["texts"][:8]]
            det += [f"{r['id']} {r['file']}: {'; '.join(r['issues'])}" for r in v["images"][:8]]
            if det:
                lines += ["", f"{v['viewport']}:"] + [f"- {x}" for x in det]
    if images:
        bad_i = [r for r in images if r["issues"]]
        lines += ["", f"## Image check — {len(bad_i)} of {len(images)} images off (box within 2px)", ""]
        if bad_i:
            lines += ["| id | file | element | PSD box | page box | issue |", "|---|---|---|---|---|---|"]
            lines += [f"| {r['id']} | {r['file']} | {r.get('cls', '-')} | {','.join(map(str, r['box']))} | "
                      f"{','.join(map(str, r.get('page', []))) or '-'} | {'; '.join(r['issues'])} |" for r in bad_i]
    if texts:
        lines += ["", f"## Text check — {len(bad)} of {len(texts)} texts with issues", "",
                  "| psd | text | size page/PSD | dx | dy | issues |", "|---|---|---|---|---|---|"]
        for t in sorted(texts, key=lambda t: -len(t["issues"])):
            lines.append(f"| #{t['psd']} | {t['text']} | {t.get('size', '-')} | {t.get('dx', '-')} | {t.get('dy', '-')} | "
                         f"{'; '.join(t['issues']) or 'ok'} |")
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    report = {"overall_mismatch_pct": round(overall, 2), "notes": notes, "regions": regions, "texts": texts,
              "images": images, "motion": anims, "viewports": vps}
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    bad_motion = sum(1 for a in anims if a["problems"])
    log(f"verify: mismatch {overall:.2f}%" + (f", text issues {len(bad)}/{len(texts)}" if texts else "")
        + (f", image issues {sum(1 for r in images if r['issues'])}/{len(images)}" if images else "")
        + (f", viewports {sum(1 for v in vps if v['issues'] or v['texts'] or v['images'])}/{len(vps)} with problems"
           if vps else "")
        + (f", motion {len(anims)} animated / {bad_motion} broken" if anims else "")
        + f" -> {out / 'report.md'}")
    return report
