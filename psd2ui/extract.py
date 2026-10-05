"""Stage 1 — extract: layer tree + text styles + exact reference render.

Writes, per screen (artboard, or the whole canvas when there are none):
  <out>/<screen>/reference.png   the design as Photoshop renders it (visible layers)
  <out>/<screen>/sections/*.png  reference crops of each visible top-level node (for zooming in)
  <out>/<screen>/spec.md         compact layer outline for reading
  <out>/spec.json                full machine-readable tree for all screens
Coordinates are PSD px relative to the screen's top-left corner.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import numpy as np
from psd_tools.constants import Tag

from . import psd as psdlib
from . import render
from .cache import RenderCache, cached_render


KIND_SHORT = {"smartobject": "smart", "pixel": "pixel", "type": "text", "group": "group",
              "shape": "shape", "artboard": "artboard", "solidcolorfill": "fill",
              "gradientfill": "gradient", "patternfill": "pattern"}


def node(layer, scr: psdlib.Screen, g_angle: float, overlay: str | None = None) -> dict:
    """overlay: colour of the nearest ancestor group's ColorOverlay, which repaints descendant text."""
    x0, y0, x1, y1 = layer.bbox
    d: dict = {
        "id": layer.layer_id,
        "name": layer.name,
        "kind": layer.kind,
        "visible": bool(layer.visible),
    }
    if x1 > x0 and y1 > y0:
        d.update(x=x0 - scr.x, y=y0 - scr.y, w=x1 - x0, h=y1 - y0)
    if layer.opacity < 255:
        d["opacity"] = round(layer.opacity / 255, 2)
    blend = layer.blend_mode.name
    if blend not in psdlib.NORMAL_BLENDS:
        d["blend"] = blend.lower()
    if layer.clipping:
        d["clipped"] = True
    if layer.has_mask():
        d["mask"] = True
    if layer.kind in psdlib.ADJUSTMENT_KINDS:
        d["adjustment"] = True
    is_text = layer.kind == "type"
    fx = psdlib.effects(layer, g_angle, is_text=is_text)
    if fx:
        d["effects"] = fx
    if is_text:
        try:
            d["text"] = psdlib.text_info(layer, g_angle, overlay)
        except Exception as e:  # malformed engine data: keep the layer, flag it
            d["text_error"] = str(e)
        tr = d.get("text", {}).get("transform")
        fr = psdlib.text_frame(layer, tr["matrix"]) if tr else None
        if fr:  # unrotated ink box + pivot, screen px: what the HTML text is laid out at before its CSS transform
            tr["origin"] = [round(fr["origin"][0] - scr.x, 2), round(fr["origin"][1] - scr.y, 2)]
            tr["box"] = [round(fr["box"][0] - scr.x, 2), round(fr["box"][1] - scr.y, 2), *fr["box"][2:]]
    if layer.kind in ("shape", "solidcolorfill"):
        try:
            soco = layer.tagged_blocks.get_data(Tag.SOLID_COLOR_SHEET_SETTING)
            if soco is not None:
                d["fill"] = psdlib.rgb_hex(soco.get(b"Clr "))
        except Exception:
            pass
        for o in getattr(layer, "origination", None) or []:
            radii = getattr(o, "radii", None)
            if radii:
                r = [round(psdlib.num(radii.get(k, 0)), 1) for k in (b"topLeft", b"topRight", b"bottomRight", b"bottomLeft")]
                d["radius"] = r[0] if len(set(r)) == 1 else r
    if layer.is_group():
        own = next((e["color"] for e in fx if e["type"] == "ColorOverlay" and e.get("color")), None)
        d["children"] = [node(c, scr, g_angle, own or overlay) for c in reversed(list(layer))]  # top-most first
    return d


def fmt_line(d: dict, depth: int) -> list[str]:
    kind = KIND_SHORT.get(d["kind"], d["kind"])
    parts = [("  " * depth) + "- " + ("(hidden) " if not d["visible"] else "") + f"#{d['id']} {kind} \"{d['name']}\""]
    if "x" in d:
        parts.append(f"@{d['x']},{d['y']} {d['w']}x{d['h']}")
    flags = []
    for k in ("opacity", "blend"):
        if k in d:
            flags.append(f"{k}={d[k]}")
    for k in ("clipped", "mask", "adjustment"):
        if d.get(k):
            flags.append(k)
    if "fill" in d and d["fill"]:
        flags.append(f"fill={d['fill']}")
    if "radius" in d:
        flags.append(f"radius={d['radius']}")
    if flags:
        parts.append("[" + " ".join(flags) + "]")
    t = d.get("text")
    if t:
        m = t["main"]
        content = t["content"][:80].replace("\n", "⏎")
        s = (f'| "{content}" {m["font"]} {m["size"]:g}px/{m["line_height"]:g}px '
             f'{t["effective_color"]} {t["align"]}')
        if m["letter_spacing_em"]:
            s += f" ls={m['letter_spacing_em']}em"
        if m["uppercase"]:
            s += " UPPER"
        if m["faux_bold"]:
            s += " faux-bold"
        if t.get("gradient"):
            s += f" gradient={t['gradient']}"
        if t.get("runs"):
            s += f" ({len(t['runs'])} style runs)"
        if t.get("warp"):
            s += f" warp={t['warp']['style']} (baked into an image)"
        if t.get("transform"):
            s += f" rotate={t['transform']['rotation_deg']:g}° skew={t['transform']['skew_deg']:g}°"
        parts.append(s)
    for e in d.get("effects", []):
        if e["type"] == "ColorOverlay" and t:
            continue
        css = e.get("css")
        parts.append(f"| fx {e['type']}" + (f": {css}" if css else " (bake into image)"))
    line = " ".join(parts)
    out = [line]
    for c in d.get("children", []):
        out.extend(fmt_line(c, depth + 1))
    return out


def walk(nodes):
    for n in nodes:
        yield n
        yield from walk(n.get("children", []))


def reference_image(psd, psd_path: Path, renderer: str, log, cache_root: Path | None = None) -> tuple:
    """Full-canvas RGBA reference + its source. Photoshop's live render is the ground truth: the
    composite embedded in the file can be stale (seen on real event PSDs)."""
    embedded = psd.topil()
    embedded = embedded.convert("RGBA") if embedded is not None else None
    if renderer == "photoshop":
        job = {"hide": [], "show": []}
        rc = RenderCache(cache_root, psd_path, renderer) if cache_root else None
        render_fn = lambda js: render.render("photoshop", psd_path, psd, js)  # noqa: E731
        live = next(iter(cached_render(render_fn, rc, [job]) if rc else render_fn([job])))[1]
        if isinstance(live, str):
            raise render.RenderError(f"reference render failed: {live}")
        if embedded is not None and embedded.size == live.size:
            d = np.abs(np.asarray(embedded.convert("RGB"), np.int16) - np.asarray(live.convert("RGB"), np.int16)).max(axis=2)
            stale = float((d > 40).mean() * 100)
            if stale > 0.5:
                log(f"note: the composite saved inside the PSD differs from Photoshop's live render on {stale:.1f}% "
                    "of pixels (stale save); using the live render")
        return live, "photoshop"
    if embedded is None:
        raise render.RenderError("PSD has no embedded composite (saved without 'Maximize PSD compatibility') "
                                 "and Photoshop is not available to render it")
    return embedded, "embedded composite"


def run(psd_path: Path, psd, out: Path, renderer: str, artboards: list[str] | None = None, log=print) -> dict:
    g_angle = psdlib.global_angle(psd)
    scr_all = psdlib.screens(psd, psd_path.stem)
    if artboards:
        scr_all = [s for s in scr_all if s.name in artboards or s.slug in artboards]
        if not scr_all:
            raise SystemExit(f"no artboard named {artboards}; available: {[s.name for s in psdlib.screens(psd)]}")

    merged, source = reference_image(psd, psd_path, renderer, log, out)
    spec = {"psd": str(psd_path), "canvas": {"w": psd.width, "h": psd.height}, "global_angle": g_angle,
            "reference_source": source, "screens": []}
    for scr in scr_all:
        sdir = out / scr.slug
        (sdir / "sections").mkdir(parents=True, exist_ok=True)
        ref = merged.crop((scr.x, scr.y, scr.x + scr.w, scr.y + scr.h))
        ref.save(sdir / "reference.png")

        if scr.layer_id is None:
            roots = list(psd)
        else:
            roots = list(next(l for l in psd if l.layer_id == scr.layer_id))
        tree = [node(l, scr, g_angle) for l in reversed(roots)]
        spec["screens"].append({"name": scr.name, "slug": scr.slug, "artboard_id": scr.layer_id,
                                "origin": [scr.x, scr.y], "w": scr.w, "h": scr.h,
                                "reference": str(sdir / "reference.png"), "layers": tree})

        section_files = []
        for n in tree:
            if not n["visible"] or "x" not in n:
                continue
            x0, y0 = max(0, n["x"] - 8), max(0, n["y"] - 8)
            x1, y1 = min(scr.w, n["x"] + n["w"] + 8), min(scr.h, n["y"] + n["h"] + 8)
            if x1 - x0 < 8 or y1 - y0 < 8:
                continue
            f = sdir / "sections" / f"{n['id']}_{psdlib.slugify(n['name'])}.png"
            ref.crop((x0, y0, x1, y1)).save(f)
            section_files.append(f.name)

        nodes = list(walk(tree))
        texts = [n for n in nodes if n.get("text")]
        fonts = Counter(n["text"]["main"]["font"] for n in texts)
        colors = Counter(n["text"]["effective_color"] for n in texts)
        sizes = Counter(round(n["text"]["main"]["size"]) for n in texts)
        lines = [
            f"# {scr.name} — {scr.w}x{scr.h}",
            "",
            f"PSD: `{psd_path}`  ",
            f"Reference: `reference.png` ({source}). Zoom crops: `sections/`.  ",
            "Coordinates: `@x,y wxh` in PSD px from the screen top-left, pixel bounds WITHOUT layer effects "
            "(shadows/glows extend further; exported asset boxes in `manifest.json` include them).  ",
            "Order: top-most layer first (same as the Photoshop Layers panel). `#id` = PSD layer id.  ",
            "Text: `font size/line-height color align`; size is the rendered px size (transform applied).",
            "",
            "## Fonts",
            *[f"- {f} ×{c} → guess {psdlib.font_guess(f)['family']} {psdlib.font_guess(f)['weight']}"
              for f, c in fonts.most_common()],
            "",
            "## Text colors",
            ", ".join(f"{c} ×{n}" for c, n in colors.most_common()) or "-",
            "",
            "## Font sizes (px)",
            ", ".join(f"{s} ×{n}" for s, n in sorted(sizes.items())) or "-",
            "",
            "## Layers",
        ]
        for n in tree:
            lines.extend(fmt_line(n, 0))
        (sdir / "spec.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        hidden = sum(1 for n in nodes if not n["visible"])
        log(f"[{scr.slug}] {scr.w}x{scr.h}: {len(nodes)} layers ({hidden} hidden), {len(texts)} text, "
            f"{len(section_files)} sections -> {sdir}/spec.md")

    (out / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"spec -> {out / 'spec.json'} (reference: {source})")
    return spec
