"""Stage 2 — assets: scan the layer tree, decide what becomes an image / SVG / CSS box / HTML text,
render every image with the chosen backend and write one manifest per unit.

A "unit" is something the layout stage builds as one component:
  - each screen (artboard or canvas)
  - each hidden group covering >= 5% of the screen (popup / alternate state), built on its own

Cut rules (deterministic; steer them with layer-name prefixes or mapping.json "split"):
  1. Bottom-most visible layers covering >= 50% of the screen -> one background image (bg).
  2. A layer/group named with a designer prefix (bg_, btn_, icon_, img_, art_, item_, title_,
     decor_, logo_) -> exactly one image, text hidden (title_ keeps its text baked in).
  3. A group without visible text -> one image (icons, artwork, decorations).
  4. A group with text -> split: its text layers become HTML text, its other children are
     clustered: overlapping siblings merge into one image unless an HTML text sits between them
     in the stacking order and overlaps.
  5. Text whose effects CSS cannot reproduce (bevel, satin, inner glow/shadow, pattern) -> baked into an image
     with its text. Warp Text (arc, flag…) -> its own image (manifest keeps `content` and `warp`).
     Rotated / skewed text (>= 0.5°) stays HTML text with a `transform` (CSS matrix, unrotated ink box, origin).
  6. A lone rectangle / rounded rectangle shape without complex effects -> CSS box.
     A lone plain vector shape (solid fill/stroke, no effects) -> SVG.
  7. Layers listed in <out>/mapping.json "split" -> their own image, even inside a text-less group.
  Clipping masks travel with their base; adjustment layers above an asset are kept so its
  colours match the design. A clipped layer cannot be cut alone; a "split" entry for it with
  "hide_from_base": true leaves it out of its base's image instead (e.g. a portrait over a card
  background, replaced in the app by an API image).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import numpy as np
from PIL import Image

from . import cssbox, render
from . import psd as P
from .cache import RenderCache, cached_render

PREFIXES = ("bg_", "btn_", "icon_", "img_", "art_", "item_", "title_", "decor_", "logo_")
CONTENT_PREFIXES = ("img_", "item_", "icon_", "logo_", "art_")  # pictures the designer wants as files, never CSS
CSS_TEXT_EFFECTS = {"DropShadow", "Stroke", "OuterGlow", "ColorOverlay", "GradientOverlay"}
GARBAGE = re.compile(
    r"^(\d|[0-9a-f]{8,})|^(layer|group|shape|rectangle|rect|ellipse|vector_smart_object|vector|path|polygon|"
    r"line|image|img|untitled|huaban|deepix|smart_object|frame|copy|artboard|nhom|lop)(_\d+)*$"
    r"|^(huaban|deepix|vector_smart_object)_")


def clean_name(name: str) -> str | None:
    s = P.slugify(name)
    s = re.sub(r"(_copy(_\d+)?)+$", "", s)
    s = re.sub(r"_\d+$", "", s) if re.search(r"[a-z]{3,}_\d+$", s) else s
    return None if not s or GARBAGE.search(s) else s


def area(b) -> int:
    return max(0, b[2] - b[0]) * max(0, b[3] - b[1])


def inter(a, b) -> int:
    return area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))



def siblings(layer) -> list:
    return list(layer.parent)  # bottom -> top


def lineage(layer) -> list:
    """layer and its ancestors up to (excluding) the document root."""
    out = [layer]
    p = layer.parent
    while p is not None and getattr(p, "parent", None) is not None:
        out.append(p)
        p = p.parent
    return out


class Planner:
    def __init__(self, psd, spec: dict, psd_path: Path, fmt: str, prefix: str = "",
                 split: dict[int, str | None] | None = None, hide_from_base: set[int] | None = None):
        self.psd, self.spec, self.psd_path, self.fmt, self.prefix = psd, spec, psd_path, fmt, prefix
        # mapping.json "split": layer id -> asset base name (None = "item"); each becomes its own image
        self.split = split or {}
        # clipped split layers hidden from their base's render ("hide_from_base": true)
        self.hide_from_base = hide_from_base or set()
        self.g_angle = P.global_angle(psd)
        self.idx = P.index_layers(psd)
        self.screens = {s.slug: s for s in P.screens(psd, psd_path.stem)}
        self.used_names: set[str] = set()
        self.z = 0
        self.frames: dict[int, dict | None] = {}  # text layer id -> unrotated ink box (P.text_frame)

    def contains_split(self, group) -> bool:
        return bool(self.split) and any(d.layer_id in self.split for d in group.descendants())

    # ---------- helpers
    def unique(self, base: str) -> str:
        base = base or "img"
        name, n = base, 2
        while name in self.used_names:
            name = f"{base}_{n}"
            n += 1
        self.used_names.add(name)
        return name

    def asset_name(self, base: str) -> str:
        return self.unique(self.prefix + (base or "img"))

    def vis(self, layer, forced: set[int]) -> bool:
        return layer.visible or layer.layer_id in forced

    def visible_texts(self, layer, forced) -> list:
        out = []

        def rec(l):
            if not self.vis(l, forced):
                return
            if l.kind == "type":
                out.append(l)
            if l.is_group():
                for c in l:
                    rec(c)
        rec(layer)
        return out

    def text_css_ok(self, layer) -> bool:
        fx = P.effects(layer, self.g_angle, is_text=True)
        if any(e["type"] not in CSS_TEXT_EFFECTS for e in fx):
            return False
        try:
            info = P.text_info(layer, self.g_angle)
        except Exception:
            return False
        # rotated / skewed text stays HTML with a CSS transform, unless its unrotated box cannot be measured
        return "transform" not in info or self.text_frame(layer, info["transform"]["matrix"]) is not None

    def text_frame(self, layer, matrix: list[float]) -> dict | None:
        if layer.layer_id not in self.frames:
            self.frames[layer.layer_id] = P.text_frame(layer, matrix)
        return self.frames[layer.layer_id]

    def render_job(self, members: list, forced: set[int], hide_text: bool, transparent: bool = True) -> dict:
        path_ids, hide, keep = set(), set(), set()
        for m in members:
            for n in lineage(m):
                path_ids.add(n.layer_id)
        for m in members:
            sib = siblings(m)
            i = sib.index(m)
            if m.clipping:
                j = i - 1
                while j >= 0 and sib[j].clipping:
                    j -= 1
                if j >= 0:
                    keep.add(sib[j].layer_id)
            for above in sib[i + 1:]:
                if not above.clipping:
                    break
                keep.add(above.layer_id)
        for m in members:
            for n in lineage(m):
                s = siblings(n)
                for above in s[s.index(n) + 1:]:
                    if above.kind in P.ADJUSTMENT_KINDS and not above.clipping and above.visible:
                        keep.add(above.layer_id)
                for sib in s:
                    if sib.layer_id not in path_ids and sib.layer_id not in keep:
                        hide.add(sib.layer_id)
        if hide_text:
            for m in members:
                if m.kind != "type":
                    hide.update(t.layer_id for t in self.visible_texts(m, forced))
        # keep-layers are only exempt from hiding: they keep their own visibility from the PSD
        hidden_clips = {k for k in keep if k in self.hide_from_base}
        return {"hide": sorted((hide - path_ids - keep) | hidden_clips), "show": sorted(path_ids),
                "transparent": transparent}

    def css_candidate(self, layer, scr: P.Screen) -> dict | None:
        """A CSS box read from a shape / fill layer's own data (screen px), checked against its render after the
        cut (cssbox.Verifier)."""
        if layer.kind == "shape":
            c, src = cssbox.shape_css(layer, self.g_angle, self.psd.width, self.psd.height), "shape"
        elif layer.kind in cssbox.FILL_KINDS:
            c, src = cssbox.fill_css(layer, self.psd.width, self.psd.height), "fill"
        else:
            return None
        if c is None:
            return None
        x, y, w, h = c["box"]
        return {"box": [x - scr.x, y - scr.y, w, h], "css": c["css"], "from": src}

    def css_allowed(self, cl: dict) -> bool:
        """Clusters that may become CSS: no text baked in, no warped text, no mapping split (a data image the app
        replaces), no content prefix (img_, item_, icon_, logo_, art_: a picture the designer wants as a file)."""
        for it in cl["items"]:
            if it["kind"] in ("bake", "warp") or it.get("keep_text"):
                return False
            if it["layers"][0].layer_id in self.split:
                return False
            if it.get("forced_name") and it["layers"][0].name.lower().startswith(CONTENT_PREFIXES):
                return False
        return True

    def gradient_hints(self, layers: list) -> list[float]:
        """CSS angles of the layers' own linear gradients (one more direction the pixel fit tries)."""
        out = []
        for layer in layers:
            for l in ([layer, *layer.descendants()] if layer.is_group() else [layer]):
                try:
                    a = cssbox.gradient_angle(l)
                except Exception:
                    a = None
                if a is not None and a not in out:
                    out.append(a)
        return out[:4]

    def text_node(self, layer, scr: P.Screen, overlay: str | None) -> dict:
        info = P.text_info(layer, self.g_angle, overlay)
        m = info["main"]
        fx = P.effects(layer, self.g_angle, is_text=True)
        css = {
            "font-family": m["family"], "font-weight": m["weight"],
            "font-size": f"{m['size']:.2f}px", "line-height": f"{m['line_height']:.2f}px",
            "color": info["effective_color"], "text-align": info["align"],
        }
        if m["italic"] or m["faux_italic"]:
            css["font-style"] = "italic"
        if m["letter_spacing_em"]:
            css["letter-spacing"] = f"{m['letter_spacing_em']}em"
        if m["uppercase"]:
            css["text-transform"] = "uppercase"
        if m["small_caps"]:
            css["font-variant"] = "small-caps"
        shadows = []
        for e in fx:
            c = e.get("css") or ""
            if c.startswith("text-shadow: "):
                shadows.append(c[len("text-shadow: "):])
            elif e["type"] == "Stroke" and c:
                w, rest = c.split(";")[0].replace("-webkit-text-stroke: ", "").split(" ", 1)
                css["-webkit-text-stroke"] = f"{w} {rest}"
                css["paint-order"] = "stroke fill"
            elif e["type"] == "GradientOverlay" and e.get("gradient"):
                css["background"] = e["gradient"]
                css["-webkit-background-clip"] = "text"
                css["color"] = "transparent"
        if shadows:
            css["text-shadow"] = ", ".join(shadows)
        if layer.opacity < 255:
            css["opacity"] = round(layer.opacity / 255, 2)
        x0, y0, x1, y1 = self.bbox_of(layer)
        node = {"type": "text", "id": f"t{layer.layer_id}", "psd": layer.layer_id, "z": self.next_z(),
                "box": [x0 - scr.x, y0 - scr.y, x1 - x0, y1 - y0], "content": info["content"],
                "font_postscript": m["font"], "css": css}
        tr = info.get("transform")
        if tr:  # rotated / skewed: laid out unrotated at frame box, then CSS-transformed around origin
            fr = self.text_frame(layer, tr["matrix"])
            fx, fy, fw, fh = fr["box"]
            node["transform"] = {**tr, "origin": [round(fr["origin"][0] - scr.x, 2), round(fr["origin"][1] - scr.y, 2)],
                                 "box": [round(fx - scr.x, 2), round(fy - scr.y, 2), fw, fh]}
            css["transform"] = "matrix(" + ", ".join(f"{v:g}" for v in tr["matrix"]) + ", 0, 0)"
        if info.get("runs"):
            node["runs"] = [{"text": r["text"], "font_postscript": r["font"], "size": r["size"],
                             "color": r["color"], "weight": r["weight"]} for r in info["runs"]]
        return node

    def next_z(self) -> int:
        self.z += 1
        return self.z

    def bbox_of(self, layer) -> tuple[int, int, int, int]:
        """Visible bounds: own content limited by its layer mask, groups = union of visible-flagged,
        non-clipped children (clipped layers never paint outside their base). Unlike psd-tools' group
        bbox this does not depend on ancestors being visible (needed inside hidden states)."""
        if not layer.is_group():
            b = layer.bbox
        else:
            bs = [self.bbox_of(c) for c in layer
                  if c.visible and not c.clipping and c.kind not in P.ADJUSTMENT_KINDS]
            bs = [b for b in bs if b[2] > b[0] and b[3] > b[1]]
            if not bs:
                return (0, 0, 0, 0)
            b = (min(x[0] for x in bs), min(x[1] for x in bs), max(x[2] for x in bs), max(x[3] for x in bs))
        m = layer.mask if layer.has_mask() else None
        if m is not None and not m.disabled and m.background_color == 0 and m.width and m.height:
            b = (max(b[0], m.left), max(b[1], m.top), min(b[2], m.right), min(b[3], m.bottom))
        return b

    def first_text(self, group, forced) -> str | None:
        """Slug of the group's first visible text: names its images ('CỘT MỐC' tab -> cot_moc)."""
        for t in self.visible_texts(group, forced):
            try:
                name = clean_name(P.text_info(t, self.g_angle)["content"][:40])
            except Exception:
                continue
            if name:
                return name
        return None

    # ---------- planning
    def plan_children(self, children: list, scr: P.Screen, forced: set[int], unit: dict, overlay: str | None,
                      parent_name: str | None, allow_bg: bool, parent_text: str | None = None) -> list[dict]:
        """children bottom -> top. Returns ordered node list (bottom -> top)."""
        S = (scr.x, scr.y, scr.x + scr.w, scr.y + scr.h)
        items = []  # each: {"kind": "vis"|"text"|"group"|"bake", "layers": [...], "bbox": ...}
        for c in children:
            if c.kind in P.ADJUSTMENT_KINDS:
                continue
            bb = self.bbox_of(c)
            if not self.vis(c, forced):
                state_min = float(os.environ.get("PSD2UI_STATE_MIN", 0.05))
                if c.is_group() and inter(bb, S) >= state_min * scr.w * scr.h:
                    unit["states"].append(c)
                elif c.is_group() and not area(bb):
                    # A hidden folder whose children are all hidden groups ("POP UP": one group per popup) has no
                    # visible bbox (bbox_of only counts visible-flagged children): every hidden child group big
                    # enough is its own state; the lineage of the state (see queue below) turns the folder on.
                    for g in c:
                        if not g.is_group() or g.kind in P.ADJUSTMENT_KINDS:
                            continue
                        if not g.visible and inter(self.bbox_of(g), S) >= state_min * scr.w * scr.h:
                            unit["states"].append(g)
                        else:
                            unit["hidden_skipped"].append({"psd": g.layer_id, "name": g.name})
                elif c.is_group() or area(bb):
                    unit["hidden_skipped"].append({"psd": c.layer_id, "name": c.name})
                continue
            if c.clipping:
                if items and items[-1]["kind"] == "text":
                    items[-1]["kind"] = "bake"  # texture clipped onto text: CSS cannot do it
                continue  # clipped layers render together with their base
            pref = next((p for p in PREFIXES if c.name.lower().startswith(p)), None)
            if pref:
                items.append({"kind": "vis", "layers": [c], "forced_name": P.slugify(c.name),
                              "keep_text": pref == "title_", "bbox": bb, "solo": True})
            elif c.layer_id in self.split:
                items.append({"kind": "vis", "layers": [c], "bbox": bb, "solo": True,
                              "forced_name": P.slugify(self.split[c.layer_id] or "item")})
            elif c.kind == "type" and P.text_warp(c):  # Warp Text (arc, flag…): CSS cannot bend glyphs -> own image
                try:
                    content = P.text_info(c, self.g_angle)["content"]
                except Exception:  # malformed engine data: the layer name is all we know
                    content = c.name
                items.append({"kind": "warp", "layers": [c], "bbox": bb, "solo": True, "keep_text": True,
                              "warp": P.text_warp(c), "content": content,
                              "forced_name": clean_name("text " + content[:32])})  # text_10_trieu_luot_daily_spin
            elif c.kind == "type":
                items.append({"kind": "text" if self.text_css_ok(c) else "bake", "layers": [c], "bbox": bb})
            elif c.is_group() and (self.visible_texts(c, forced) or self.contains_split(c)):
                items.append({"kind": "group", "layers": [c], "bbox": bb})
            elif area(bb) and inter(bb, S):
                items.append({"kind": "vis", "layers": [c], "bbox": bb})

        nodes = []
        if allow_bg:
            while items and items[0]["kind"] == "vis" and inter(items[0]["bbox"], S) >= 0.5 * scr.w * scr.h \
                    and not items[0].get("solo"):
                unit["background"].append(items.pop(0)["layers"][0])

        # cluster overlapping visual items (transitively) unless an HTML text/group (or a warped-text image, which
        # must stay between them in the stacking order) between them overlaps
        def blocked(cl, it, pos):
            return any(b["kind"] in ("text", "group", "warp") and inter(b["bbox"], it["bbox"])
                       for b in items[cl["last"] + 1:pos])

        clusters: list[dict] = []
        for pos, it in enumerate(items):
            if it["kind"] not in ("vis", "bake") or it.get("solo"):
                continue
            hits = [cl for cl in clusters if inter(cl["bbox"], it["bbox"]) and not blocked(cl, it, pos)]
            merged = {"items": [], "bbox": it["bbox"], "first": pos, "last": pos}
            for cl in hits:
                clusters.remove(cl)
                merged["items"] += cl["items"]
                merged["first"] = min(merged["first"], cl["first"])
            merged["items"] = sorted(merged["items"] + [it], key=items.index)
            bbs = [i["bbox"] for i in merged["items"]]
            merged["bbox"] = (min(b[0] for b in bbs), min(b[1] for b in bbs), max(b[2] for b in bbs), max(b[3] for b in bbs))
            clusters.append(merged)
        for pos, it in enumerate(items):
            if it.get("solo"):
                clusters.append({"items": [it], "bbox": it["bbox"], "first": pos, "last": pos, "solo": True})
        cluster_at = {cl["first"]: cl for cl in clusters}
        clustered = {id(i) for cl in clusters for i in cl["items"]}

        for pos, it in enumerate(items):
            if pos in cluster_at:
                nodes.extend(self.cluster_nodes(cluster_at[pos], scr, forced, unit, parent_name, parent_text))
            elif id(it) in clustered:
                continue
            elif it["kind"] == "text":
                nodes.append(self.text_node(it["layers"][0], scr, overlay))
            elif it["kind"] == "group":
                g = it["layers"][0]
                own = next((e["color"] for e in P.effects(g, self.g_angle, False)
                            if e["type"] == "ColorOverlay" and e.get("color")), None)
                kids = self.plan_children(list(g), scr, forced, unit, own or overlay,
                                          clean_name(g.name) or parent_name, False, self.first_text(g, forced))
                x0, y0, x1, y1 = self.bbox_of(g)
                nodes.append({"type": "group", "id": f"g{g.layer_id}", "psd": g.layer_id, "name": g.name,
                              "box": [x0 - scr.x, y0 - scr.y, x1 - x0, y1 - y0], "children": kids})
        return nodes

    def cluster_nodes(self, cl: dict, scr, forced, unit, parent_name, group_text) -> list[dict]:
        """Nodes of one cluster: one image, or — when its bottom layer is a shape / fill CSS can draw (a panel under
        an icon) — a CSS box for that layer plus one image of the rest. The split stands only when Chromium draws
        the box like Photoshop and the box under the rest image composes like the whole cluster (run: one more
        render of the whole); otherwise the whole cluster is one image as before."""
        items = cl["items"]
        if len(items) >= 2 and items[0]["kind"] == "vis" and self.css_allowed(cl):
            base_layer = items[0]["layers"][0]
            rest_layers = [i["layers"][0] for i in items[1:]]
            if (self.css_candidate(base_layer, scr) is not None
                    and all(str(getattr(l.blend_mode, "name", l.blend_mode)).upper() in P.NORMAL_BLENDS
                            for l in rest_layers)):
                base = self.image_node({**cl, "items": items[:1]}, scr, forced, unit, parent_name, group_text)
                rest = self.image_node({**cl, "items": items[1:]}, scr, forced, unit, parent_name, group_text,
                                       no_svg=True)
                rest.pop("_css", None)
                whole = f"__whole__{rest['id']}"
                job = self.render_job([base_layer, *rest_layers], forced, hide_text=True)
                unit["jobs"].append({"node": whole, "file": f"assets/{whole}.{self.fmt}", "trim": True, **job})
                rest["_peel"] = {"base": base, "whole": whole, "layers": [base_layer.layer_id, *rest["psd"]],
                                 "name": ", ".join(l.name for l in [base_layer, *rest_layers])}
                base["_css"]["peel"] = True
                return [base, rest]
        return [self.image_node(cl, scr, forced, unit, parent_name, group_text)]

    def image_node(self, cl: dict, scr, forced, unit, parent_name, group_text, no_svg: bool = False) -> dict:
        layers = [i["layers"][0] for i in cl["items"]]
        bake = any(i["kind"] == "bake" for i in cl["items"]) or any(i.get("keep_text") for i in cl["items"])
        if cl["items"][0].get("forced_name"):
            base = cl["items"][0]["forced_name"]
        elif len(layers) == 1 and clean_name(layers[0].name):
            base = clean_name(layers[0].name)
        else:
            base = group_text or parent_name or "art"
        node = {"z": self.next_z(), "psd": [l.layer_id for l in layers], "name": ", ".join(l.name for l in layers)}
        allowed = self.css_allowed(cl)
        cands = []
        if allowed and len(layers) == 1:
            c = self.css_candidate(layers[0], scr)
            if c is not None:
                cands.append(c)
        svg = None
        if len(layers) == 1 and not bake:
            svg = render.shape_svg(layers[0], self.psd.width, self.psd.height)
            x0, y0, x1, y1 = self.bbox_of(layers[0])
            svg_box = [x0 - scr.x, y0 - scr.y, x1 - x0, y1 - y0]
            if svg is not None and not cands and not no_svg:
                name = self.asset_name(base)
                unit["svgs"].append((f"{name}.svg", svg))
                return {"type": "svg", "id": name, **node, "file": f"assets/{name}.svg", "box": svg_box}
        name = self.asset_name(base)
        job = self.render_job(layers, forced, hide_text=not bake)
        unit["jobs"].append({"node": name, "file": f"assets/{name}.{self.fmt}", "trim": True, **job})
        out = {"type": "image", "id": name, **node, "file": f"assets/{name}.{self.fmt}", "box": None,
               "text_baked": bake}
        if cl["items"][0]["kind"] == "warp":  # what the warped text says, for the agent (alt text, fields)
            out["content"] = cl["items"][0]["content"]
            out["warp"] = cl["items"][0]["warp"]
        if allowed:  # decided after the render (run): CSS when Chromium draws it like Photoshop did
            out["_css"] = {"cands": cands, "hints": self.gradient_hints(layers), "box_id": f"b{layers[0].layer_id}",
                           "svg": (f"{name}.svg", svg, svg_box) if svg is not None else None}
        return out

    def plan_unit(self, slug: str, kind: str, scr: P.Screen, children: list, forced: set[int],
                  root=None) -> dict:
        unit = {"unit": slug, "kind": kind, "screen": scr.slug, "size": [scr.w, scr.h], "jobs": [], "svgs": [],
                "background": [], "states": [], "hidden_skipped": []}
        tree = self.plan_children(children, scr, forced, unit, None, clean_name(root.name) if root else None,
                                  allow_bg=kind == "screen", parent_text=self.first_text(root, forced) if root else None)
        if unit["background"]:
            bg_ext = "jpg" if self.fmt == "png" else self.fmt
            name = self.asset_name("bg" if kind == "screen" else f"{slug}_bg")
            job = self.render_job(unit["background"], forced, hide_text=True, transparent=False)
            unit["jobs"].insert(0, {"node": name, "file": f"assets/{name}.{bg_ext}", "trim": False, **job})
            bg = {"type": "background", "id": name, "z": 0, "psd": [l.layer_id for l in unit["background"]],
                  "file": f"assets/{name}.{bg_ext}", "box": [0, 0, scr.w, scr.h]}
            # a single fill / flat colour / gradient background: CSS on the stage when it checks out
            cands = []
            if len(unit["background"]) == 1:
                c = self.css_candidate(unit["background"][0], scr)
                if c is not None and c["box"] == [0, 0, scr.w, scr.h]:
                    cands.append(c)
            bg["_css"] = {"cands": cands, "hints": self.gradient_hints(unit["background"]), "box_id": name,
                          "svg": None, "full": True}
            tree.insert(0, bg)
        unit["tree"] = tree
        return unit


def walk_nodes(nodes):
    for n in nodes:
        yield n
        yield from walk_nodes(n.get("children", []))


class Duplicates:
    """The same artwork cut from several places (a flag in every match row, the popup close button of every popup)
    becomes one file: identical pixels, or a difference of at most NEAR channel levels (render rounding), same size and
    format. The kept name is the shortest of the group (`wc_flag` over `wc_flag_10`); the others are deleted and their
    nodes point to it."""

    NEAR = 4
    NEAR_MAX_AREA = 1_000_000  # near-equality is checked for images up to this many pixels (memory)

    def __init__(self) -> None:
        self.exact: dict[tuple, list[str]] = {}
        self.arrays: dict[tuple, list[tuple[tuple, np.ndarray]]] = {}  # (size, suffix) -> [(exact key, pixels)]

    def add(self, file: str, im: Image.Image) -> None:
        a = np.asarray(im.convert("RGBA"))
        key = (im.size, Path(file).suffix, hashlib.sha1(a.tobytes()).hexdigest())
        if key in self.exact:
            self.exact[key].append(file)
            return
        group = (im.size, Path(file).suffix)
        if im.width * im.height <= self.NEAR_MAX_AREA:
            for other, b in self.arrays.get(group, []):
                if int(np.abs(a.astype(np.int16) - b).max()) <= self.NEAR:
                    self.exact[other].append(file)
                    return
            self.arrays.setdefault(group, []).append((key, a.astype(np.int16)))
        self.exact[key] = [file]

    def merge(self, out: Path, log=print) -> dict[str, str]:
        """Delete the duplicates; -> {removed file: kept file}."""
        remap = {}
        for files in self.exact.values():
            if len(files) < 2:
                continue
            keep = min(files, key=lambda f: (len(Path(f).stem), f))
            for f in files:
                if f != keep:
                    remap[f] = keep
                    (out / f).unlink(missing_ok=True)
        if remap:
            log(f"assets: {len(remap)} duplicate image(s) merged into {len(set(remap.values()))} file(s)")
        return remap


def dedup_svgs(out: Path) -> dict[str, str]:
    """Identical SVG files (same markup) -> one file, shortest name kept."""
    groups: dict[str, list[str]] = {}
    for f in sorted((out / "assets").glob("*.svg")) if (out / "assets").is_dir() else []:
        groups.setdefault(f.read_text(encoding="utf-8"), []).append(f"assets/{f.name}")
    remap = {}
    for files in groups.values():
        keep = min(files, key=lambda f: (len(Path(f).stem), f))
        for f in files:
            if f != keep:
                remap[f] = keep
                (out / f).unlink(missing_ok=True)
    return remap


def record_duplicates(out: Path, remap: dict[str, str], cut: set[str]) -> None:
    """<out>/duplicates.json: every file name a cut ever merged -> the file it lives in now (kept across re-cuts),
    so `install` can move the project's references to it."""
    f = out / "duplicates.json"
    old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    allm = {k: v for k, v in {**old, **remap}.items() if k not in cut}  # a name cut again is its own file
    for k in list(allm):  # follow chains a -> b -> c, never to a name that is cut again
        seen = {k}
        while allm[k] in allm and allm[k] not in seen:
            seen.add(allm[k])
            allm[k] = allm[allm[k]]
    if allm:
        f.write_text(json.dumps(allm, indent=1, sort_keys=True), encoding="utf-8")


TEXT_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".scss", ".css", ".html", ".md", ".json")


def rewrite_file_refs(files, moves: dict[str, str]) -> int:
    """Replace image file names (`wc_bg_6.png` -> `wc_bg_4.png`, whole names only) in text files; -> files changed."""
    if not moves:
        return 0
    rx = re.compile(r"(?<![\w.-])(" + "|".join(re.escape(n) for n in sorted(moves, key=len, reverse=True))
                    + r")(?![\w-])")
    changed = 0
    for p in files:
        t = p.read_text(encoding="utf-8", errors="ignore")
        t2 = rx.sub(lambda m: moves[m.group(1)], t)
        if t2 != t:
            p.write_text(t2, encoding="utf-8")
            changed += 1
    return changed


def design_text_files(out: Path) -> list[Path]:
    """Files derived from earlier cuts that name asset files: drafts/rounds, react output, popups.json/md. Manifests
    are rewritten by the cut itself; mapping.json holds element ids, not file names."""
    keep = []
    for p in out.rglob("*"):
        rel = p.relative_to(out).parts
        if not p.is_file() or p.suffix not in TEXT_SUFFIXES or rel[0] in ("assets", ".cache", "verify") \
                or p.name in ("manifest.json", "mapping.json", "spec.json", "duplicates.json"):
            continue
        keep.append(p)
    return keep


def run(psd_path: Path, psd, spec: dict, out: Path, renderer: str, fmt: str = "png", prefix: str = "",
        log=print) -> list[dict]:
    mp = out / "mapping.json"
    split: dict[int, str | None] = {}
    hide_from_base: set[int] = set()
    for s in (json.loads(mp.read_text(encoding="utf-8")).get("split", []) if mp.exists() else []):
        if isinstance(s, dict):
            split[int(s["id"])] = s.get("name")
            if s.get("hide_from_base"):
                hide_from_base.add(int(s["id"]))
        else:
            split[int(s)] = None
    if split:
        log(f"plan: {len(split)} layer(s) split out per mapping.json")
    pl = Planner(psd, spec, psd_path, fmt, prefix, split, hide_from_base)
    units: list[dict] = []
    queue = []
    for s in spec["screens"]:
        scr = pl.screens[s["slug"]]
        roots = list(psd) if scr.layer_id is None else list(pl.idx[scr.layer_id])
        queue.append((s["slug"], "screen", scr, roots, set(), None))
    while queue:
        slug, kind, scr, children, forced, root = queue.pop(0)
        unit = pl.plan_unit(slug, kind, scr, children, forced, root)
        unit["reference"] = str(out / scr.slug / "reference.png") if kind == "screen" else str(out / slug / "reference.png")
        units.append(unit)
        for g in unit["states"]:
            if len([u for u in units if u["kind"] == "state"]) + len([q for q in queue if q[1] == "state"]) >= 32:
                break
            sslug = pl.unique(f"{scr.slug}__{clean_name(g.name) or 'state'}")
            f = forced | {l.layer_id for l in lineage(g)}
            queue.append((sslug, "state", scr, list(g), f, g))
            unit.setdefault("state_units", []).append(sslug)
            # reference for the state: the group alone, with its text, on the screen
            job = pl.render_job([g], f, hide_text=False)
            unit["jobs"].append({"node": f"__ref__{sslug}", "file": str(out / sslug / "reference.png"),
                                 "trim": False, "reference_for": sslug, **job})
        unit["states"] = [g.layer_id for g in unit["states"]]
        unit["background"] = [l.layer_id for l in unit["background"]]

    all_jobs = [(u, j) for u in units for j in u["jobs"]]
    for u, j in all_jobs:  # render only the unit's screen (an artboard), not the whole canvas
        s = pl.screens[u["screen"]]
        rect = [max(0, s.x), max(0, s.y), min(psd.width, s.x + s.w), min(psd.height, s.y + s.h)]
        whole = rect == [0, 0, psd.width, psd.height] or s.layer_id is None
        j["crop"] = None if whole else rect
        j["screen"] = None if whole else s.layer_id
    rc = RenderCache(out, psd_path, renderer)
    jobs = [j for _, j in all_jobs]
    n_local = render.mark_local(renderer, psd, jobs)
    todo = sum(1 for j in jobs if not (rc.dir / f"{rc.key(j)}.png").exists())
    log(f"plan: {len(units)} unit(s), {len(all_jobs)} render job(s) ({len(all_jobs) - todo} cached), "
        f"renderer={renderer}")
    if renderer == "photoshop":
        log(f"photoshop: {len(jobs) - n_local} job(s), {n_local} composed locally")
    if (out / "assets").is_dir():  # re-cut: drop images of the previous plan
        for f in (out / "assets").iterdir():
            if f.is_file():
                f.unlink()
    by_node = {}
    same = Duplicates()
    nodes = {n["id"]: n for u in units for n in walk_nodes(u["tree"]) if n.get("id")}

    def save(j, im, x, y):
        warns = render.save_image(im, out / j["file"])
        if renderer == "psd-tools":
            warns.append("rendered by psd-tools (approximate: some effects/adjustments are not reproduced)")
        by_node[j["node"]] = {"box": [x, y, im.width, im.height], "warnings": warns}
        same.add(j["file"], im)

    for u in units:  # re-cut: references of the previous plan's CSS boxes
        shutil.rmtree(out / u["unit"] / "css", ignore_errors=True)
    pending = []  # renders that may be drawn with CSS: decided once every render is in (one browser session)
    held: dict[str, tuple] = {}
    stream = cached_render(lambda js: render.render(renderer, psd_path, psd, js, log), rc, jobs)
    for idx, im in stream:
        u, j = all_jobs[idx]
        scr = pl.screens[u["screen"]]
        if isinstance(im, str):
            by_node[j["node"]] = {"error": im}
            log(f"FAIL {j['file']}: {im}")
            continue
        if j["crop"] is None:
            im = im.crop((scr.x, scr.y, scr.x + scr.w, scr.y + scr.h))
        elif im.size != (scr.w, scr.h):  # screen partly outside the canvas: place the clamped crop on the screen
            full = Image.new("RGBA", (scr.w, scr.h), (0, 0, 0, 0))
            full.paste(im, (j["crop"][0] - scr.x, j["crop"][1] - scr.y))
            im = full
        x, y = 0, 0
        if j["trim"]:
            bbox = im.getchannel("A").getbbox()
            if bbox is None:
                by_node[j["node"]] = {"error": "render is fully transparent"}
                log(f"FAIL {j['file']}: render is fully transparent")
                continue
            im = im.crop(bbox)
            x, y = bbox[0], bbox[1]
        if "reference_for" in j:
            dest = Path(j["file"])
            flat = Image.new("RGBA", im.size, (0, 0, 0, 255))
            flat.alpha_composite(im)
            dest.parent.mkdir(parents=True, exist_ok=True)
            flat.convert("RGB").save(dest)
            continue
        node = nodes.get(j["node"]) or {}
        if j["node"].startswith("__whole__") or "_peel" in node:  # a split cluster: decided after the CSS boxes
            held[j["node"]] = (j, im.convert("RGBA"), x, y)
            continue
        pend = node.get("_css")
        if pend is not None:
            im = im.convert("RGBA")
            fit = cssbox.fit_pixels(np.asarray(im), pend["hints"])
            if pend["cands"] or fit is not None:
                pending.append((u, j, im, x, y, fit))
                continue
        save(j, im, x, y)

    drawn = decide_css(pending, nodes, pl, out, save, log)
    n_split = resolve_splits(units, nodes, held, out, save, drawn)
    if n_split:
        log(f"assets: {n_split} panel(s) under other art drawn with CSS, the art above cut alone")
    remap = same.merge(out, log)

    for u in units:
        for fname, svg in u.pop("svgs"):
            (out / "assets").mkdir(parents=True, exist_ok=True)
            (out / "assets" / fname).write_text(svg, encoding="utf-8")
    remap.update(dedup_svgs(out))
    cut = {f"assets/{f.name}" for f in (out / "assets").iterdir() if f.is_file()} if (out / "assets").is_dir() else set()
    record_duplicates(out, remap, cut)
    n = rewrite_file_refs(design_text_files(out), {Path(k).name: Path(v).name for k, v in remap.items()})
    if n:
        log(f"assets: merged file names updated in {n} earlier draft/react file(s) of {out}")
    for u in units:
        for n in walk_nodes(u["tree"]):
            if n.get("file") in remap:
                n["file"] = remap[n["file"]]
            if n["type"] in ("image", "background") and not n.get("css"):
                r = by_node.get(n["id"], {"error": "not rendered"})
                if "error" in r:
                    n["error"] = r["error"]
                else:
                    n["box"] = r["box"]
                    if r["warnings"]:
                        n["warnings"] = r["warnings"]
            n.pop("_css", None)
        u["jobs_count"] = len(u.pop("jobs"))
        udir = out / u["unit"]
        udir.mkdir(parents=True, exist_ok=True)
        (udir / "manifest.json").write_text(json.dumps(u, ensure_ascii=False, indent=1), encoding="utf-8")
        counts = {}
        for n in walk_nodes(u["tree"]):
            counts[n["type"]] = counts.get(n["type"], 0) + 1
        log(f"[{u['unit']}] " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) + f" -> {udir / 'manifest.json'}")
    n_img = sum(1 for f in cut if not f.endswith(".svg"))
    log(f"assets: {sum(drawn.values())} layer(s) drawn with CSS (shape {drawn['shape']}, fill {drawn['fill']}, "
        f"pixels {drawn['pixels']}), {n_img} image(s) saved")
    return units


def resolve_splits(units: list[dict], nodes: dict, held: dict, out: Path, save, drawn: dict) -> int:
    """Clusters planned as a CSS box (their bottom shape) + an image of the rest (Planner.cluster_nodes): the split
    stands when the box checked out and the box's render under the rest's render composes like the render of the
    whole cluster; otherwise the whole render is the rest node's image (its layers and name) and the box goes."""
    kept = 0
    drop: set[int] = set()
    for n in list(nodes.values()):
        peel = n.pop("_peel", None)
        if peel is None:
            continue
        base = peel["base"]
        b_render = base.pop("_render", None)
        rest, whole = held.get(n["id"]), held.get(peel["whole"])
        if base["type"] == "box" and rest is not None and (whole is None or _composes(b_render, rest, whole)):
            save(*rest)
            kept += 1
            continue
        if whole is None:  # the whole cluster did not render: keep what rendered
            if rest is not None:
                save(*rest)
            if base["type"] != "box" and b_render is not None:
                save(*b_render)
            continue
        if base["type"] == "box":
            drawn[base["css_from"]] -= 1
            (out / base["ref"]).unlink(missing_ok=True)
        drop.add(id(base))
        _, im, x, y = whole
        j = rest[0] if rest is not None else {"node": n["id"], "file": n["file"]}
        save({"node": n["id"], "file": j["file"]}, im, x, y)
        n["psd"], n["name"] = peel["layers"], peel["name"]

    def prune(ns):
        out_ = [c for c in ns if id(c) not in drop]
        for c in out_:
            if "children" in c:
                c["children"] = prune(c["children"])
        return out_
    if drop:
        for u in units:
            u["tree"] = prune(u["tree"])
    return kept


def _composes(base, rest, whole) -> bool:
    """The base render under the rest render equals the whole render (normal blending all the way)."""
    parts = [base, rest, whole]
    if any(p is None for p in parts):
        return False
    x0 = min(p[2] for p in parts)
    y0 = min(p[3] for p in parts)
    x1 = max(p[2] + p[1].width for p in parts)
    y1 = max(p[3] + p[1].height for p in parts)
    a = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
    for _, im, x, y in (base, rest):
        a.alpha_composite(im, (x - x0, y - y0))
    b = Image.new("RGBA", a.size, (0, 0, 0, 0))
    b.alpha_composite(whole[1], (whole[2] - x0, whole[3] - y0))
    ca, cb = cssbox._composites(np.asarray(a)), cssbox._composites(np.asarray(b))
    d = np.abs(ca.astype(np.int32) - cb).max(axis=2)
    return float(d.mean()) <= 1.0 and float(np.percentile(d, 99.9)) <= 8


def decide_css(pending: list, nodes: dict, pl: Planner, out: Path, save, log) -> dict[str, int]:
    """Each pending render becomes a CSS box (or the CSS stage background) when Chromium draws one of its
    candidates (shape / fill data first, then the pixel fit) like Photoshop rendered it; else its image is saved
    (or its SVG, for a plain vector shape). A CSS box keeps the render as reference (<unit>/css/<id>.png, `ref`,
    `ref_box`). -> {"shape": n, "fill": n, "pixels": n}"""
    drawn = {"shape": 0, "fill": 0, "pixels": 0}
    with cssbox.Verifier() as ver:
        for u, j, im, x, y, fit in pending:
            node = nodes[j["node"]]
            pend = node["_css"]
            scr = pl.screens[u["screen"]]
            arr = np.asarray(im)
            tries = [(c["box"], c["css"], c["from"]) for c in pend["cands"]]
            if fit is not None:
                fx, fy, fw, fh = fit["box"]
                tries.append(([fx + x, fy + y, fw, fh], fit["css"], "pixels"))
            won = None
            for box, css, src in tries:
                if pend.get("full") and box != [0, 0, scr.w, scr.h]:
                    continue  # the stage background covers the stage
                r = ver.check(arr, (x, y), box, css, (scr.w, scr.h))
                if r is None:
                    break
                if r["ok"]:
                    won = (box, css, src, r)
                    break
                if os.environ.get("PSD2UI_CSS_DEBUG"):
                    log(f"css: {node.get('name', node['id'])!r} {node['id']} {src} rejected {r} {box} {css}")
            if won is None:
                if pend.get("peel"):  # its cluster is decided as a whole (resolve_splits)
                    node["_render"] = (j, im, x, y)
                    continue
                if pend.get("svg"):
                    fname, svg, sbox = pend["svg"]
                    u["svgs"].append((fname, svg))
                    keep = {k: node[k] for k in ("z", "psd", "name") if k in node}
                    node.clear()
                    node.update({"type": "svg", "id": fname[:-4], **keep, "file": f"assets/{fname}", "box": sbox})
                else:
                    save(j, im, x, y)
                continue
            box, css, src, r = won
            drawn[src] += 1
            bid = pend["box_id"]
            cdir = out / u["unit"] / "css"
            cdir.mkdir(parents=True, exist_ok=True)
            im.save(cdir / f"{bid}.png")
            ref = {"ref": f"{u['unit']}/css/{bid}.png", "ref_box": [x, y, im.width, im.height], "css_diff": r["mean"]}
            if node["type"] == "background":
                node.pop("file", None)
                node.update({"css": css, "css_from": src, **ref})
                continue
            keep = {k: node[k] for k in ("z", "psd", "name") if k in node}
            node.clear()
            node.update({"type": "box", "id": bid, **keep, "box": box, "css": css, "css_from": src, **ref})
            if pend.get("peel"):
                node["_render"] = (j, im, x, y)
    if ver.error:
        log(f"assets: no Chromium to check CSS boxes ({ver.error}): every candidate stays an image")
    return drawn
