"""CSS boxes: shape / fill layer data -> CSS, pixel fit of rendered images, the Chromium check, and the draft /
popup / bench consumers of CSS boxes."""

import json
import math

import numpy as np
import pytest
from PIL import Image
from psd_tools.constants import Tag

from psd2ui import bench, cssbox, plan, popup
from psd2ui import draft as D

RED, BLUE, WHITE, BLACK = ({b"Rd  ": r, b"Grn ": g, b"Bl  ": b} for r, g, b in
                           ((255.0, 0.0, 0.0), (0.0, 0.0, 255.0), (255.0, 255.0, 255.0), (0.0, 0.0, 0.0)))


def _grad(colors, trns=None, mids=None):
    mids = mids or [50] * len(colors)
    return {b"GrdF": b"CstS",
            b"Clrs": [{b"Clr ": c, b"Lctn": loc, b"Mdpn": m} for (loc, c), m in zip(colors, mids)],
            b"Trns": [{b"Opct": o, b"Lctn": loc, b"Mdpn": 50} for loc, o in (trns or [(0, 100.0), (4096, 100.0)])]}


# ------------------------------------------------------------------ gradients


def test_gradient_angle_stops_reverse_scale_and_offset():
    g = _grad([(0, RED), (4096, BLUE)])
    # Photoshop 90° runs bottom -> top: CSS 0deg
    assert cssbox.gradient_css({b"Grad": g, b"Type": b"Lnr ", b"Angl": 90.0}, 200, 100) == \
        "linear-gradient(0deg, #ff0000 0%, #0000ff 100%)"
    # reverse flips the stops, scale 50% shrinks the line around the centre
    assert cssbox.gradient_css({b"Grad": g, b"Type": b"Lnr ", b"Angl": 90.0, b"Rvrs": True, b"Scl ": 50.0},
                               200, 100) == "linear-gradient(0deg, #0000ff 25%, #ff0000 75%)"
    # 0° = left -> right; an offset of 10% of the width along the line shifts every stop by 10%
    assert cssbox.gradient_css({b"Grad": g, b"Type": b"Lnr ", b"Angl": 0.0, b"Ofst": {b"Hrzn": 10.0, b"Vrtc": 0.0}},
                               200, 100) == "linear-gradient(90deg, #ff0000 10%, #0000ff 110%)"
    # radial: a circle of half the diagonal around the centre
    assert cssbox.gradient_css({b"Grad": g, b"Type": b"Rdl "}, 200, 100) == \
        "radial-gradient(circle 111.8px at 100px 50px, #ff0000 0%, #0000ff 100%)"
    # angle / diamond gradients and noise gradients have no CSS
    assert cssbox.gradient_css({b"Grad": g, b"Type": b"Angl"}, 200, 100) is None
    assert cssbox.gradient_css({b"Grad": {**g, b"GrdF": b"ClNs"}, b"Type": b"Lnr "}, 200, 100) is None


def test_gradient_opacity_stops_and_midpoints_merge_into_rgba_stops():
    g = _grad([(0, RED), (4096, BLUE)], trns=[(0, 100.0), (2048, 0.0), (4096, 0.0)])
    assert cssbox.gradient_css({b"Grad": g, b"Type": b"Lnr ", b"Angl": 90.0}, 100, 100) == \
        "linear-gradient(0deg, #ff0000 0%, rgba(128, 0, 128, 0) 50%, rgba(0, 0, 255, 0) 100%)"
    # a 25% midpoint: half-way colour a quarter of the way
    mid = cssbox.gradient_stops(_grad([(0, RED), (4096, BLUE)], mids=[50, 25]))
    assert [(round(p, 3), tuple(round(c) for c in rgb)) for p, rgb, _ in mid] == \
        [(0, (255, 0, 0)), (0.25, (128, 0, 128)), (1, (0, 0, 255))]
    # fill opacity scales every stop's alpha
    assert "rgba(255, 0, 0, 0.5) 0%" in cssbox.gradient_css({b"Grad": g, b"Type": b"Lnr ", b"Angl": 90.0}, 10, 10, 0.5)


# ------------------------------------------------------------------ shapes


class _Tags(dict):
    def get_data(self, key):
        return self.get(key)


class _Path(list):
    operation = 1

    def is_closed(self):
        return True


class _VM:
    inverted = disabled = False

    def __init__(self):
        self.paths = [_Path([object()] * 4)]


class _Stroke:
    def __init__(self, width=0.0, align="inside", color=None, fill=True):
        self.enabled, self.fill_enabled = bool(width), fill
        self.line_width, self.line_alignment, self.line_dash_set = width, align, []
        self.content = {b"Clr ": color or BLACK}


def _origin(kind, bbox, r=0.0):
    o = type(kind, (), {})()
    o.bbox, o.invalidated = bbox, False
    o.radii = {k: r for k in (b"topLeft", b"topRight", b"bottomRight", b"bottomLeft")}
    return o


def _fx(name, **d):
    e = type(name, (), {"descriptor": None, "enabled": True})()
    e.descriptor = {k.encode().ljust(4) if len(k) < 4 else k.encode(): v for k, v in d.items()}
    return e


class _Shape:
    kind, blend_mode, opacity, fill_opacity = "shape", "NORMAL", 255, 255

    def __init__(self, origin, fill=WHITE, stroke=None, effects=(), opacity=255):
        self.origination, self.vector_mask = [origin], _VM()
        self.stroke = stroke or _Stroke()
        self.effects, self.opacity = list(effects), opacity
        self.tagged_blocks = _Tags({Tag.VECTOR_STROKE_CONTENT_DATA: {b"Clr ": fill},
                                    Tag.VECTOR_STROKE_DATA: {b"strokeStyleOpacity": 100.0}})

    def has_mask(self):
        return False

    def has_effects(self):
        return bool(self.effects)


def _css(layer):
    return cssbox.shape_css(layer, 120.0, 1920, 1080)


def test_rectangle_ellipse_and_stroke_positions():
    rr = _origin("RoundedRectangle", (10.2, 20.4, 110.2, 60.4), 8.0)
    got = _css(_Shape(rr))
    assert got == {"box": [10, 20, 100, 40], "css": {"background": "#ffffff", "border-radius": "8px"}}
    assert _css(_Shape(_origin("Ellipse", (0, 0, 60, 30))))["css"] == {"background": "#ffffff", "border-radius": "50%"}
    # inside: the border sits in the shape's box
    inside = _css(_Shape(rr, stroke=_Stroke(2.0, "inside", RED)))
    assert inside["box"] == [10, 20, 100, 40] and inside["css"]["border"] == "2px solid #ff0000"
    assert "background-clip" not in inside["css"]
    # center: half outside (box grown by 1 px each side, rounded to whole pixels), radius grows with it
    center = _css(_Shape(rr, stroke=_Stroke(2.0, "center", RED)))
    assert center["box"] == [9, 19, 102, 42] and center["css"]["border-radius"] == "9px"
    assert center["css"]["background-clip"] == "padding-box"
    # outside: all outside, the fill stays in the padding box
    outside = _css(_Shape(rr, stroke=_Stroke(2.0, "outside", RED)))
    assert outside["box"] == [8, 18, 104, 44] and outside["css"]["border-radius"] == "10px"
    # no fill + stroke: a border alone
    ring = _css(_Shape(rr, stroke=_Stroke(1.0, "inside", RED, fill=False)))
    assert "background" not in ring["css"] and ring["css"]["border"] == "1px solid #ff0000"


def test_shape_effects_map_to_borders_overlays_and_shadows():
    rr = _origin("Rectangle", (0, 0, 100, 50))
    fx = [_fx("ColorOverlay", **{"Md": b"Nrml", "Clr": BLUE, "Opct": 100.0}),
          _fx("Stroke", **{"Md": b"Nrml", "Clr": RED, "Opct": 100.0, "Styl": b"InsF", "PntT": b"SolC", "Sz": 3.0}),
          _fx("DropShadow", **{"Md": b"Mltp", "Clr": BLACK, "Opct": 50.0, "uglg": False, "lagl": 90.0, "Dstn": 4.0,
                               "Ckmt": 0.0, "blur": 6.0}),
          _fx("InnerShadow", **{"Md": b"Mltp", "Clr": BLACK, "Opct": 50.0, "uglg": True, "Dstn": 2.0, "Ckmt": 50.0,
                                "blur": 4.0}),
          _fx("InnerGlow", **{"Md": b"Scrn", "Clr": WHITE, "Opct": 75.0, "GlwT": b"SfBL", "Ckmt": 0.0, "blur": 5.0,
                              "glwS": b"SrcE"})]
    css = _css(_Shape(rr, effects=fx, opacity=128))["css"]
    assert css["background"] == "#0000ff" and css["border"] == "3px solid #ff0000" and css["opacity"] == 0.502
    # drop shadow (light from 90°: shadow below), inner shadow (global light 120°, choke = spread), inner glow
    assert css["box-shadow"] == ("0px 4px 6px 0px rgba(0, 0, 0, 0.5), "
                                 "inset 1px 1.73px 2px 2px rgba(0, 0, 0, 0.5), inset 0 0 5px 0px rgba(255, 255, 255, 0.75)")
    # what CSS cannot draw: a coloured multiply shadow, a contour, a centre glow, a bevel, a pattern fill
    colour_mul = _fx("DropShadow", **{"Md": b"Mltp", "Clr": RED, "Opct": 50.0, "Dstn": 4.0, "blur": 6.0})
    contour = _fx("InnerShadow", **{"Md": b"Nrml", "Clr": BLACK, "Dstn": 1.0, "blur": 2.0,
                                    "TrnS": {b"Crv ": [{b"Hrzn": 0, b"Vrtc": 0}, {b"Hrzn": 128, b"Vrtc": 200},
                                                       {b"Hrzn": 255, b"Vrtc": 255}]}})
    centre = _fx("InnerGlow", **{"Md": b"Scrn", "Clr": WHITE, "GlwT": b"SfBL", "blur": 5.0, "glwS": b"SrcC"})
    for e in (colour_mul, contour, centre, _fx("BevelEmboss")):
        assert _css(_Shape(rr, effects=[e])) is None
    other_blend = _Shape(rr)
    other_blend.blend_mode = "MULTIPLY"
    assert _css(other_blend) is None


def test_fill_layer_is_a_full_canvas_background():
    class Fill(_Shape):
        kind, vector_mask = "solidcolorfill", None

        def __init__(self, opacity=255):
            super().__init__(None, opacity=opacity)
            self.vector_mask = None
            self.tagged_blocks = _Tags({Tag.SOLID_COLOR_SHEET_SETTING: {b"Clr ": RED}})

    assert cssbox.fill_css(Fill(), 1920, 1080) == {"box": [0, 0, 1920, 1080], "css": {"background": "#ff0000"}}
    assert cssbox.fill_css(Fill(128), 1920, 1080)["css"] == {"background": "rgba(255, 0, 0, 0.502)"}
    masked = Fill()
    masked.has_mask = lambda: True
    masked.mask = type("M", (), {"disabled": False, "background_color": 0, "width": 100, "height": 100})()
    assert cssbox.fill_css(masked, 1920, 1080) is None


# ------------------------------------------------------------------ pixel fit


def _rrect(w, h, r, color, alpha=255):
    cov = np.ones((h, w))
    if r:
        n = int(math.ceil(r)) + 1
        c = cssbox._corner_cov(n, r)
        cov[:n, :n] = np.minimum(cov[:n, :n], c)
        cov[:n, -n:] = np.minimum(cov[:n, -n:], c[:, ::-1])
        cov[-n:, :n] = np.minimum(cov[-n:, :n], c[::-1, :])
        cov[-n:, -n:] = np.minimum(cov[-n:, -n:], c[::-1, ::-1])
    im = np.zeros((h, w, 4), np.uint8)
    im[..., :3] = color
    im[..., 3] = np.round(cov * alpha)
    return im


def test_pixel_fit_flat_rounded_and_translucent():
    assert cssbox.fit_pixels(_rrect(40, 20, 0, (18, 52, 86))) == {"box": [0, 0, 40, 20], "css": {"background": "#123456"}}
    got = cssbox.fit_pixels(_rrect(120, 40, 10, (255, 251, 48)))
    assert got["css"] == {"background": "#fffb30", "border-radius": "10px"}
    half = cssbox.fit_pixels(_rrect(80, 30, 6, (0, 0, 0), alpha=153))
    assert half["css"] == {"background": "rgba(0, 0, 0, 0.6)", "border-radius": "6px"}
    # a thin bar / divider is a box too
    assert cssbox.fit_pixels(_rrect(300, 2, 0, (255, 255, 255)))["box"] == [0, 0, 300, 2]


def test_pixel_fit_ellipse_and_border_ring():
    h, w = 30, 60
    yy, xx = (np.mgrid[0:h * 4, 0:w * 4] + 0.5) / 4
    inside = ((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2 <= 1
    im = np.zeros((h, w, 4), np.uint8)
    im[..., :3] = (0, 128, 0)
    im[..., 3] = np.round(inside.reshape(h, 4, w, 4).mean(axis=(1, 3)) * 255)
    assert cssbox.fit_pixels(im)["css"] == {"background": "#008000", "border-radius": "50%"}
    ring = _rrect(150, 60, 0, (255, 0, 0))
    ring[3:-3, 3:-3, :3] = 255
    assert cssbox.fit_pixels(ring)["css"] == {"background": "#ffffff", "border": "3px solid #ff0000"}
    hollow = _rrect(150, 60, 0, (0, 255, 0))
    hollow[2:-2, 2:-2] = 0
    assert cssbox.fit_pixels(hollow)["css"] == {"border": "2px solid #00ff00"}


def test_pixel_fit_gradients_along_x_y_and_the_designers_angle():
    t = (np.arange(100) + 0.5) / 100
    im = np.zeros((20, 100, 4), np.uint8)
    im[..., 0] = np.round(255 * (1 - t))
    im[..., 2] = np.round(255 * t)
    im[..., 3] = 255
    assert cssbox.fit_pixels(im)["css"] == {"background": "linear-gradient(90deg, #ff0000 0%, #0000ff 100%)"}
    # a fade to transparent along y (the alpha is part of the gradient)
    fade = np.zeros((60, 50, 4), np.uint8)
    fade[..., :3] = 255
    fade[..., 3] = np.round(255 * (1 - (np.arange(60) + 0.5) / 60))[:, None]
    css = cssbox.fit_pixels(fade)["css"]["background"]
    assert css.startswith("linear-gradient(180deg, #ffffff 0%") and css.endswith("rgba(255, 255, 255, 0) 100%)")
    # 240deg (from the layer's own gradient angle): found only along that direction
    h, w, a = 120, 200, math.radians(240)
    yy, xx = np.mgrid[0:h, 0:w] + 0.5
    length = abs(w * math.sin(a)) + abs(h * math.cos(a))
    tt = ((xx - w / 2) * math.sin(a) - (yy - h / 2) * math.cos(a)) / length + 0.5
    ang = np.zeros((h, w, 4), np.uint8)
    ang[..., 1] = np.round(255 * tt)
    ang[..., 3] = 255
    assert cssbox.fit_pixels(ang) is None
    assert cssbox.fit_pixels(ang, [240.0])["css"]["background"] == "linear-gradient(240deg, #000000 0%, #00ff00 100%)"


def test_pixel_fit_rejects_texture_noise_soft_art_and_holes():
    rng = np.random.default_rng(1)
    noisy = _rrect(80, 40, 0, (120, 120, 120))
    noisy[..., :3] = np.clip(120 + rng.normal(0, 6, (40, 80, 3)), 0, 255)
    assert cssbox.fit_pixels(noisy) is None
    checker = _rrect(80, 40, 0, (0, 0, 0))
    checker[::2, ::2, :3] = 255
    assert cssbox.fit_pixels(checker) is None
    yy, xx = np.mgrid[0:50, 0:50]
    blob = np.zeros((50, 50, 4), np.uint8)
    blob[..., 3] = np.round(255 * np.exp(-((xx - 25) ** 2 + (yy - 25) ** 2) / 200))
    assert cssbox.fit_pixels(blob) is None                        # a soft glow, not a box
    hole = _rrect(80, 40, 0, (255, 255, 255))
    hole[15:25, 30:50, 3] = 0
    assert cssbox.fit_pixels(hole) is None


# ------------------------------------------------------------------ Chromium check


@pytest.fixture(scope="module")
def ver():
    v = cssbox.Verifier()
    if v.draw((8, 8), [0, 0, 4, 4], {"background": "#fff"}) is None:
        pytest.skip(f"no Chromium: {v.error}")
    yield v
    v.close()


def test_chromium_draws_what_the_pixel_fit_found(ver):
    for css, box in [({"background": "linear-gradient(180deg, #ff0000 0%, #0000ff 100%)", "border-radius": "20px"},
                      [10, 10, 200, 40]),
                     ({"background": "#ffffff", "border": "3px solid #ff0000", "border-radius": "10px"}, [5, 5, 150, 60]),
                     ({"background": "rgba(0, 0, 0, 0.6)", "border-radius": "50%"}, [5, 5, 80, 50])]:
        im = Image.fromarray(ver.draw((box[0] + box[2] + 10, box[1] + box[3] + 10), box, css))
        bb = im.getchannel("A").getbbox()
        fit = cssbox.fit_pixels(np.asarray(im.crop(bb)))
        assert fit is not None, css
        fb = [fit["box"][0] + bb[0], fit["box"][1] + bb[1], *fit["box"][2:]]
        assert ver.check(np.asarray(im.crop(bb)), bb[:2], fb, fit["css"], im.size)["ok"], css


def test_chromium_check_rejects_a_missing_border_a_shift_and_a_wider_box(ver):
    ref = ver.draw((240, 100), [10, 10, 200, 70], {"background": "#fff", "border": "1px solid #814dea",
                                                   "border-radius": "12px"})
    ok = ver.draw((240, 100), [10, 10, 200, 70], {"background": "#fff", "border": "1px solid #814dea",
                                                  "border-radius": "12px"})
    assert cssbox.compare_rgba(ref, ok)["ok"]
    for box, css in [([10, 10, 200, 70], {"background": "#fff", "border-radius": "12px"}),            # border missed
                     ([10, 10, 200, 70], {"background": "#fff", "border": "1px solid #ddd", "border-radius": "12px"}),
                     ([11, 10, 200, 70], {"background": "#fff", "border": "1px solid #814dea", "border-radius": "12px"}),
                     ([9, 9, 202, 72], {"background": "#fff", "border": "1px solid #814dea", "border-radius": "12px"})]:
        assert not cssbox.compare_rgba(ref, ver.draw((240, 100), box, css))["ok"], (box, css)


def test_decide_css_turns_checked_renders_into_boxes_and_keeps_the_rest(ver, tmp_path):
    scr = type("S", (), {"w": 400, "h": 200})()
    pl = type("P", (), {"screens": {"s": scr}})()
    panel = Image.fromarray(ver.draw((400, 200), [20, 30, 160, 60], {"background": "#8019ff", "border-radius": "10px"}))
    bb = panel.getchannel("A").getbbox()
    panel = panel.crop(bb)
    rng = np.random.default_rng(2)
    art = Image.fromarray(np.clip(rng.normal(128, 40, (50, 50, 4)), 0, 255).astype(np.uint8))
    nodes = {}
    for nid, bid in (("panel", "b5"), ("art", "b6")):
        nodes[nid] = {"type": "image", "id": nid, "z": 1, "psd": [int(bid[1:])], "name": nid,
                      "file": f"assets/{nid}.png", "box": None,
                      "_css": {"cands": [], "hints": [], "box_id": bid, "svg": None}}
    u = {"unit": "u", "screen": "s", "svgs": []}
    pending = [(u, {"node": "panel", "file": "assets/panel.png"}, panel, bb[0], bb[1],
                cssbox.fit_pixels(np.asarray(panel))),
               (u, {"node": "art", "file": "assets/art.png"}, art, 200, 100, None)]
    saved = []
    ver.close()  # one Playwright per thread: decide_css starts its own (the fixture restarts on its next use)
    drawn = plan.decide_css(pending, nodes, pl, tmp_path, lambda j, im, x, y: saved.append(j["node"]), print)
    assert drawn == {"shape": 0, "fill": 0, "pixels": 1} and saved == ["art"]
    box = nodes["panel"]
    assert (box["type"], box["id"], box["box"], box["css_from"]) == ("box", "b5", [20, 30, 160, 60], "pixels")
    assert box["css"] == {"background": "#8019ff", "border-radius": "10px"} and "file" not in box
    assert (tmp_path / box["ref"]).is_file() and box["ref_box"] == [20, 30, 160, 60]


def test_split_cluster_keeps_the_box_only_when_it_composes_like_the_whole(tmp_path):
    panel = Image.new("RGBA", (100, 40), (128, 0, 255, 255))
    icon = Image.new("RGBA", (20, 20), (255, 255, 0, 255))
    whole = panel.copy()
    whole.alpha_composite(icon, (40, 10))

    def setup(whole_im):
        base = {"type": "box", "id": "b1", "z": 1, "psd": [1], "name": "Rectangle", "box": [0, 0, 100, 40],
                "css": {"background": "#8000ff"}, "css_from": "shape", "ref": "u/css/b1.png",
                "_render": ({"node": "panel", "file": "assets/panel.png"}, panel, 0, 0)}
        rest = {"type": "image", "id": "icon", "z": 2, "psd": [2], "name": "icon", "file": "assets/icon.png",
                "_peel": {"base": base, "whole": "__whole__icon", "layers": [1, 2], "name": "Rectangle, icon"}}
        units = [{"tree": [{"type": "group", "children": [base, rest]}]}]
        held = {"icon": ({"node": "icon", "file": "assets/icon.png"}, icon, 40, 10),
                "__whole__icon": ({"node": "__whole__icon"}, whole_im, 0, 0)}
        return units, {"b1": base, "icon": rest}, held

    units, nodes, held = setup(whole)
    saved, drawn = [], {"shape": 1, "fill": 0, "pixels": 0}
    assert plan.resolve_splits(units, nodes, held, tmp_path, lambda j, im, x, y: saved.append((j["file"], im.size)),
                               drawn) == 1
    assert [n["id"] for n in units[0]["tree"][0]["children"]] == ["b1", "icon"] and saved == [("assets/icon.png", (20, 20))]
    # the rest blends into the panel differently (here: the whole render differs): one image of the whole cluster
    other = whole.copy()
    other.alpha_composite(Image.new("RGBA", (20, 20), (0, 0, 0, 255)), (40, 10))
    units, nodes, held = setup(other)
    saved = []
    assert plan.resolve_splits(units, nodes, held, tmp_path, lambda j, im, x, y: saved.append((j["file"], im.size)),
                               drawn) == 0
    kids = units[0]["tree"][0]["children"]
    assert [n["id"] for n in kids] == ["icon"] and kids[0]["psd"] == [1, 2] and saved == [("assets/icon.png", (100, 40))]
    assert drawn["shape"] == 0


# ------------------------------------------------------------------ consumers


def test_draft_box_under_its_groups_content_is_the_group_background_and_css_stage_background():
    box = {"type": "box", "id": "b1", "z": 1, "box": [100, 100, 300, 80], "name": "Rectangle",
           "css": {"background": "#ffffff", "border": "2px solid #8019ff", "border-radius": "11px",
                   "background-clip": "padding-box"}}
    text = {"type": "text", "id": "t2", "psd": 2, "z": 2, "box": [150, 120, 200, 40], "content": "Tra cứu",
            "font_postscript": "Nope-Bold", "css": {"font-size": "30px", "line-height": "40px", "color": "#000000",
                                                    "text-align": "center", "font-family": "Nope", "font-weight": 700}}
    group = {"type": "group", "id": "g1", "name": "btn", "box": [100, 100, 300, 80], "children": [box, text]}
    bg = {"type": "background", "id": "bg", "z": 0, "box": [0, 0, 1920, 1080], "css": {"background": "#120030"}}
    html, css, notes = D.build({"size": [1920, 1080], "tree": [bg, group]}, {}, {}, "u")
    rule = css.split(".btn {", 1)[1].split("}", 1)[0]
    assert "box-shadow: inset 0 0 0 2px #8019ff" in rule and "border-radius: 11px" in rule and "border:" not in rule
    assert "b1" not in html and any("group background" in n for n in notes)
    stage = css.split(".stage {", 1)[1].split("}", 1)[0]
    assert "background: #120030" in stage and "url(" not in stage
    # a box with opacity would fade the content too: it stays its own element
    assert D.backdrop_css({"background": "#fff", "opacity": 0.5}) is None


def test_popup_frame_and_button_drawn_with_css():
    tree = [{"type": "box", "id": "dim", "z": 1, "psd": [1], "name": "Rectangle", "box": [0, 0, 1920, 1080],
             "css": {"background": "rgba(0, 0, 0, 0.7)"}},
            {"type": "box", "id": "b2", "z": 2, "psd": [2], "name": "Rectangle 4", "box": [460, 240, 1000, 600],
             "css": {"background": "#fffc14", "border-radius": "15px"}},
            {"type": "group", "id": "g3", "name": "btn xac nhan", "box": [810, 740, 300, 70], "children": [
                {"type": "box", "id": "b4", "z": 3, "psd": [4], "name": "Rectangle 17", "box": [810, 740, 300, 70],
                 "css": {"background": "#8019ff", "border-radius": "10px"}}]}]
    p = popup.parts({"size": [1920, 1080], "tree": tree}, {})
    assert p["panel"]["id"] == "b2" and [n["id"] for n in p["dims"]] == ["dim"] and p["button_image"]["id"] == "b4"
    t = {"frame": {**popup._art(p["panel"]), "box": [460, 240, 1000, 600], "offset": [0, 0]}, "area": [50, 50, 900, 400],
         "title": None, "close": None, "button": {**popup._art(p["button_image"]), "box": [350, 500, 300, 70],
                                                   "label": None}}
    els = popup._elements(t, alert=False)
    assert els["frame"]["background"] == "#fffc14" and els["frame"]["border-radius"] == "15px"
    assert els["button"]["background"] == "#8019ff" and els["button"]["border-radius"] == "10px"
    assert "CSS background: #fffc14" in popup._art_text(t["frame"])


def test_bench_reconstruction_pastes_the_render_a_css_box_was_checked_against(tmp_path):
    ref = Image.new("RGB", (100, 60), (0, 0, 0))
    ref.paste((128, 0, 255), (10, 10, 60, 30))
    ref.save(tmp_path / "reference.png")
    (tmp_path / "u" / "css").mkdir(parents=True)
    Image.new("RGBA", (50, 20), (128, 0, 255, 255)).save(tmp_path / "u" / "css" / "b1.png")
    box = {"type": "box", "id": "b1", "z": 1, "box": [10, 10, 50, 20], "css": {"background": "#8000ff"},
           "ref": "u/css/b1.png", "ref_box": [10, 10, 50, 20]}
    m = {"size": [100, 60], "reference": str(tmp_path / "reference.png"), "tree": [box]}
    r = bench.reconstruct(m, tmp_path)
    assert r["mismatch_pct"] == 0.0 and r["masked_pct"] == 0.0
    # an unchecked box (no reference render) is masked like text
    assert bench.reconstruct({**m, "tree": [{k: v for k, v in box.items() if k not in ("ref", "ref_box")}]},
                             tmp_path)["masked_pct"] > 0
