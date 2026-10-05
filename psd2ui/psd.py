"""PSD reading helpers (psd-tools only, no Photoshop).

Coordinates are PSD pixels. "Screen" = one artboard, or the whole canvas when the
PSD has no artboards.
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from psd_tools import PSDImage
from psd_tools.constants import Resource

logging.getLogger("psd_tools").setLevel(logging.ERROR)


ADJUSTMENT_KINDS = {
    "brightnesscontrast", "levels", "curves", "exposure", "vibrance", "huesaturation",
    "colorbalance", "blackandwhite", "photofilter", "channelmixer", "colorlookup",
    "invert", "posterize", "threshold", "selectivecolor", "gradientmap",
}
NORMAL_BLENDS = {"NORMAL", "PASS_THROUGH"}


@dataclass
class Screen:
    name: str
    slug: str
    x: int
    y: int
    w: int
    h: int
    layer_id: int | None  # artboard layer id, None = whole canvas


def open_psd(path: str | Path) -> PSDImage:
    return PSDImage.open(str(path))


def slugify(name: str) -> str:
    s = name.replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").lower()
    return s or "layer"


def screens(psd: PSDImage, default_name: str = "screen") -> list[Screen]:
    boards = [l for l in psd if l.kind == "artboard"]
    if not boards:
        return [Screen(default_name, slugify(default_name), 0, 0, psd.width, psd.height, None)]
    out, used = [], set()
    for b in boards:
        x0, y0, x1, y1 = b.bbox
        slug = slugify(b.name)
        n = 2
        base = slug
        while slug in used:
            slug = f"{base}_{n}"
            n += 1
        used.add(slug)
        out.append(Screen(b.name, slug, x0, y0, x1 - x0, y1 - y0, b.layer_id))
    return out


def screen_of(layer, scr: list[Screen]) -> Screen:
    """Screen that owns a layer (its artboard ancestor), or the only/first screen."""
    node = layer
    while node is not None and getattr(node, "parent", None) is not None:
        if node.kind == "artboard":
            for s in scr:
                if s.layer_id == node.layer_id:
                    return s
        node = node.parent
    return scr[0]


def index_layers(psd: PSDImage) -> dict[int, object]:
    return {l.layer_id: l for l in psd.descendants()}


def ancestors(layer) -> list:
    out = []
    p = layer.parent
    while p is not None and p.parent is not None:  # stop before PSDImage root
        out.append(p)
        p = p.parent
    return out


def effectively_visible(layer) -> bool:
    return layer.visible and all(a.visible for a in ancestors(layer))


def num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(getattr(v, "value", 0.0))


def rgb_hex(desc) -> str | None:
    """psd-tools colour descriptor ({b'Rd  ', b'Grn ', b'Bl  '}) -> #rrggbb."""
    if desc is None:
        return None
    try:
        r, g, b = (num(desc[k]) for k in (b"Rd  ", b"Grn ", b"Bl  "))
    except (KeyError, TypeError):
        return None
    return "#%02x%02x%02x" % tuple(max(0, min(255, round(c))) for c in (r, g, b))


def rgba(hex_: str, alpha: float) -> str:
    r, g, b = (int(hex_[i:i + 2], 16) for i in (1, 3, 5))
    if alpha >= 0.999:
        return hex_
    return f"rgba({r}, {g}, {b}, {alpha:.2f})"


def global_angle(psd: PSDImage) -> float:
    try:
        return float(psd.image_resources.get_data(Resource.GLOBAL_ANGLE))
    except Exception:
        return 90.0


def _gradient_css(eff, is_text: bool) -> str | None:
    g = getattr(eff, "gradient", None)
    if g is None:
        return None
    try:
        stops = g[b"Clrs"]
    except (KeyError, TypeError):
        return None
    parts = []
    for st in stops:
        c = rgb_hex(st.get(b"Clr "))
        loc = num(st.get(b"Lctn", 0)) / 4096 * 100
        if c:
            parts.append((loc, c))
    if not parts:
        return None
    if getattr(eff, "reversed", False):
        parts = [(100 - l, c) for l, c in reversed(parts)]
    angle = num(getattr(eff, "angle", 90))
    css = f"linear-gradient({round(90 - angle) % 360}deg, " + ", ".join(f"{c} {l:.0f}%" for l, c in parts) + ")"
    return css


def effects(layer, g_angle: float, is_text: bool) -> list[dict]:
    """Enabled layer effects with CSS equivalents where one exists."""
    if not layer.has_effects():
        return []
    out = []
    for e in layer.effects:
        if not getattr(e, "enabled", True):
            continue
        kind = e.__class__.__name__
        d: dict = {"type": kind}
        color = rgb_hex(getattr(e, "color", None)) if hasattr(e, "color") else None
        opacity = num(getattr(e, "opacity", 100)) / 100
        blend = getattr(e, "blend_mode", None)
        if isinstance(blend, bytes):
            blend = blend.decode(errors="ignore")
        if blend and blend not in ("normal", "Nrml"):
            d["blend"] = str(blend)
        if color:
            d["color"] = color
        d["opacity"] = round(opacity, 2)
        if kind in ("DropShadow", "InnerShadow"):
            ang = g_angle if getattr(e, "use_global_light", False) else num(e.angle)
            dist, size, choke = num(e.distance), num(e.size), num(getattr(e, "choke", 0))
            dx = round(-math.cos(math.radians(ang)) * dist, 1)
            dy = round(math.sin(math.radians(ang)) * dist, 1)
            blur = round(size * (1 - choke / 100), 1)
            spread = round(size * choke / 100, 1)
            d.update(angle=ang, distance=dist, size=size, spread_pct=choke)
            c = rgba(color or "#000000", opacity)
            if kind == "DropShadow":
                d["css"] = (f"text-shadow: {dx}px {dy}px {blur}px {c}" if is_text
                            else f"filter: drop-shadow({dx}px {dy}px {blur}px {c})")
                if spread and is_text:
                    d["note"] = f"spread {spread}px not expressible in text-shadow"
            else:
                d["css"] = None if is_text else f"box-shadow: inset {dx}px {dy}px {blur}px {spread}px {c}"
        elif kind == "Stroke":
            size = num(e.size)
            pos = getattr(e, "position", None)
            pos = pos.decode(errors="ignore") if isinstance(pos, bytes) else str(pos)
            d.update(size=size, position=pos)
            fill = getattr(e, "fill_type", None)
            fill = fill.decode(errors="ignore") if isinstance(fill, bytes) else str(fill)
            if "Grdn" in fill or "gradient" in fill.lower():
                d["gradient"] = _gradient_css(e, is_text)
            c = rgba(color or "#000000", opacity)
            if is_text:
                w = size * 2 if "Out" in pos else size
                d["css"] = f"-webkit-text-stroke: {w:g}px {c}; paint-order: stroke fill"
            else:
                d["css"] = f"outline/border {size:g}px {c} ({pos})"
        elif kind == "OuterGlow":
            size = num(e.size)
            d["size"] = size
            c = rgba(color or "#ffffff", opacity)
            d["css"] = f"text-shadow: 0 0 {size:g}px {c}" if is_text else f"filter: drop-shadow(0 0 {size:g}px {c})"
        elif kind == "ColorOverlay":
            d["css"] = f"color: {color}" if is_text else None
        elif kind == "GradientOverlay":
            grad = _gradient_css(e, is_text)
            d["gradient"] = grad
            if grad:
                d["css"] = (f"background: {grad}; -webkit-background-clip: text; color: transparent"
                            if is_text else f"background: {grad}")
        else:
            d["css"] = None  # bevel, satin, inner glow, pattern overlay: bake into image
        out.append(d)
    return out


WEIGHTS = [
    ("extralight", 200), ("ultralight", 200), ("thin", 100), ("hairline", 100), ("light", 300),
    ("regular", 400), ("book", 400), ("normal", 400), ("roman", 400), ("medium", 500),
    ("semibold", 600), ("demibold", 600), ("demi", 600), ("extrabold", 800), ("ultrabold", 800),
    ("heavy", 800), ("bold", 700), ("black", 900), ("ultra", 900),
]


def font_guess(postscript: str) -> dict:
    """'CruyffSansVN-Medium' -> family CruyffSansVN, weight 500. Verify against the project's @font-face."""
    fam, _, style = postscript.rpartition("-")
    if not fam:
        fam, style = postscript, ""
    s = style.lower()
    italic = "italic" in s or "oblique" in s
    s = s.replace("italic", "").replace("oblique", "")
    weight = 400
    for key, w in WEIGHTS:
        if key in s:
            weight = w
            break
    return {"family": fam, "weight": weight, "italic": italic}


def _merge(base: dict, over: dict) -> dict:
    m = dict(base)
    m.update(over)
    return m


def _s(v) -> str:
    """psd-tools engine-data String -> plain str."""
    return str(getattr(v, "value", v)).strip("\x00")


TRANSFORM_MIN_DEG = 0.5  # rotation / skew below this stays plain text


def text_transform(layer) -> dict | None:
    """Rotation / skew of a text layer's transform, None when near-identity (|rotation| and |skew| < 0.5°).
    matrix = CSS matrix(a, b, c, d) with the uniform scale (already in the font size) divided out."""
    a, b, c, d = (float(v) for v in layer.transform[:4])
    s = math.sqrt(abs(a * d - b * c)) or 1.0
    a, b, c, d = a / s, b / s, c / s, d / s
    rotation = math.degrees(math.atan2(b, a))
    skew = math.degrees(math.atan2(a * c + b * d, a * d - b * c))
    if abs(rotation) < TRANSFORM_MIN_DEG and abs(skew) < TRANSFORM_MIN_DEG:
        return None
    return {"matrix": [round(v, 5) for v in (a, b, c, d)], "rotation_deg": round(rotation, 2),
            "skew_deg": round(skew, 2)}


def text_warp(layer) -> dict | None:
    """Photoshop Warp Text (arc, flag, …) of a text layer, None when there is none or it distorts nothing."""
    w = getattr(layer, "warp", None)
    if w is None:
        return None
    style = getattr(w.get(b"warpStyle"), "enum", w.get(b"warpStyle")) or b""
    style = (style.decode("latin-1") if isinstance(style, bytes) else str(style)).removeprefix("warp")
    vals = {k: round(num(w.get(key, 0)), 1) for k, key in (("bend", b"warpValue"), ("horizontal", b"warpPerspective"),
                                                            ("vertical", b"warpPerspectiveOther"))}
    if not style or style.lower() == "none" or not any(vals.values()):
        return None
    return {"style": style[0].lower() + style[1:], **{k: v for k, v in vals.items() if v}}


def text_frame(layer, matrix: list[float]) -> dict | None:
    """Where the text sits before its transform: the layer's pixels mapped back through matrix around the centre of
    its ink box. origin = that centre (the CSS transform-origin), box = unrotated ink box [x, y, w, h]; canvas px.
    None when the layer has no pixels to measure."""
    import numpy as np
    x0, y0, x1, y1 = layer.bbox
    if x1 <= x0 or y1 <= y0:
        return None
    im = layer.topil()
    if im is None or "A" not in im.getbands():
        return None
    ys, xs = np.nonzero(np.asarray(im.getchannel("A")) > 0)
    if not len(xs):
        return None
    a, b, c, d = matrix
    det = a * d - b * c
    if abs(det) < 1e-6:
        return None
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    px, py = xs + x0 + 0.5 - cx, ys + y0 + 0.5 - cy  # pixel centres relative to the pivot
    ux, uy = (d * px - c * py) / det, (-b * px + a * py) / det
    fx0, fy0 = float(ux.min()) - 0.5 + cx, float(uy.min()) - 0.5 + cy
    fx1, fy1 = float(ux.max()) + 0.5 + cx, float(uy.max()) + 0.5 + cy
    return {"origin": [round(cx, 2), round(cy, 2)],
            "box": [round(fx0, 2), round(fy0, 2), round(fx1 - fx0, 2), round(fy1 - fy0, 2)]}


def text_info(layer, g_angle: float, inherited_overlay: str | None = None) -> dict:
    """inherited_overlay: colour of the nearest ancestor group's ColorOverlay (it repaints the text)."""
    ed = layer.engine_dict
    rd = layer.resource_dict
    fonts = [_s(f["Name"]) for f in rd["FontSet"]]
    a, b, c, d_, _, _ = (float(v) for v in layer.transform)
    scale = math.sqrt(abs(a * d_ - b * c)) or 1.0
    default_style = {}
    try:
        default_style = dict(rd["StyleSheetSet"][0]["StyleSheetData"])
    except (KeyError, IndexError, TypeError):
        pass
    raw = _s(ed["Editor"]["Text"])
    runs_src = ed["StyleRun"]["RunArray"]
    lens = [int(n) for n in ed["StyleRun"]["RunLengthArray"]]
    runs, pos = [], 0
    for r, n in zip(runs_src, lens):
        st = _merge(default_style, dict(r["StyleSheet"]["StyleSheetData"]))
        seg = raw[pos:pos + n]
        pos += n
        size = float(st.get("FontSize", 12)) * scale
        auto = bool(st.get("AutoLeading", True))
        lead = size * 1.2 if auto else float(st.get("Leading", size)) * scale
        fill = st.get("FillColor", {}).get("Values", [1, 0, 0, 0])
        col = "#%02x%02x%02x" % tuple(round(float(v) * 255) for v in list(fill)[1:4])
        ps = fonts[int(st.get("Font", 0))] if fonts else "?"
        caps = int(st.get("FontCaps", 0))
        style = {
            "font": ps,
            **font_guess(ps),
            "size": round(size, 2),
            "line_height": round(lead, 2),
            "color": col,
            "letter_spacing_em": round(float(st.get("Tracking", 0)) / 1000, 3),
            "uppercase": caps == 2,
            "small_caps": caps == 1,
            "faux_bold": bool(st.get("FauxBold", False)),
            "faux_italic": bool(st.get("FauxItalic", False)),
            "underline": bool(st.get("Underline", False)),
        }
        text = seg.replace("\r", "\n")
        if runs and {k: v for k, v in runs[-1].items() if k != "text"} == style:
            runs[-1]["text"] += text
        else:
            runs.append({"text": text, **style})
    runs = [r for r in runs if r["text"].strip()] or runs[:1]
    align = "left"
    try:
        j = int(ed["ParagraphRun"]["RunArray"][0]["ParagraphSheet"]["Properties"].get("Justification", 0))
        align = {0: "left", 1: "right", 2: "center"}.get(j, "justify")
    except (KeyError, IndexError, TypeError):
        pass
    fx = effects(layer, g_angle, is_text=True)
    overlay = next((e for e in fx if e["type"] == "ColorOverlay"), None)
    gradient = next((e for e in fx if e["type"] == "GradientOverlay"), None)
    main = max(runs, key=lambda r: len(r["text"].strip()))
    info = {
        "content": raw.rstrip("\r\n").replace("\r", "\n"),
        "align": align,
        "main": {k: v for k, v in main.items() if k != "text"},
        "runs": runs if len(runs) > 1 else [],
        "effective_color": overlay["color"] if overlay else (inherited_overlay or main["color"]),
        "gradient": gradient.get("gradient") if gradient else None,
    }
    tr = text_transform(layer)
    if tr:
        info["transform"] = tr
    warp = text_warp(layer)
    if warp:
        info["warp"] = warp
    return info
