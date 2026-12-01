"""Visuals CSS can draw (solid / gradient fills, borders, rounded corners, shadows) as CSS boxes instead of images.

Three sources of a candidate:
  - shape: a Rectangle / RoundedRectangle / Ellipse shape layer (or a plain axis-aligned rectangular path) read from
    its vector data: fill (solid or gradient), vector stroke (inside / center / outside), opacity, fill opacity and
    the layer effects CSS has (Stroke, Color / Gradient Overlay, Drop Shadow, Outer Glow, Inner Shadow, Inner Glow)
  - fill: a Solid Color / Gradient fill layer (a flat or gradient full-screen background)
  - pixels: the rendered pixels of any image are a flat colour or a linear gradient (fitted along x, y or the
    designer's gradient angle) inside a rectangle / rounded rectangle / ellipse, optionally with a flat border ring
    (designer-rasterized panels, bars, dividers)

A candidate only becomes CSS when Chromium draws it like Photoshop rendered the layer (`Verifier`): mean channel
difference <= MEAN_TOL levels over the painted area (composited over black and over white, so alpha counts) and no
3x3 pixel region off by more than PIXEL_TOL levels. Otherwise the layer stays an image.
"""

from __future__ import annotations

import math

import numpy as np

from . import psd as P

MEAN_TOL = 2.0    # mean channel difference (levels) over the painted area
PIXEL_TOL = 24    # a pixel is "off" above this; a 3x3 block of off pixels rejects the candidate
LINE_PX, LINE_TOL = 16, 32  # 1 px lines of 16 px that differ (see _line_off)
FIT_TOL = 2.0     # pixel fit: 99th percentile of the residual (levels)
FIT_MAX = 8.0     # pixel fit: largest residual of a fully covered pixel (a missed 1 px border is far above)
STOP_TOL = 1.0    # gradient stops: max deviation of the piecewise-linear profile (levels)
MIN_AREA = 16


# ------------------------------------------------------------------------------------------------ descriptors

def _enum(v) -> str:
    e = getattr(v, "enum", v)
    return e.decode(errors="ignore") if isinstance(e, bytes) else str(e)


def _get(d, key: bytes, default=None):
    try:
        v = d.get(key, default)
    except AttributeError:
        return default
    return default if v is None else v


def _rgb(desc) -> tuple[float, float, float] | None:
    try:
        return tuple(max(0.0, min(255.0, P.num(desc[k]))) for k in (b"Rd  ", b"Grn ", b"Bl  "))
    except (KeyError, TypeError):
        return None


def css_color(rgb, alpha: float = 1.0) -> str:
    r, g, b = (int(round(c)) for c in rgb)
    if alpha >= 0.9995:
        return "#%02x%02x%02x" % (r, g, b)
    return f"rgba({r}, {g}, {b}, {f'{max(0.0, alpha):.3f}'.rstrip('0').rstrip('.') or '0'})"


def _num_css(v: float) -> str:
    return f"{round(v, 2) + 0.0:g}"  # + 0.0: no "-0"


# ------------------------------------------------------------------------------------------------ gradients

def gradient_stops(grad) -> list[tuple[float, tuple[float, float, float], float]] | None:
    """Photoshop gradient (b'Grad': colour + transparency stops, 0..4096) -> [(position 0..1, rgb, alpha)] at the
    union of the stop locations; a midpoint other than 50% adds the half-way stop there. None for noise gradients,
    non-RGB stop colours or no stops."""
    if grad is None or _enum(_get(grad, b"GrdF", b"CstS")) not in ("CstS", "CustomStops"):
        return None

    def stops(key, value):
        out = []
        for s in _get(grad, key, []) or []:
            v = value(s)
            if v is None:
                return None
            out.append((P.num(_get(s, b"Lctn", 0)) / 4096, v, P.num(_get(s, b"Mdpn", 50)) / 100))
        out.sort(key=lambda s: s[0])
        return out

    cs = stops(b"Clrs", lambda s: _rgb(_get(s, b"Clr ")))
    ts = stops(b"Trns", lambda s: P.num(_get(s, b"Opct", 100)) / 100)
    if not cs:
        return None
    ts = ts or [(0.0, 1.0, 0.5), (1.0, 1.0, 0.5)]

    def with_mids(st, mix):
        out = [st[0][:2]]
        for (l0, v0, _), (l1, v1, m1) in zip(st, st[1:]):
            # Photoshop stores a segment's midpoint on its end stop
            if abs(m1 - 0.5) > 0.005 and l1 > l0:
                out.append((l0 + (l1 - l0) * m1, mix(v0, v1, 0.5)))
            out.append((l1, v1))
        return out

    mix_c = lambda a, b, t: tuple(x + (y - x) * t for x, y in zip(a, b))  # noqa: E731
    mix_a = lambda a, b, t: a + (b - a) * t  # noqa: E731
    cs2, ts2 = with_mids(cs, mix_c), with_mids(ts, mix_a)

    def at(st, pos, mix):
        if pos <= st[0][0]:
            return st[0][1]
        for (l0, v0), (l1, v1) in zip(st, st[1:]):
            if pos <= l1:
                return mix(v0, v1, 0.0 if l1 <= l0 else (pos - l0) / (l1 - l0))
        return st[-1][1]

    locs = sorted({round(l, 6) for l, _ in cs2 + ts2})
    return [(l, at(cs2, l, mix_c), at(ts2, l, mix_a)) for l in locs]


def _stops_css(stops, alpha_scale: float = 1.0) -> str:
    return ", ".join(f"{css_color(c, a * alpha_scale)} {_num_css(p)}%" for p, c, a in stops)


def gradient_css(desc, w: float, h: float, alpha_scale: float = 1.0) -> str | None:
    """A Photoshop gradient (fill layer, shape gradient fill, Gradient Overlay: b'Grad' b'Type' b'Angl' b'Rvrs'
    b'Scl ' b'Ofst') over a w x h box -> CSS linear-gradient / radial-gradient, or None (angle / reflected / diamond
    gradients, noise gradients, non-RGB colours).

    Linear: Photoshop angle θ (counter-clockwise, 0 = left to right) is CSS 90 - θ; the gradient line runs through the
    box centre shifted by the offset (b'Ofst', % of the box) and is `scale` times the CSS gradient line, so a stop at
    location l sits at 50 + (l - 50) * scale + 100 * (offset · direction) / line length (%). Reverse flips the stops.
    Radial: a circle of radius scale * half the box diagonal around the (offset) centre."""
    stops = gradient_stops(_get(desc, b"Grad"))
    if not stops:
        return None
    kind = _enum(_get(desc, b"Type", b"Lnr "))
    if _get(desc, b"Rvrs", False):
        stops = [(1 - p, c, a) for p, c, a in reversed(stops)]
    scale = P.num(_get(desc, b"Scl ", 100)) / 100
    off = _get(desc, b"Ofst")
    ox = P.num(_get(off, b"Hrzn", 0)) / 100 * w if off is not None else 0.0
    oy = P.num(_get(off, b"Vrtc", 0)) / 100 * h if off is not None else 0.0
    if kind in ("Lnr ", "Linear", "linear"):
        a = (90 - P.num(_get(desc, b"Angl", 90))) % 360
        ux, uy = math.sin(math.radians(a)), -math.cos(math.radians(a))
        length = abs(w * ux) + abs(h * uy)
        if length <= 0:
            return None
        shift = (ox * ux + oy * uy) / length
        pos = [(50 + (p - 0.5) * 100 * scale + 100 * shift, c, al) for p, c, al in stops]
        return f"linear-gradient({_num_css(a)}deg, {_stops_css(pos, alpha_scale)})"
    if kind in ("Rdl ", "Radial", "radial"):
        r = scale * math.hypot(w, h) / 2
        pos = [(p * 100, c, al) for p, c, al in stops]
        return (f"radial-gradient(circle {_num_css(r)}px at {_num_css(w / 2 + ox)}px {_num_css(h / 2 + oy)}px, "
                f"{_stops_css(pos, alpha_scale)})")
    return None


# ------------------------------------------------------------------------------------------------ shapes

SHAPE_KINDS = ("Rectangle", "RoundedRectangle", "Ellipse")


def _rect_path(layer, cw: int, ch: int) -> tuple[float, float, float, float] | None:
    """Bounds of a vector mask that is one closed axis-aligned rectangle without curves."""
    vm = getattr(layer, "vector_mask", None)
    if vm is None or vm.inverted or vm.disabled:
        return None
    paths = list(vm.paths)
    if len(paths) != 1 or getattr(paths[0], "operation", 1) not in (1, -1) or not paths[0].is_closed():
        return None
    knots = list(paths[0])
    if len(knots) != 4:
        return None
    if any(k.anchor != k.leaving or k.anchor != k.preceding for k in knots):
        return None
    ys = sorted({round(k.anchor[0] * ch, 3) for k in knots})
    xs = sorted({round(k.anchor[1] * cw, 3) for k in knots})
    if len(xs) != 2 or len(ys) != 2:
        return None
    return xs[0], ys[0], xs[1], ys[1]


def shape_geometry(layer, cw: int, ch: int) -> tuple[str, tuple[float, float, float, float], list[float]] | None:
    """(kind, float bounds x0 y0 x1 y1, corner radii tl tr br bl) of a rectangle / rounded rectangle / ellipse shape,
    from its live-shape data, else from a plain rectangular vector path."""
    orig = list(getattr(layer, "origination", None) or [])
    if len(orig) == 1 and type(orig[0]).__name__ in SHAPE_KINDS and not getattr(orig[0], "invalidated", False):
        o = orig[0]
        kind = type(o).__name__
        x0, y0, x1, y1 = (float(v) for v in o.bbox)
        radii = [0.0] * 4
        if kind == "RoundedRectangle":
            rd = getattr(o, "radii", None) or {}
            radii = [max(0.0, P.num(_get(rd, k, 0))) for k in (b"topLeft", b"topRight", b"bottomRight", b"bottomLeft")]
        vm = getattr(layer, "vector_mask", None)
        if vm is None or len(list(vm.paths)) != 1 or vm.inverted:
            return None
        return kind, (x0, y0, x1, y1), radii
    b = _rect_path(layer, cw, ch)
    return ("Rectangle", b, [0.0] * 4) if b else None


def shape_fill(layer):
    """("solid", rgb) | ("gradient", descriptor) | ("none", None) of a shape / fill layer, None for pattern fills
    or unknown content."""
    from psd_tools.constants import Tag
    tb = layer.tagged_blocks
    stroke = getattr(layer, "stroke", None)
    if stroke is not None and not stroke.fill_enabled:
        return "none", None
    soco = tb.get_data(Tag.SOLID_COLOR_SHEET_SETTING)
    if soco is not None:
        c = _rgb(_get(soco, b"Clr "))
        return ("solid", c) if c else None
    grad = tb.get_data(Tag.GRADIENT_FILL_SETTING)
    if grad is not None:
        return "gradient", grad
    if tb.get_data(Tag.PATTERN_FILL_SETTING) is not None:
        return None
    vscg = tb.get_data(Tag.VECTOR_STROKE_CONTENT_DATA)
    if vscg is not None:
        if _get(vscg, b"Grad") is not None:
            return "gradient", vscg
        c = _rgb(_get(vscg, b"Clr "))
        return ("solid", c) if c else None
    return None


def _blend_ok(mode: str, rgb) -> bool:
    """Effects drawn over transparency the way CSS draws them: normal blend; multiply only in black, screen only in
    white (the same result as normal blend over any backdrop)."""
    if mode in ("Nrml", "normal", ""):
        return True
    if mode in ("Mltp", "multiply"):
        return rgb is not None and max(rgb) < 0.5
    if mode in ("Scrn", "screen"):
        return rgb is not None and min(rgb) > 254.5
    return False


def _linear_contour(d) -> bool:
    crv = _get(_get(d, b"TrnS"), b"Crv ")
    if crv is None:
        return True
    pts = [(P.num(_get(p, b"Hrzn", 0)), P.num(_get(p, b"Vrtc", 0))) for p in crv]
    return all(abs(x - y) < 1 for x, y in pts)


def _effect_desc(e):
    return getattr(e, "descriptor", None) if hasattr(type(e), "descriptor") else getattr(e, "value", None)


def _layer_mask_ok(layer) -> bool:
    """No raster layer mask hides part of the layer."""
    if not layer.has_mask():
        return True
    m = layer.mask
    if m.disabled:
        return True
    return m.background_color == 255 and not (m.width and m.height)


def _blend_mode(layer) -> str:
    return str(getattr(layer.blend_mode, "name", layer.blend_mode)).upper()


def shape_css(layer, g_angle: float, cw: int, ch: int) -> dict | None:
    """{"box": [x, y, w, h] (PSD px), "css": {...}} for a rectangle / rounded rectangle / ellipse shape whose fill,
    stroke and effects CSS draws; None otherwise."""
    if layer.kind != "shape" or _blend_mode(layer) not in P.NORMAL_BLENDS or not _layer_mask_ok(layer):
        return None
    geo = shape_geometry(layer, cw, ch)
    fill = shape_fill(layer)
    if geo is None or fill is None:
        return None
    kind, (x0, y0, x1, y1), radii = geo
    fx0, fy0, fx1, fy1 = x0, y0, x1, y1  # Chromium draws boxes on whole pixels: edges are rounded last
    x0, y0, x1, y1 = round(x0), round(y0), round(x1), round(y1)
    w, h = x1 - x0, y1 - y0
    if w < 1 or h < 1:
        return None
    fill_op = getattr(layer, "fill_opacity", 255) / 255
    fx = [e for e in (layer.effects if layer.has_effects() else []) if getattr(e, "enabled", True)]
    css: dict = {}
    layers: list[str] = []   # CSS background layers, top first
    final: str | None = None  # bottom background colour
    if fill[0] == "solid":
        final = css_color(fill[1], fill_op)
    elif fill[0] == "gradient":
        g = gradient_css(fill[1], w, h, fill_op)
        if g is None:
            return None
        layers.append(g)

    border = None  # (width, colour, position)
    st = getattr(layer, "stroke", None)
    if st is not None and st.enabled:
        sd = layer.tagged_blocks.get_data(__import__("psd_tools.constants", fromlist=["Tag"]).Tag.VECTOR_STROKE_DATA)
        col = _rgb(_get(st.content, b"Clr ")) if hasattr(st.content, "get") else None
        mode = _enum(_get(sd, b"strokeStyleBlendMode", b"Nrml")) if sd is not None else "Nrml"
        if col is None or st.line_dash_set or mode not in ("Nrml", "normal"):
            return None
        op = P.num(_get(sd, b"strokeStyleOpacity", 100)) / 100 if sd is not None else 1.0
        pos = {"inside": "in", "center": "center", "outside": "out"}.get(str(st.line_alignment), "center")
        border = (float(st.line_width), css_color(col, op), pos)

    outer, inset = [], []  # box-shadow lists, top first
    over_color, over_grad = None, None
    for e in fx:
        name = type(e).__name__
        d = _effect_desc(e)
        if d is None:
            return None
        mode = _enum(_get(d, b"Md  ", b"Nrml"))
        col = _rgb(_get(d, b"Clr "))
        op = P.num(_get(d, b"Opct", 100)) / 100
        if name == "ColorOverlay":
            if col is None or mode != "Nrml":
                return None
            over_color = css_color(col, op)
        elif name == "GradientOverlay":
            if mode != "Nrml":
                return None
            over_grad = gradient_css(d, w, h, op)
            if over_grad is None:
                return None
        elif name == "Stroke":
            if border is not None or _enum(_get(d, b"PntT", b"SolC")) != "SolC" or col is None or mode != "Nrml":
                return None
            pos = {"OutF": "out", "InsF": "in", "CtrF": "center"}.get(_enum(_get(d, b"Styl", b"OutF")), "out")
            border = (P.num(_get(d, b"Sz  ", 1)), css_color(col, op), pos)
        elif name in ("DropShadow", "InnerShadow", "OuterGlow", "InnerGlow"):
            if not _blend_ok(mode, col) or col is None or P.num(_get(d, b"Nose", 0)) or not _linear_contour(d):
                return None
            size, choke = P.num(_get(d, b"blur", 0)), P.num(_get(d, b"Ckmt", 0)) / 100
            spread, blur = size * choke, size * (1 - choke)
            c = css_color(col, op)
            if name in ("DropShadow", "InnerShadow"):
                ang = g_angle if _get(d, b"uglg", False) else P.num(_get(d, b"lagl", 90))
                dist = P.num(_get(d, b"Dstn", 0))
                dx, dy = -math.cos(math.radians(ang)) * dist, math.sin(math.radians(ang)) * dist
                sh = f"{_num_css(dx)}px {_num_css(dy)}px {_num_css(blur)}px {_num_css(spread)}px {c}"
                (outer if name == "DropShadow" else inset).append(sh if name == "DropShadow" else "inset " + sh)
            else:
                if _enum(_get(d, b"GlwT", b"SfBL")) != "SfBL" or _get(d, b"Grad") is not None and _get(d, b"Clr ") is None:
                    return None
                if name == "InnerGlow" and _enum(_get(d, b"glwS", b"SrcE")) != "SrcE":
                    return None
                sh = f"0 0 {_num_css(blur)}px {_num_css(spread)}px {c}"
                (outer if name == "OuterGlow" else inset).append(sh if name == "OuterGlow" else "inset " + sh)
        else:  # bevel, satin, pattern overlay
            return None
    if fill_op < 0.999 and (over_color or over_grad or inset):
        return None  # fill opacity also fades the interior effects in Photoshop: not modelled

    # overlays paint over the fill: Color Overlay above Gradient Overlay
    if over_grad:
        layers.insert(0, over_grad)
    if over_color:
        if over_color.startswith("#"):
            layers, final = [], over_color
        else:
            layers.insert(0, f"linear-gradient({over_color}, {over_color})")
    bg = ", ".join(layers + ([final] if final else []))
    if bg:
        css["background"] = bg

    r = [float(v) for v in radii]
    if border is not None:
        bw, bc, pos = border
        grow = {"in": 0.0, "center": bw / 2, "out": bw}[pos]
        if grow:
            fx0, fy0, fx1, fy1 = fx0 - grow, fy0 - grow, fx1 + grow, fy1 + grow
            x0, y0 = round(fx0), round(fy0)
            w, h = round(fx1) - x0, round(fy1) - y0
            r = [v + grow if v > 0 else 0.0 for v in r]
            if bg:
                css["background-clip"] = "padding-box"
        css["border"] = f"{_num_css(bw)}px solid {bc}"
    if kind == "Ellipse":
        css["border-radius"] = "50%"
    elif any(v > 0 for v in r):
        rr = [min(v, min(w, h) / 2) for v in r]
        css["border-radius"] = (f"{_num_css(rr[0])}px" if len({round(v, 2) for v in rr}) == 1
                                else " ".join(f"{_num_css(v)}px" for v in rr))
    shadows = outer + inset
    if shadows:
        css["box-shadow"] = ", ".join(shadows)
    if layer.opacity < 255:
        css["opacity"] = round(layer.opacity / 255, 3)
    if not css.get("background") and "border" not in css and not shadows:
        return None
    return {"box": [_num(x0), _num(y0), _num(w), _num(h)], "css": css}


def _num(v: float):
    return int(v) if float(v).is_integer() else round(float(v), 2)


FILL_KINDS = ("solidcolorfill", "gradientfill")


def fill_css(layer, cw: int, ch: int) -> dict | None:
    """{"box", "css"} for a Solid Color / Gradient fill layer without vector or raster mask, effects or blending:
    it covers the whole canvas."""
    if layer.kind not in FILL_KINDS or layer.has_effects() or getattr(layer, "vector_mask", None) is not None:
        return None
    if _blend_mode(layer) not in P.NORMAL_BLENDS or not _layer_mask_ok(layer):
        return None
    fill = shape_fill(layer)
    if fill is None or fill[0] == "none":
        return None
    op = layer.opacity / 255 * getattr(layer, "fill_opacity", 255) / 255
    if fill[0] == "solid":
        bg = css_color(fill[1], op)
    else:
        bg = gradient_css(fill[1], cw, ch, op)
        if bg is None:
            return None
    return {"box": [0, 0, cw, ch], "css": {"background": bg}}


def gradient_angle(layer) -> float | None:
    """CSS angle of a fill layer's / shape's linear gradient (a direction the pixel fit tries)."""
    fill = shape_fill(layer) if layer.kind in FILL_KINDS + ("shape",) else None
    if fill and fill[0] == "gradient" and _enum(_get(fill[1], b"Type", b"Lnr ")) == "Lnr ":
        return (90 - P.num(_get(fill[1], b"Angl", 90))) % 360
    for e in (layer.effects if layer.has_effects() else []):
        if type(e).__name__ == "GradientOverlay" and getattr(e, "enabled", True):
            d = _effect_desc(e)
            if d is not None and _enum(_get(d, b"Type", b"Lnr ")) == "Lnr ":
                return (90 - P.num(_get(d, b"Angl", 90))) % 360
    return None


# ------------------------------------------------------------------------------------------------ pixel fit

def _rdp(t: np.ndarray, v: np.ndarray, tol: float) -> list[int]:
    """Indices of a piecewise-linear simplification of the profile v(t) (max deviation tol, every channel)."""
    keep = {0, len(t) - 1}
    stack = [(0, len(t) - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        span = t[j] - t[i]
        frac = (t[i + 1:j] - t[i]) / span if span > 0 else np.zeros(j - i - 1)
        line = v[i] + (v[j] - v[i]) * frac[:, None]
        dev = np.abs(v[i + 1:j] - line).max(axis=1)
        k = int(dev.argmax())
        if dev[k] > tol:
            m = i + 1 + k
            keep.add(m)
            stack += [(i, m), (m, j)]
    return sorted(keep)


def _profile(vals: np.ndarray, xs: np.ndarray, ys: np.ndarray, bw: int, bh: int, angle: float):
    """Fit vals (n, c) as a function of the position along the CSS gradient line of `angle` -> (t samples,
    profile, residual 99th percentile, mean residual)."""
    ux, uy = math.sin(math.radians(angle)), -math.cos(math.radians(angle))
    length = abs(bw * ux) + abs(bh * uy)
    t = ((xs + 0.5 - bw / 2) * ux + (ys + 0.5 - bh / 2) * uy) / length + 0.5
    nb = max(2, int(math.ceil(length)))
    idx = np.clip((t * nb).astype(int), 0, nb - 1)
    cnt = np.bincount(idx, minlength=nb)
    ok = cnt > 0
    if ok.sum() < 2:
        return None
    tm = np.bincount(idx, weights=t, minlength=nb)[ok] / cnt[ok]
    prof = np.stack([np.bincount(idx, weights=vals[:, c], minlength=nb)[ok] / cnt[ok] for c in range(vals.shape[1])], 1)
    pred = np.stack([np.interp(t, tm, prof[:, c]) for c in range(vals.shape[1])], 1)
    res = np.abs(vals - pred).max(axis=1)
    return tm, prof, float(np.percentile(res, 99)), float(res.mean()), float(res.max())


def _fit_colour(vals: np.ndarray, xs, ys, bw: int, bh: int, angles) -> tuple[str, float] | None:
    """A flat colour or linear gradient through the samples vals (n, 4: premultiplied rgb + alpha, 0..255) ->
    (CSS background, max residual) or None."""
    if len(vals) < 4:
        return None
    lo, hi = np.percentile(vals, 0.5, axis=0), np.percentile(vals, 99.5, axis=0)
    if (hi - lo).max() <= FIT_TOL and np.abs(vals - np.median(vals, axis=0)).max() <= FIT_MAX:
        m = vals.mean(axis=0)
        a = m[3] / 255
        return css_color(m[:3] / max(a, 1e-6), a), float((hi - lo).max())
    best = None
    for ang in dict.fromkeys(round(a % 360, 2) for a in angles):
        fit = _profile(vals, xs, ys, bw, bh, ang)
        if fit is None:
            continue
        tm, prof, p99, mean, mx = fit
        if p99 <= FIT_TOL and mean <= FIT_TOL / 2 and mx <= FIT_MAX and (best is None or mean < best[0]):
            best = (mean, ang, tm, prof, p99)
    if best is None:
        return None
    _, ang, tm, prof, p99 = best
    keep = _rdp(tm, prof, STOP_TOL)
    if len(keep) > 24:
        return None  # a wavy profile: an image is simpler
    pos = tm[keep].copy()
    vals_k = prof[keep].copy()
    # the samples sit at bin centres: the end stops are extended to the ends of the gradient line
    if len(keep) >= 2:
        for end, nxt, to in ((0, 1, 0.0), (-1, -2, 1.0)):
            span = pos[end] - pos[nxt]
            if span and abs(pos[end] - to) < 0.02:
                vals_k[end] = np.clip(vals_k[end] + (vals_k[end] - vals_k[nxt]) * (to - pos[end]) / span, 0, 255)
                pos[end] = to
    parts = []
    for i in range(len(keep)):
        j = i if vals_k[i, 3] > 1 else min(range(len(keep)), key=lambda k: (vals_k[k, 3] <= 1, abs(k - i)))
        a = vals_k[i, 3] / 255
        rgb = vals_k[j, :3] / max(vals_k[j, 3] / 255, 1e-6)
        parts.append(f"{css_color(np.clip(rgb, 0, 255), a)} {_num_css(pos[i] * 100)}%")
    return f"linear-gradient({_num_css(ang)}deg, {', '.join(parts)})", p99


def _corner_cov(n: int, r: float) -> np.ndarray:
    """Coverage (n x n, 4x4 supersampled) of a top-left corner rounded with radius r."""
    sub = (np.arange(n * 4) + 0.5) / 4
    x, y = np.meshgrid(sub, sub)
    inside = ~((x < r) & (y < r) & ((x - r) ** 2 + (y - r) ** 2 > r * r))
    return inside.reshape(n, 4, n, 4).mean(axis=(1, 3))


def _radius(cov: np.ndarray, corner: str, s: int, edge_a: float, edge_b: float) -> float:
    """Corner radius: a first guess from the coverage missing in the corner's s x s square (a quarter circle leaves
    r²(1 - π/4)), less what the straight edges' partial coverage accounts for; then the radius whose supersampled
    corner matches the pixels best (0.25 px steps around the guess)."""
    sq = {"tl": cov[:s, :s], "tr": cov[:s, -s:][:, ::-1], "br": cov[-s:, -s:][::-1, ::-1],
          "bl": cov[-s:, :s][::-1, :]}[corner]
    deficit = float((1 - sq).sum()) - s * (1 - edge_a) - s * (1 - edge_b)
    r0 = math.sqrt(max(deficit, 0.0) / (1 - math.pi / 4))
    if r0 < 0.5:
        return 0.0
    n = min(s, int(math.ceil(r0)) + 4)
    sub = sq[:n, :n]
    hi = min(float(s), r0 + 3)
    lo = min(math.floor(max(0.0, r0 - 3) * 4) / 4, hi)
    best = min(np.arange(lo, hi + 0.01, 0.25), key=lambda r: float(((_corner_cov(n, r) - sub) ** 2).sum()))
    return 0.0 if best < 0.75 else float(best)


def fit_pixels(im: np.ndarray, angles=()) -> dict | None:
    """A rendered image (h, w, 4 uint8, trimmed) -> {"box": [x, y, w, h] in image px, "css": {...}} when it is a flat
    colour / linear gradient (along x, y or one of `angles`, CSS degrees) inside a rectangle, rounded rectangle or
    ellipse, optionally framed by a flat border ring; None for anything else (texture, noise, glyphs, soft edges)."""
    h, w = im.shape[:2]
    if h * w < MIN_AREA:
        return None
    a = im[..., 3].astype(np.float64) / 255
    rgb = im[..., :3].astype(np.float64)
    # the centre of a shape is fully covered (pills and circles included): its alpha is the layer's
    core = a[h // 4: max(h // 4 + 1, 3 * h // 4), w // 4: max(w // 4 + 1, 3 * w // 4)]
    level = float(np.median(core))
    if level < 0.03:
        return _fit_ring_only(im)
    alpha_var = float(np.percentile(core, 97) - np.percentile(core, 3)) > 3 / 255
    # a flat colour or linear gradient has (almost) no curvature: textures, glyphs and soft art leave at once
    cpm = (rgb * a[..., None])[h // 4: max(h // 4 + 1, 3 * h // 4), w // 4: max(w // 4 + 1, 3 * w // 4)]
    for axis in (0, 1):
        if cpm.shape[axis] >= 3:
            d2 = np.abs(np.diff(cpm, n=2, axis=axis)).max(axis=2)
            if float(np.percentile(d2, 99)) > 6:
                return None
    ellipse = False
    if alpha_var:  # transparency changes inside: the alpha is part of the gradient, the box is the whole image
        cov = np.ones_like(a)
        x0, y0, x1, y1 = 0, 0, w, h
    else:
        cov = np.clip(a / level, 0, 1)
        el = (1 - math.pi / 4) * w * h
        # an ellipse leaves 1 - π/4 of its box uncovered (no edge trimming: its sides are all curve)
        ellipse = min(w, h) >= 6 and abs(float((1 - cov).sum()) - el) <= 0.06 * el

        def edge(line):  # the central eighth: a pill's flat sides are short
            n = len(line)
            return float(np.median(line[n // 2 - n // 16: n // 2 + n // 16 + 1]))
        x0, y0, x1, y1 = 0, 0, w, h
        if not ellipse:
            if w > 2 and edge(cov[:, 0]) < 0.5:
                x0 = 1
            if w > 2 and edge(cov[:, -1]) < 0.5:
                x1 = w - 1
            if h > 2 and edge(cov[0, :]) < 0.5:
                y0 = 1
            if h > 2 and edge(cov[-1, :]) < 0.5:
                y1 = h - 1
    bw, bh = x1 - x0, y1 - y0
    if bw < 1 or bh < 1 or bw * bh < MIN_AREA:
        return None
    c = cov[y0:y1, x0:x1]
    css: dict = {}
    radius_css = None
    rc = 1
    if ellipse:
        radius_css = "50%"
    elif not alpha_var and min(bw, bh) >= 4:
        edges = [float(np.median(c[0, bw // 4: 3 * bw // 4 + 1])), float(np.median(c[:, -1][bh // 4: 3 * bh // 4 + 1])),
                 float(np.median(c[-1, bw // 4: 3 * bw // 4 + 1])), float(np.median(c[:, 0][bh // 4: 3 * bh // 4 + 1]))]
        s = min(bw, bh) // 2
        top, right, bottom, left = edges
        r = [_radius(c, "tl", s, top, left), _radius(c, "tr", s, top, right),
             _radius(c, "br", s, bottom, right), _radius(c, "bl", s, bottom, left)]
        if any(r):
            r = [min(v, min(bw, bh) / 2) for v in r]
            radius_css = (f"{_num_css(r[0])}px" if len(set(r)) == 1 else " ".join(f"{_num_css(v)}px" for v in r))
        # partial coverage only on the outer rows / columns and in the rounded corners: no holes, no soft shapes
        rc = int(math.ceil(max(r))) + 1
        yy, xx = np.mgrid[0:bh, 0:bw]
        allowed = ((np.minimum(xx, bw - 1 - xx) == 0) | (np.minimum(yy, bh - 1 - yy) == 0)
                   | ((np.minimum(xx, bw - 1 - xx) < rc) & (np.minimum(yy, bh - 1 - yy) < rc)))
        if ((c < 0.98) & ~allowed).any():
            return None
    elif not alpha_var and ((c[1:-1, 1:-1] < 0.98).any() if min(bw, bh) > 2 else (c < 0.5).any()):
        return None
    yy, xx = np.mgrid[y0:y1, x0:x1]
    sub_a = a[y0:y1, x0:x1]
    if not alpha_var:
        full = c >= 0.98
        # constant transparency: fit the straight colour at full alpha, the alpha is applied once
        vals = np.concatenate([rgb[y0:y1, x0:x1][full] * level, np.full((int(full.sum()), 1), level * 255)], axis=1)
    else:
        full = np.ones((bh, bw), bool)
        vals = np.concatenate([rgb[y0:y1, x0:x1] * sub_a[..., None], (sub_a * 255)[..., None]], axis=2).reshape(-1, 4)
    xs, ys = (xx - x0)[full].astype(np.float64), (yy - y0)[full].astype(np.float64)
    fit = _fit_colour(vals, xs, ys, bw, bh, [90, 180, *angles])
    if fit is None and not alpha_var:
        ring = None if ellipse else _fit_ring(rgb[y0:y1, x0:x1], c, level, bw, bh, angles, rc)
        if ring is None:
            return None
        css.update(ring)
    elif fit is None:
        return None
    else:
        css["background"] = fit[0]
    if radius_css:
        css["border-radius"] = radius_css
    return {"box": [x0, y0, bw, bh], "css": css}


def _ring_width(close: np.ndarray, bw: int, bh: int) -> int | None:
    """Width of the band along the four edges where `close` (h, w bool: like the outermost pixels) holds, measured
    on the middle row / column; None when the sides disagree or there is no band."""
    my, mx = bh // 2, bw // 2
    sides = [close[my, :], close[my, ::-1], close[:, mx], close[::-1, mx]]
    widths = []
    for s in sides:
        n = int(np.argmin(s)) if not s.all() else len(s)
        widths.append(n)
    if min(widths) < 1 or max(widths) != min(widths) or widths[0] > min(bw, bh) // 3:
        return None
    return widths[0]


def _fit_ring(rgb, cov, level, bw, bh, angles, rc: int = 1) -> dict | None:
    """A flat border ring of 1..min/3 px around a flat / gradient interior (rc: corner size the radius bends)."""
    if min(bw, bh) < 6:
        return None
    edge = rgb[bh // 2, 0]
    b = _ring_width(np.abs(rgb - edge).max(axis=2) <= 6, bw, bh)
    if b is None:
        return None
    yy, xx = np.mgrid[0:bh, 0:bw]
    dist = np.minimum(np.minimum(xx, bw - 1 - xx), np.minimum(yy, bh - 1 - yy))
    full = cov >= 0.98
    k = max(b + 3, rc + b + 1)
    corner = (np.minimum(xx, bw - 1 - xx) < k) & (np.minimum(yy, bh - 1 - yy) < k)
    ring = full & (dist < b) & ~corner
    inner = full & (dist >= b + 1) & ~corner
    if ring.sum() < 8 or inner.sum() < 8:
        return None
    rv = rgb[ring]
    if (np.percentile(rv, 99.5, axis=0) - np.percentile(rv, 0.5, axis=0)).max() > FIT_TOL:
        return None
    ring_c = rv.mean(axis=0)
    iv = np.concatenate([rgb[inner] * level, np.full((int(inner.sum()), 1), level * 255)], axis=1)
    fit = _fit_colour(iv, xx[inner].astype(np.float64), yy[inner].astype(np.float64), bw, bh, [90, 180, *angles])
    if fit is None:
        return None
    return {"background": fit[0], "border": f"{b}px solid {css_color(ring_c, level)}"}


def _fit_ring_only(im: np.ndarray) -> dict | None:
    """A hollow outline: a flat ring, transparent inside -> border only."""
    h, w = im.shape[:2]
    if min(w, h) < 6:
        return None
    a = im[..., 3].astype(np.float64) / 255
    rgb = im[..., :3].astype(np.float64)
    level = float(np.median(a[h // 2, :2].tolist() + a[:2, w // 2].tolist()))
    if level < 0.03:
        return None
    b = _ring_width(a >= level / 2, w, h)
    if b is None:
        return None
    yy, xx = np.mgrid[0:h, 0:w]
    dist = np.minimum(np.minimum(xx, w - 1 - xx), np.minimum(yy, h - 1 - yy))
    corner = (np.minimum(xx, w - 1 - xx) < b + 3) & (np.minimum(yy, h - 1 - yy) < b + 3)
    ring = (dist < b) & ~corner
    inside = dist >= b + 1
    if ring.sum() < 8 or not inside.any() or a[inside].max() > 2 / 255:
        return None
    ra = a[ring]
    if ra.min() < level - 4 / 255 or ra.max() > level + 4 / 255:
        return None
    rv = rgb[ring]
    if (np.percentile(rv, 99.5, axis=0) - np.percentile(rv, 0.5, axis=0)).max() > FIT_TOL:
        return None
    css = {"border": f"{b}px solid {css_color(rv.mean(axis=0), level)}"}
    cov = np.clip(a / level, 0, 1)
    cov[dist >= b] = 1  # the hole is not a corner
    s = min(w, h) // 2
    r = _radius(cov, "tl", s, 1.0, 1.0)
    if r:
        css["border-radius"] = f"{_num_css(r)}px"
    return {"box": [0, 0, w, h], "css": css}


# ------------------------------------------------------------------------------------------------ verification

def _decls(css: dict) -> str:
    return "".join(f"{k}:{v};" for k, v in css.items())


def _composites(im: np.ndarray) -> np.ndarray:
    """RGBA -> (h, w, 6) int16: the image over black and over white."""
    f = im.astype(np.int32)
    a = f[..., 3:]
    black = (f[..., :3] * a + 127) // 255
    return np.concatenate([black, black + 255 - a], axis=2).astype(np.int16)


def _outside_neighbours(p: np.ndarray, q: np.ndarray) -> np.ndarray:
    """How far each pixel of p (h, w, c) lies outside the range q takes in its 3x3 neighbourhood, max over
    channels: 0 where p could be q with an edge moved by under a pixel, the full difference for a line q lacks."""
    h, w = q.shape[:2]
    pad = np.pad(q, ((1, 1), (1, 1), (0, 0)), mode="edge")
    lo, hi = q.copy(), q.copy()
    for dy in (0, 1, 2):
        for dx in (0, 1, 2):
            v = pad[dy:dy + h, dx:dx + w]
            np.minimum(lo, v, out=lo)
            np.maximum(hi, v, out=hi)
    return np.maximum(lo - p, p - hi).clip(min=0).max(axis=2)


def _blur(c: np.ndarray) -> np.ndarray:
    """[1 2 1] x [1 2 1] / 16 blur (edges repeated): an anti-aliased edge spread over two pixels and a crisp one
    become alike, a line that is missing or a pixel off does not."""
    f = c.astype(np.float64)
    p = np.pad(f, ((1, 1), (0, 0), (0, 0)), mode="edge")
    f = (p[:-2] + 2 * p[1:-1] + p[2:]) / 4
    p = np.pad(f, ((0, 0), (1, 1), (0, 0)), mode="edge")
    return (p[:, :-2] + 2 * p[:, 1:-1] + p[:, 2:]) / 4


def _erode(m: np.ndarray) -> np.ndarray:
    out = m.copy()
    out[1:, :] &= m[:-1, :]
    out[:-1, :] &= m[1:, :]
    o2 = out.copy()
    o2[:, 1:] &= out[:, :-1]
    o2[:, :-1] &= out[:, 1:]
    o2[0, :] = o2[-1, :] = False
    o2[:, 0] = o2[:, -1] = False
    return o2


def compare_rgba(ref: np.ndarray, got: np.ndarray) -> dict:
    """Difference of two RGBA images (same size), composited over black and over white. Accepted when
      - the mean channel difference inside the shape (both paint, 1 px from the edges) is <= MEAN_TOL (the whole
        painted area for shapes too thin to have an inside)
      - no 3x3 block of pixels is off by more than PIXEL_TOL
      - no 1 px line is off (_line_off) once both are slightly blurred (a sub-pixel shift of an edge is not)
      - the edges are within half a pixel: same alpha centroid (<= 0.35 px) and alpha mass (<= half a pixel per
        edge pixel): Photoshop anti-aliases fractional shape edges, Chromium snaps a box to whole pixels."""
    cr, cg = _composites(ref), _composites(got)
    d = np.abs(cr - cg)
    e = np.maximum(d[..., :3], d[..., 3:])
    ar, ag = ref[..., 3].astype(np.float64), got[..., 3].astype(np.float64)
    painted = (ar > 0) | (ag > 0)
    inside = _erode((ar > 0) & (ag > 0))
    region = inside if inside.sum() >= 0.25 * painted.sum() else painted
    mean = float(e[region].mean()) if region.any() else 0.0
    bad = e.max(axis=2) > PIXEL_TOL
    blk = _erode(bad) if min(bad.shape) > 2 else np.zeros_like(bad)
    blurred = np.abs(_blur(cr) - _blur(cg)).max(axis=2)
    moved = np.maximum(_outside_neighbours(cr, cg), _outside_neighbours(cg, cr)).astype(np.float64)
    line = _line_off(blurred, moved)
    edge_px = int((painted & ~_erode(painted)).sum())
    mass = abs(ar.sum() - ag.sum()) / 255
    shift = 0.0
    if ar.sum() > 0 and ag.sum() > 0:
        yy, xx = np.mgrid[0:ar.shape[0], 0:ar.shape[1]]
        shift = max(abs((xx * ar).sum() / ar.sum() - (xx * ag).sum() / ag.sum()),
                    abs((yy * ar).sum() / ar.sum() - (yy * ag).sum() / ag.sum()))
    edges_ok = mass <= 0.5 * max(edge_px, 1) and shift <= 0.35
    return {"mean": round(mean, 2), "off_px": int(bad.sum()), "region_off": bool(blk.any()), "line_off": line,
            "shift": round(float(shift), 2), "mass": round(float(mass), 1),
            "ok": bool(mean <= MEAN_TOL and not blk.any() and not line and edges_ok)}


def _windows(e: np.ndarray, n: int) -> list[np.ndarray]:
    """Mean of e over every run of n pixels along rows, then along columns."""
    out = []
    for arr in (e, e.T):
        k = min(n, arr.shape[1])
        c = np.cumsum(np.pad(arr, ((0, 0), (1, 0))), axis=1)
        out.append((c[:, k:] - c[:, :-k]) / k)
    return out


def _line_off(blurred: np.ndarray, moved: np.ndarray, n: int = LINE_PX) -> bool:
    """A 1 px line of n pixels (row or column) that differs: a missed border, a thin bar drawn elsewhere — what
    the 3x3 block test cannot see. Off when the difference after a 3x3 blur (an edge anti-aliased over two pixels
    and a crisp one alike) averages over 2.5 x LINE_TOL (an edge more than ~0.6 px away at full contrast; Photoshop
    anti-aliases fractional shape edges, Chromium draws whole pixels), or over LINE_TOL / 2 where the pixels are
    also beyond what moving an edge explains (a missing faint border)."""
    if min(blurred.shape) < 1:
        return False
    for b, m in zip(_windows(blurred, n), _windows(moved, n)):
        if (b > 2.5 * LINE_TOL).any() or ((b > LINE_TOL / 2) & (m > LINE_TOL)).any():
            return True
    return False


class Verifier:
    """Chromium (Playwright) drawing CSS boxes to compare with their Photoshop render. One browser for a cut."""

    def __init__(self):
        self._pw = None
        self.page = None
        self.error: str | None = None
        self._viewport = (256, 256)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _start(self) -> bool:
        if self.page is not None or self.error:
            return self.page is not None
        try:
            from playwright.sync_api import sync_playwright
            from .compare import _launch
            self._pw = sync_playwright().start()
            self._browser = _launch(self._pw)
            self.page = self._browser.new_page(device_scale_factor=1, viewport={"width": 256, "height": 256})
        except Exception as e:  # no browser: nothing becomes CSS from pixels / shapes
            self.error = f"{type(e).__name__}: {e}"
            self.close()
            return False
        return True

    def close(self) -> None:
        try:
            if self.page is not None:
                self._browser.close()
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self.page, self._pw = None, None

    def draw(self, size: tuple[int, int], box, css: dict) -> np.ndarray | None:
        """RGBA pixels (size w x h, transparent page) of a box drawn like the draft draws it."""
        if not self._start():
            return None
        import io
        from PIL import Image
        w, h = size
        x, y, bw, bh = box
        html = ("<!doctype html><html><head><style>html,body{margin:0;padding:0;background:transparent;overflow:hidden}"
                f"</style></head><body><div style=\"position:absolute;left:{x}px;top:{y}px;width:{bw}px;"
                f"height:{bh}px;box-sizing:border-box;{_decls(css)}\"></div></body></html>")
        vw, vh = self._viewport
        if w > vw or h > vh:  # grows only: a resize repaints late, the frames below wait for it
            self._viewport = (max(vw, -(-int(w) // 256) * 256), max(vh, -(-int(h) // 256) * 256))
            self.page.set_viewport_size({"width": self._viewport[0], "height": self._viewport[1]})
        self.page.set_content(html)
        self.page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        png = self.page.screenshot(omit_background=True, type="png",
                                   clip={"x": 0, "y": 0, "width": int(w), "height": int(h)})
        return np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))

    def check(self, render: np.ndarray, origin: tuple[int, int], box, css: dict, size: tuple[int, int],
              margin: int = 48) -> dict | None:
        """Compare a candidate box (screen px) with the layer's render (RGBA, placed at origin) on a region around
        both, clipped to the screen `size`. None when no browser is available."""
        rh, rw = render.shape[:2]
        ox, oy = origin
        x, y, bw, bh = box
        X0 = max(0, int(min(ox, math.floor(x) - margin)))
        Y0 = max(0, int(min(oy, math.floor(y) - margin)))
        X1 = min(size[0], int(max(ox + rw, math.ceil(x + bw) + margin)))
        Y1 = min(size[1], int(max(oy + rh, math.ceil(y + bh) + margin)))
        if X1 <= X0 or Y1 <= Y0:
            return {"ok": False, "mean": None, "why": "outside the screen"}
        got = self.draw((X1 - X0, Y1 - Y0), [x - X0, y - Y0, bw, bh], css)
        if got is None:
            return None
        ref = np.zeros((Y1 - Y0, X1 - X0, 4), np.uint8)
        ref[oy - Y0:oy - Y0 + rh, ox - X0:ox - X0 + rw] = render
        return compare_rgba(ref, got)
