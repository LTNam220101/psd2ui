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
import os
import json
import re
import unicodedata
import urllib.parse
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
    // own rotate/skew (PSD text transform): measure the text unrotated, keep the translation, report matrix + pivot
    let matrix = null, origin = null, prev = null;
    const mm = el !== root && cs.transform.match(/^matrix\\(([^)]+)\\)$/);
    if (mm) {
      const v = mm[1].split(',').map(Number);
      if (Math.abs(v[0] - 1) + Math.abs(v[1]) + Math.abs(v[2]) + Math.abs(v[3] - 1) > 1e-4) {
        matrix = v.slice(0, 4);
        prev = [el.style.getPropertyValue('transform'), el.style.getPropertyPriority('transform')];
        el.style.setProperty('transform', `translate(${v[4]}px, ${v[5]}px)`, 'important');
        const bb = el.getBoundingClientRect(), to = cs.transformOrigin.split(' ').map(parseFloat);
        origin = [bb.left - o.left + to[0], bb.top - o.top + to[1]];
      }
    }
    const r = document.createRange(); r.selectNodeContents(el);
    const b = r.getBoundingClientRect();
    if (prev) { if (prev[0]) el.style.setProperty('transform', prev[0], prev[1]); else el.style.removeProperty('transform'); }
    if (!b.width || !b.height) continue;
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let n, se = el; while ((n = w.nextNode())) { if (n.textContent.trim()) { se = n.parentElement; break; } }
    const s = getComputedStyle(se);
    out.push({ text, psd: el.getAttribute('data-psd'), x: b.left - o.left, y: b.top - o.top, w: b.width, h: b.height,
      depth: depth(el), fontSize: parseFloat(s.fontSize), fontFamily: s.fontFamily, fontWeight: s.fontWeight,
      color: s.color, fill: s.webkitTextFillColor, clip: s.webkitBackgroundClip || s.backgroundClip, matrix, origin });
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

ISOLATE_JS = """(sel) => {
  const el = sel && document.querySelector(sel);
  if (!el) return false;
  let top = el;
  while (top.parentElement && top.parentElement !== document.body) top = top.parentElement;
  for (const c of document.body.children) if (c !== top) c.style.setProperty('visibility', 'hidden', 'important');
  for (const e of [document.documentElement, document.body]) e.style.setProperty('background', '#000', 'important');
  return true;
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
                if t and not t.get("warp"):  # warped text is cut as an image, never HTML
                    tr = t.get("transform") or {}
                    texts.append({"psd": n["id"], "content": t["content"], "box": tr.get("box", box),
                                  "size": t["main"]["size"],
                                  "color": None if t.get("gradient") else t["effective_color"],
                                  "family": t["main"]["family"], "align": t["align"]})
                    if "box" in tr:  # rotated / skewed: checked in the text's own (unrotated) frame
                        texts[-1].update(matrix=tr["matrix"], origin=tr["origin"])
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
                if n.get("transform"):  # rotated / skewed: checked in the text's own (unrotated) frame
                    tr = n["transform"]
                    t.update(box=tr["box"], matrix=tr["matrix"], origin=tr["origin"])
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
    # Sites behind a login: PSD2UI_COOKIE="name=value; ..." (same format as `api --cookie`) is set on the page's origin.
    cookie = os.environ.get("PSD2UI_COOKIE")
    if cookie:
        origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
        pairs = [(k.strip(), v.strip()) for k, _, v in (p.partition("=") for p in cookie.split(";")) if k.strip()]
        page.context.add_cookies([{"name": k, "value": v, "url": origin} for k, v in pairs])
    page.goto(url, wait_until="load", timeout=60000)
    try:  # dev servers keep sockets open (HMR): networkidle may never come
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    page.evaluate("document.fonts.ready.then(() => true)")


def run_steps(page, steps) -> None:
    """Opening steps: "selector" = click; {"click": sel, "times": n}; {"js": "code"} (e.g. a debug hook that opens
    a date-gated popup); {"wait": ms}."""
    for st in steps or []:
        if isinstance(st, str):
            st = {"click": st}
        if "click" in st:
            for _ in range(int(st.get("times", 1))):
                page.click(st["click"], timeout=5000)
                page.wait_for_timeout(int(st.get("pause", 300)))
        elif "js" in st:
            page.evaluate(f"async () => {{ {st['js']} }}")
            page.wait_for_timeout(300)
        elif "wait" in st:
            page.wait_for_timeout(int(st["wait"]))


def step_text(st) -> str:
    if isinstance(st, str):
        return st
    if "click" in st:
        return st["click"] + (f" x{st['times']}" if st.get("times", 1) != 1 else "")
    return "js" if "js" in st else f"wait {st.get('wait')}ms"


def capture(url: str, size: tuple[int, int], selector: str | None, clicks, wait: int, freeze: bool,
            isolate: bool = False, viewports=()):
    """isolate: hide everything but the captured element's top-level ancestor on a black page (popup references are
    the popup alone on black; the app shows it over the page). viewports: after the reference size, the same page
    (already opened, frozen) is resized to each size — px2res re-evaluates its media queries on resize, so one load
    serves every size (a fresh load + opening steps per size took ~4.6 s each)."""
    from playwright.sync_api import sync_playwright

    from . import motion

    notes = []
    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page(viewport={"width": size[0], "height": size[1]}, device_scale_factor=1)
        _load(page, url)
        run_steps(page, clicks)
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
        if isolate and sel and page.evaluate(ISOLATE_JS, sel):
            notes.append("page behind the popup hidden (the reference is the popup alone on black)")
        anim = "disabled" if freeze else "allow"
        if isolate and sel:
            full = Image.open(io.BytesIO(page.screenshot(animations=anim))).convert("RGB")
            frame, texts, images = _popup_capture(page, sel, full.size, size)
            png = None
            shot = full.crop(tuple(round(v) for v in (frame[0], frame[1], frame[0] + frame[2], frame[1] + frame[3])))
        else:
            png = page.locator(sel).first.screenshot(animations=anim) if sel else page.screenshot(animations=anim)
            texts = page.evaluate(TEXTS_JS, sel)
            images = page.evaluate(IMAGES_JS, sel)
        js_steps = [st for st in clicks or [] if isinstance(st, dict) and "js" in st]
        caps = [_viewport_cap(page, vw, vh, sel, isolate, size, anim, js_steps, freeze) for vw, vh in viewports]
        broken = page.evaluate("() => [...document.images].filter(i => i.src && i.complete && !i.naturalWidth).map(i => i.src)")
        broken += page.evaluate("""() => performance.getEntriesByType('resource')
            .filter(e => e.initiatorType === 'css' && e.responseStatus >= 400).map(e => e.name)""")
        failed_fonts = page.evaluate("() => [...document.fonts].filter(f => f.status === 'error').map(f => f.family)")
        browser.close()
    if png is not None:
        shot = Image.open(io.BytesIO(png)).convert("RGB")
    if broken:
        notes.append("missing images: " + ", ".join(sorted(set(broken))[:20]))
    if failed_fonts:
        notes.append("fonts failed to load: " + ", ".join(sorted(set(failed_fonts))))
    if sel:
        notes.append(f"captured element {sel}")
    return shot, texts, images, notes, anims, caps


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


def _viewport_cap(page, vw: int, vh: int, sel: str | None, isolate: bool, stage_size: tuple[int, int],
                  anim: str, js_steps=(), freeze: bool = True) -> dict:
    """Resize the opened page and measure it: stage image, whole screen (bands around the stage), DOM texts/images,
    stage rect, scroll size. `js` opening steps are re-run after the resize (they set a state — a scroll position in
    px, a slide — and must be idempotent); click steps are not (clicking 'next' again would move on)."""
    page.set_viewport_size({"width": vw, "height": vh})
    page.wait_for_timeout(250)
    if js_steps:
        run_steps(page, js_steps)
        page.wait_for_timeout(500)
        if freeze:
            page.evaluate(FREEZE_JS)
    scroll = page.evaluate("() => { const e = document.scrollingElement || document.documentElement;"
                           " return [e.scrollWidth, e.scrollHeight]; }")
    full = Image.open(io.BytesIO(page.screenshot(animations=anim))).convert("RGB")
    if isolate and sel:  # a popup is centred on the screen, not on the page stage
        rect, texts, images = _popup_capture(page, sel, (vw, vh), stage_size)
    else:
        rect = page.evaluate("(s) => { const r = (s && document.querySelector(s) || document.body)"
                             ".getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }", sel)
        texts, images = page.evaluate(TEXTS_JS, sel), page.evaluate(IMAGES_JS, sel)
    x, y, w, h = rect
    inside = x >= -0.5 and y >= -0.5 and x + w <= vw + 0.5 and y + h <= vh + 0.5
    stage = (full.crop(tuple(round(v) for v in (x, y, x + w, y + h))) if inside or (isolate and sel) else
             Image.open(io.BytesIO(page.locator(sel).first.screenshot(animations=anim))).convert("RGB"))
    return {"viewport": (vw, vh), "selector": sel, "rect": rect, "scroll": scroll, "full": full, "stage": stage,
            "texts": texts, "images": images, "isolated": bool(isolate and sel)}


def popup_frame(vw: float, vh: float, w: int, h: int) -> list[float]:
    """The w x h stage a popup is drawn in on a vw x vh screen: px2res scale (fit), centred like the overlay
    centres its content. Pages use their real #main-body instead (it can sit at the top on 4:3 screens)."""
    s = min(vw / w, vh / h)
    return [(vw - w * s) / 2, (vh - h * s) / 2, w * s, h * s]


def _popup_capture(page, sel: str, screen: tuple[int, int], stage_size: tuple[int, int]):
    """(frame rect, texts, images) of an isolated popup, DOM boxes moved from the overlay's origin to the frame's."""
    frame = popup_frame(screen[0], screen[1], *stage_size)
    o = page.evaluate("(s) => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.top]; }",
                      sel)
    dx, dy = o[0] - frame[0], o[1] - frame[1]
    texts, images = page.evaluate(TEXTS_JS, sel), page.evaluate(IMAGES_JS, sel)
    for d in texts + images:
        d["x"] += dx
        d["y"] += dy
        if d.get("origin"):
            d["origin"] = [d["origin"][0] + dx, d["origin"][1] + dy]
    return frame, texts, images


def _scaled(entries: list[dict], s: float) -> list[dict]:
    """DOM measurements at a scaled stage -> stage px, so the PSD checks apply unchanged."""
    out = []
    for d in entries:
        e = dict(d)
        for k in ("x", "y", "w", "h"):
            e[k] = d[k] / s
        if "fontSize" in d:
            e["fontSize"] = d["fontSize"] / s
        if d.get("origin"):
            e["origin"] = [v / s for v in d["origin"]]
        out.append(e)
    return out


def empty_mask(ref: Image.Image, min_pct: float = 5.0):
    """Pure-black pixels of a reference when they cover >= min_pct of it, else None. Hidden-group units (slides,
    tabs, states) are rendered alone on black; in the app the page and event background fill those areas, so
    counting them made every such unit look 40-60% wrong. Misplaced elements are still caught by the image/text
    checks."""
    m = np.asarray(ref.convert("RGB")).max(axis=2) == 0
    return m if m.mean() * 100 >= min_pct else None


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
                   threshold: int, tol: float, cover: bool = True, empty=None) -> list[dict]:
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
        keep = ~empty if empty is not None and not c.get("isolated") else np.ones(mism.shape, bool)
        mism &= keep
        half = (ref.width // 2, ref.height // 2)
        comp = Image.new("RGB", (half[0], half[1] * 2), "black")
        comp.paste(ref.resize(half, Image.LANCZOS), (0, 0))
        comp.paste(shot.resize(half, Image.LANCZOS), (0, half[1]))
        comp.save(d / "compare.png")
        c["full"].save(d / "screen.png")
        issues, notes = [], []
        iso = c.get("isolated")  # popup on black in its centred frame: no page stage, no background to judge
        if not iso and abs(h / ref.height - s) > 0.01:
            issues.append(f"stage not scaled uniformly ({w:.0f}x{h:.0f})")
        if not iso and (x < -1 or y < -1 or x + w > vw + 1 or y + h > vh + 1):
            issues.append(f"stage cut off (at {x:.0f},{y:.0f} size {w:.0f}x{h:.0f})")
        if c["scroll"][0] > vw + 1 or c["scroll"][1] > vh + 1:
            issues.append(f"page scrolls ({c['scroll'][0]}x{c['scroll'][1]})")
        flat = None if iso else bands_flat(c["full"], c["rect"])
        if flat:
            (issues if cover else notes).append(f"bands around the stage are flat {flat}"
                                                + (": the event background does not cover the screen" if cover
                                                   else " (background fit)"))
        texts = text_check(t_texts, _scaled(c["texts"], s), tol) if t_texts else []
        regs = t_regions
        if iso:  # a full-stage dim/backdrop layer of a popup legitimately covers the whole screen
            regs = [r for r in t_regions if not (r["box"][2] >= 0.98 * ref.width and r["box"][3] >= 0.98 * ref.height)]
        images = image_check(regs, _scaled(c["images"], s)) if regs else []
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
        wrap_ids = {t["psd"] for t in wraps}
        rows.append({"viewport": tag, "scale": round(s, 3), "mismatch_pct": round(float(mism[keep].mean() * 100), 2),
                     "issues": issues, "notes": notes,
                     # only problems this size adds: rows already failing at 1920x1080 are in the main tables
                     "texts": [t for t in texts if t["issues"] and (t["psd"] in base_ok or t["psd"] in wrap_ids)],
                     "images": [r for r in images if r["issues"] and r["id"] in base_ok_i],
                     "n_texts": len(texts), "n_images": len(images)})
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


def _css_matrix(m) -> str:
    return "matrix(" + ", ".join(f"{v:.3f}" for v in m) + ")"


def mark_dynamic(targets: tuple[list[dict], list[dict]] | None, mp: dict, unit: str):
    """Texts mapped as data (`elements` field / `lists`) carry `dynamic`: when the page shows other content there
    (real data, a list built from an array), the text check notes it instead of reporting NOT FOUND."""
    if not targets:
        return targets
    fields = {k: v.get("field") for k, v in mp.get("elements", {}).get(unit, {}).items()}
    for lst in mp.get("lists", {}).get(unit, []):
        for e in lst.get("elements", []):
            fields.setdefault(e, lst.get("field"))
    for t in targets[0]:
        f = fields.get(f"t{t['psd']}")
        if f:
            t["dynamic"] = f
    return targets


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
        if t.get("dynamic") and (d is None or id(t) in partial):
            row["note"] = f"dynamic ({t['dynamic']}): the page shows data, not the PSD sample text"
            rows.append(row)
            continue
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
        want, got = t.get("matrix"), d.get("matrix")
        if want and not got:
            row["issues"].append(f"no CSS transform, PSD {_css_matrix(want)}")
        elif want:
            if max(abs(g - v) for g, v in zip(got, want)) > 0.01:
                row["issues"].append(f"transform {_css_matrix(got)}, PSD {_css_matrix(want)}")
            # measured unrotated; offset as drawn = L(q - u) + (I - L)(pivot_dom - pivot_psd)
            a, b, c2, d2 = want
            px, py = d["origin"][0] - t["origin"][0], d["origin"][1] - t["origin"][1]
            dx, dy = (a * dx + c2 * dy + px - (a * px + c2 * py),
                      b * dx + d2 * dy + py - (b * px + d2 * py))
            how += "; rotated/skewed text: unrotated frame + transform pivot"
        elif got and max(abs(g - i) for g, i in zip(got, (1, 0, 0, 1))) > 0.01:
            row["issues"].append(f"unexpected CSS transform {_css_matrix(got)} (the PSD text is not rotated)")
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
        cover: bool = True, isolate: bool = False, log=print) -> dict:
    """viewports: extra screen sizes checked after the reference size (the app scales the stage with px2res);
    cover: the event background must fill the screen around the stage; isolate: see capture()."""
    ref = Image.open(ref_path).convert("RGB")
    (out / "regions").mkdir(parents=True, exist_ok=True)
    for f in (out / "regions").glob("*.png"):
        f.unlink()
    notes: list[str] = []
    dom: list[dict] = []
    dom_images: list[dict] = []
    anims: list[dict] = []
    caps: list[dict] = []
    if shot_path:
        shot = Image.open(shot_path).convert("RGB")
    else:
        shot, dom, dom_images, notes, anims, caps = capture(url, ref.size, selector, clicks, wait, freeze, isolate,
                                                             viewports)
    if shot.size != ref.size:
        notes.append(f"page capture is {shot.size[0]}x{shot.size[1]}, reference {ref.size[0]}x{ref.size[1]}: "
                     "resized for diffing; check the stage size")
        shot = shot.resize(ref.size, Image.LANCZOS)
    shot.save(out / "shot.png")

    a = np.asarray(ref).astype(np.int16)
    b = np.asarray(shot).astype(np.int16)
    empty = empty_mask(ref) if not isolate else None
    mism = np.abs(a - b).max(axis=2) > threshold
    if empty is not None:
        mism &= ~empty
        notes.append(f"{empty.mean() * 100:.0f}% of the reference is empty (unit drawn without a backdrop, pure "
                     "black): not counted — the app shows the page/event background there")
    overall = float(mism[~empty].mean() * 100) if empty is not None else float(mism.mean() * 100)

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
    if viewports and url and not shot_path:
        vps = viewport_check(ref, texts, images, targets, caps, out, threshold=threshold, tol=tol, cover=cover,
                             empty=empty)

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
                         f"{'; '.join(t['issues']) or t.get('note') or 'ok'} |")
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


# ---------- unit plan: `verify DIR --unit U` derives every input from mapping.json and the unit manifests

# Captured element of a popup: the full-screen layer <Modal> (react-modal) / sweetalert2 put the frame
# (.ReactModal__Content / .swal2-popup) in. At 1920x1080 it is the stage, like `.stage` in the layout preview, so the
# full-stage reference and the PSD boxes line up; the frame alone would be smaller than the reference.
POPUP_ROOT = {"modal": ".ReactModal__Overlay", "alert": ".swal2-container"}
PAGE_ROOT = ["#main-body", ".stage"]

RESOLVE_JS = """(t) => {
  const frame = t.frame.map(s => document.querySelector(s)).find(Boolean) || document.body;
  const f = frame.getBoundingClientRect();
  const s = t.stage && f.width ? f.width / t.stage[0] : 1;
  const shown = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.display !== 'none' && cs.visibility !== 'hidden' && +cs.opacity !== 0; };
  const base = (u) => decodeURIComponent(u.split(/[?#]/)[0].split('/').pop());
  const norm = (x) => (x || '').normalize('NFC').replace(/\\s+/g, '').toUpperCase();
  const files = (el) => { const out = []; if (el.tagName === 'IMG' && el.currentSrc) out.push(base(el.currentSrc));
    for (const m of getComputedStyle(el).backgroundImage.matchAll(/url\\(["']?([^"')]+)["']?\\)/g)) out.push(base(m[1]));
    return out; };
  // layout class as a CSS-module name: vite `_the-le_x1y2z`, webpack `Header_the-le__x1y2z`, `[name]__the-le___x1y2z`
  const scoped = (c, k) => c === k || c.startsWith('_' + k + '_') || c.includes('_' + k + '__');
  const label = (el) => [el.innerText, el.getAttribute('alt'), el.getAttribute('aria-label'), el.getAttribute('title')];
  const ways = [
    ['image', (el) => t.files.length && files(el).some(x => t.files.includes(x))],
    ['class', (el) => t.cls.length && [...el.classList].some(c => t.cls.some(k => scoped(c, k)))],
    ['text', (el) => t.text && label(el).some(x => norm(x) === norm(t.text))],
  ];
  const dist = (el) => { if (!t.box) return 0; const r = el.getBoundingClientRect(); const [x, y, w, h] = t.box;
    return Math.hypot((r.left - f.left + r.width / 2) / s - (x + w / 2), (r.top - f.top + r.height / 2) / s - (y + h / 2)); };
  const one = (q) => document.querySelectorAll(q).length === 1;
  const unique = (el) => {
    if (el.id && one('#' + CSS.escape(el.id))) return '#' + CSS.escape(el.id);
    for (const c of el.classList) if (one('.' + CSS.escape(c))) return '.' + CSS.escape(c);
    const path = [];
    for (let e = el; e && e !== document.body; e = e.parentElement) {
      if (e.id && one('#' + CSS.escape(e.id))) return ['#' + CSS.escape(e.id), ...path].join(' > ');
      path.unshift(e.tagName.toLowerCase() + ':nth-child(' + ([...e.parentElement.children].indexOf(e) + 1) + ')');
    }
    return ['body', ...path].join(' > ');
  };
  const els = [...document.body.querySelectorAll('*')].filter(shown);
  for (const [how, ok] of ways) {
    const hits = els.filter(ok);
    const own = hits.filter(el => !hits.some(o => o !== el && el.contains(o)));  // the label, not its wrappers
    if (!own.length) continue;
    own.sort((a, b) => dist(a) - dist(b));
    return { how, selector: unique(own[0]), count: own.length, dist: Math.round(dist(own[0])) };
  }
  return null;
}"""


def parse_trigger(trigger: str | None) -> dict:
    """mapping.json trigger -> {"text", "id", "unit"} (each may be None):
    "click 'THỂ LỆ' (`the_le` in fix_1308)" -> THỂ LỆ / the_le / fix_1308."""
    s = trigger or ""
    text = re.search(r"['\"‘“]([^'\"‘’“”]+)['\"’”]", s)
    eid = re.search(r"`([^`]+)`(?:\s+in\s+`?([\w.-]+))?", s) or re.search(r"\(([A-Za-z_][\w.-]*)\)", s)
    route = re.search(r"\bon\s+(/[\w/-]*)", s)  # "… on /spin": the page the trigger lives on
    return {"text": text.group(1).strip() if text else None, "id": eid.group(1) if eid else None,
            "unit": eid.group(2) if eid and eid.lastindex and eid.lastindex > 1 and eid.group(2) else None,
            "route": route.group(1) if route else None}


def _node(tree: list[dict], eid: str) -> dict | None:
    for n in tree:
        if n.get("id") == eid:
            return n
        hit = _node(n.get("children", []), eid)
        if hit:
            return hit
    return None


def _descendants(n: dict):
    yield n
    for c in n.get("children", []):
        yield from _descendants(c)


def layout_classes(ldir: Path, node: dict) -> list[str]:
    """Classes the unit's layout gave a design element: the rules showing its image, or the element carrying its
    data-psd (text). In the app they are CSS-module names (`_the-le_x1y2z`)."""
    out: list[str] = []
    css, html = ldir / "layout.css", ldir / "layout.html"
    if node.get("file") and css.exists():
        name = Path(node["file"]).name
        for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css.read_text(encoding="utf-8")):
            if name in body:
                out += [m.group(1) for s in sel.split(",") if (m := re.search(r"\.([\w-]+)[^\s.]*$", s.strip()))]
    elif node.get("type") == "text" and html.exists():
        tag = re.search(r'<[^>]*\bdata-psd="%s"[^>]*>' % node.get("psd"), html.read_text(encoding="utf-8"))
        cls = re.search(r'\bclass="([^"]*)"', tag.group(0)) if tag else None
        out += cls.group(1).split() if cls else []
    return list(dict.fromkeys(out))


def _frame(unit: str, chain: list[str], units: dict) -> list[str]:
    """Where a unit's stage coordinates start in the app: its popup's full-screen layer, else the page stage."""
    for u in chain[chain.index(unit):] if unit in chain else [unit]:
        e = units.get(u, {})
        if e.get("route"):
            break
        if e.get("role") in POPUP_ROOT:
            return [POPUP_ROOT[e["role"]]]
    return PAGE_ROOT


def unit_plan(out: Path, unit: str, mp: dict, manifests: dict[str, dict]) -> dict:
    """Inputs of `verify DIR --unit <unit>`: reference, manifest, report dir, route (its own, else the nearest
    ancestor's: popups and states live on their screen's page), captured element (popups: POPUP_ROOT, page behind
    hidden) and the triggers to click, top-down, for every unrouted unit between the page and this one.
    `skip` says why it cannot be opened without --click; `route` None = no route anywhere in mapping.json."""
    units = mp.get("units", {})
    parent = {c: u for u, m in manifests.items() for c in m.get("state_units", [])}
    chain = [unit]
    while chain[-1] in parent and parent[chain[-1]] not in chain:
        chain.append(parent[chain[-1]])
    screen = manifests[unit].get("screen")
    if screen in manifests and screen not in chain:
        chain.append(screen)
    plan = {"unit": unit, "ref": out / unit / "reference.png", "manifest": out / unit / "manifest.json",
            "out": out / "verify" / unit, "route": None, "selector": None, "isolate": False, "clicks": [],
            "opens": [], "skip": None}
    trig_route = None
    for i, u in enumerate(chain):
        e = units.get(u, {})
        if e.get("route"):
            plan["route"] = e["route"]
            break
        if manifests[u].get("kind") == "screen":
            break
        if i > 0 and e.get("role") in POPUP_ROOT and units.get(chain[i - 1], {}).get("role") in POPUP_ROOT:
            continue  # a PSD folder of popups: the app opens each popup on its own, not through this one
        if e.get("role") in POPUP_ROOT and plan["selector"] is None:
            plan["selector"], plan["isolate"] = POPUP_ROOT[e["role"]], True
        if not e.get("trigger"):
            plan["skip"] = plan["skip"] or (f"{u} is hidden until opened and has "
                                            + ("no trigger in mapping.json" if u in units else "no mapping.json entry"))
            continue
        t = parse_trigger(e["trigger"])
        where = next((w for w in ([t["unit"]] if t["unit"] in manifests else []) + chain[i + 1:]
                      if t["id"] and _node(manifests[w]["tree"], t["id"])), None)
        node = _node(manifests[where]["tree"], t["id"]) if where else None
        if node is None and t["id"]:  # "(bday_ds_qua)": an asset name instead of an element id
            where, node = next(((w, n) for w in manifests for n in _descendants({"children": manifests[w]["tree"]})
                                if n.get("file") and Path(n["file"]).stem == t["id"]), (where, None))
        target = {"text": t["text"] or (node or {}).get("content"), "files": [], "cls": [], "box": None,
                  "stage": manifests[where]["size"] if where else None,
                  "frame": _frame(where or (chain[i + 1] if i + 1 < len(chain) else u), chain, units)}
        if node:
            target["files"] = [Path(d["file"]).name for d in _descendants(node)
                               if d.get("type") in ("image", "svg") and d.get("file")][:8]
            target["cls"] = layout_classes(out / where / "layout", node)
            target["box"] = node.get("box")
        plan["opens"].insert(0, {"unit": u, "trigger": e["trigger"], "id": t["id"], "in": where, "target": target})
        # the outermost trigger's page wins over the PSD nesting: "… on /spin", or the routed unit it is drawn in
        trig_route = t["route"] or (units[where]["route"] if where and units.get(where, {}).get("route") else None)
    if trig_route:
        plan["route"] = trig_route
    opened = units.get(unit, {}).get("open")
    if opened:  # explicit steps from mapping.json (slideshows, date-gated popups): no trigger resolution
        plan["opens"], plan["skip"], plan["clicks"] = [], None, list(opened.get("steps", []))
        plan["route"] = opened.get("route", plan["route"])
    return plan


def override(plan: dict, **given) -> dict:
    """Explicit verify flags win over the derived values (None / [] = not given); --click replaces the derived
    opening clicks, so a unit that cannot be opened is verified with it."""
    p = {**plan, **{k: v for k, v in given.items() if v is not None and v != []}}
    if given.get("clicks"):
        p["opens"], p["skip"] = [], None
    return p


def page_url(base: str, route: str | None) -> str:
    """--url is the app root (dev server + base path); the unit's route is appended."""
    if not route:
        return base
    from urllib.parse import urlsplit, urlunsplit
    u = urlsplit(base)
    return urlunsplit((u.scheme, u.netloc, u.path.rstrip("/") + "/" + route.lstrip("/"), u.query, ""))


def click_hint(step: dict) -> str:
    """What to pass with --click when a trigger cannot be resolved."""
    t = step["target"]
    ex = [f"'[class*=\"{c}\"]'" for c in t["cls"][:2]] + ([f"'text={t['text']}'"] if t["text"] else [])
    return ("--click '<CSS selector of the element that opens it>'" + (f" (e.g. --click {' / '.join(ex)})" if ex else ""))


def resolve_opening(url: str, size: tuple[int, int], plan: dict, wait: int = 800) -> tuple[list[str], list[str], str | None]:
    """Load the page and, for each trigger of the plan, find the element (the image it shows, its layout class, else
    its visible text; the one closest to its PSD box when several match), click it, then check that the popup
    appeared. Returns (click selectors, how each was found, problem or None)."""
    from playwright.sync_api import sync_playwright

    clicks, how = [], []
    with sync_playwright() as p:
        browser = _launch(p)
        try:
            page = browser.new_page(viewport={"width": size[0], "height": size[1]}, device_scale_factor=1)
            _load(page, url)
            for step in plan["opens"]:
                t = step["target"]
                hit = page.evaluate(RESOLVE_JS, t)
                if not hit:
                    what = ([f"shows {', '.join(t['files'])}"] if t["files"] else []) + \
                           ([f"has class {', '.join(t['cls'])}"] if t["cls"] else []) + \
                           ([f"has the text '{t['text']}'"] if t["text"] else [])
                    return clicks, how, (f"cannot open {step['unit']}: no element on {url} "
                                         f"{' or '.join(what) or 'matches'} (trigger \"{step['trigger']}\"); "
                                         f"pass {click_hint(step)}")
                try:
                    page.click(hit["selector"], timeout=5000)
                except Exception as e:
                    return clicks, how, (f"cannot open {step['unit']}: clicking {hit['selector']} failed "
                                         f"({str(e).splitlines()[0]}); pass {click_hint(step)}")
                clicks.append(hit["selector"])
                how.append(f"{step['unit']}: --click '{hit['selector']}' (by {hit['how']}"
                           + (f", closest of {hit['count']}" if hit["count"] > 1 else "")
                           + (f", {hit['dist']}px from the PSD box" if t["box"] else "") + ")")
                page.wait_for_timeout(300)
            if plan["selector"]:
                try:
                    page.wait_for_selector(plan["selector"], state="visible", timeout=max(wait, 3000))
                except Exception:
                    return clicks, how, (f"cannot open {plan['unit']}: {plan['selector']} did not appear after clicking "
                                         f"{', '.join(clicks) or 'nothing'}: the trigger is not wired (store flag / show "
                                         f"call) or opens something else; pass {click_hint(plan['opens'][-1])}"
                                         if plan["opens"] else f"cannot open {plan['unit']}: {plan['selector']} not on the page")
        finally:
            browser.close()
    return clicks, how, None


def summary_row(unit: str, report: dict | None = None, skipped: str | None = None) -> dict:
    if report is None:
        return {"unit": unit, "mismatch": "-", "texts": "-", "images": "-", "viewports": "-",
                "note": f"skipped: {skipped}"}
    t, i, v = report["texts"], report["images"], report["viewports"]
    return {"unit": unit, "mismatch": f"{report['overall_mismatch_pct']:.2f}%",
            "texts": f"{sum(1 for x in t if x['issues'])}/{len(t)}" if t else "-",
            "images": f"{sum(1 for x in i if x['issues'])}/{len(i)}" if i else "-",
            "viewports": f"{sum(1 for x in v if x['issues'] or x['texts'] or x['images'])}/{len(v)}" if v else "-",
            "note": report.get("report", "")}


def summary_table(rows: list[dict]) -> str:
    lines = ["| unit | mismatch | texts off | images off | viewport problems | report |", "|---|---|---|---|---|---|"]
    lines += [f"| {r['unit']} | {r['mismatch']} | {r['texts']} | {r['images']} | {r['viewports']} | {r['note']} |"
              for r in rows]
    return "\n".join(lines) + "\n"
