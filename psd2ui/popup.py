"""Popups in frame mode (mapping.json "popups": "frame", the default).

A design has two modal frames (normal, and `modal-large` for rules/history) and one alert frame, drawn like the
normal modal. Instead of building every popup from scratch, the project's own popup styles are themed from the
design and each popup only gets its content:

  - frames: for each class (large / normal modal, alert) the most representative unit gives the frame panel (its
    image, ignoring a full-stage dim layer), the title (topmost text in the top band: position + text style), the
    close button, the action button and the content area (union of what the other popups of the class put there)
  - theme: one managed `// psd2ui:modal-theme` block appended to src/styles/base/_modal.scss restyles
    `.ReactModal__Content` (normal), `.ReactModal__Content.modal-large` and `.swal2-popup` (alert) with them
  - content: everything else of a popup, laid out by the page draft (draft.Draft) relative to the content area ->
    `Modal<Name>.tsx` + `.module.scss` on the project's <Modal>, or a showSuccess/showError/showConfirm call whose
    customHtml is styled by a small `// psd2ui:<unit>` block

`prepare` writes <out>/popups.json (the theme + one plan per popup unit, read by layout/react/verify) and
<out>/popups.md (what was chosen and why).
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from . import draft as D
from . import fonts
from . import psd as P
from .react import POPUP_AREA as AREA
from .react import POPUP_BODY as BODY
from .react import POPUP_THEME_CLASSES as THEME_CLASSES

MODES = ("frame", "manual")
SIZES = ("large", "normal")
CLOSE_NAME, BUTTON_NAME = "popup_close", "popup_button"
PLAN_FILE, REPORT_FILE = "popups.json", "popups.md"
THEME_BLOCK = "modal-theme"
MODAL_ROOT = ".ReactModal__Content"
ALERT_ROOT = ".swal2-container .swal2-popup.popup-alert"
# BODY: root of a popup's own content; AREA: wrapper class of a modal whose content does not fit the class content
# area; THEME_CLASSES: classes of the popup components and the theme, never used for content

_CLOSE = re.compile(r"^(?:x|btn x|icon x|nut x)$|\b(?:close|dong|exit|thoat)\b")
_BUTTON = re.compile(r"\b(?:btn|button|nut)\b")
_LARGE_HINT = re.compile(r"\b(?:the le|rules?|lich su|history|huong dan|guide)\b")


def _words(s: str) -> str:
    return P.slugify(s).replace("_", " ")


def mode(mp: dict) -> str:
    return mp.get("popups", "frame")


def info(unit: str, mp: dict) -> tuple[str, str, str] | None:
    """(role, class slug, alert_type) for a popup unit of mapping.json, else None.
    ModalRules -> slug 'rules' -> alert class .popup-rules."""
    u = mp.get("units", {}).get(unit, {})
    role = u.get("role")
    if role not in ("modal", "alert"):
        return None
    comp = re.sub(r"^(Modal|Popup|Alert)(?=[A-Z])", "", u.get("component") or "") or unit.split("__")[-1]
    slug = re.sub(r"[^a-z0-9]+", "-", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", comp).lower()).strip("-")
    return role, slug, u.get("alert_type", "success")


def is_close_name(name: str) -> bool:
    return bool(_CLOSE.search(_words(name)))


def is_button_name(name: str) -> bool:
    w = _words(name)
    return bool(_BUTTON.search(w)) and not _CLOSE.search(w)


# ------------------------------------------------------------------------------------------- tree helpers

def _walk(nodes: list[dict], parent: dict | None = None):
    for n in nodes:
        yield n, parent
        if n["type"] == "group":
            yield from _walk(n.get("children", []), n)


def _area(b) -> float:
    return b[2] * b[3]


def _full_stage(n: dict, size) -> bool:
    b = n.get("box")
    return bool(b) and b[2] >= 0.9 * size[0] and b[3] >= 0.9 * size[1]


def panel(tree: list[dict], size) -> dict | None:
    """The frame panel of a popup unit: its largest image, a full-stage dim layer left out."""
    imgs = [n for n, _ in _walk(tree) if n["type"] == "image" and n.get("box") and not _full_stage(n, size)]
    return max(imgs, key=lambda n: _area(n["box"]), default=None)


def prune(nodes: list[dict], drop: set[str]) -> list[dict]:
    """The tree without the `drop` ids; groups left empty disappear."""
    out = []
    for n in nodes:
        if n.get("id") in drop:
            continue
        if n["type"] == "group":
            kids = prune(n.get("children", []), drop)
            if kids:
                out.append({**n, "children": kids})
            continue
        out.append(n)
    return out


def _similar(a, b, tol: float = 0.04) -> bool:
    return abs(a[0] - b[0]) <= tol * max(a[0], b[0]) and abs(a[1] - b[1]) <= tol * max(a[1], b[1])


# ------------------------------------------------------------------------------------------- mapping prefill

def classify(panels: dict[str, tuple[float, float]], roles: dict[str, str],
             hints: dict[str, str] | None = None) -> dict[str, tuple[str, str]]:
    """{modal unit: (size, why)}. Frame panels of all popups (alerts included: they are drawn like the normal modal)
    are grouped by size; with one size every modal is normal. Otherwise the two most used sizes are the classes (the
    bigger frame = large), other modals go to the nearer one by area, and a name/title saying rules / history makes a
    modal large."""
    hints = hints or {}
    groups: list[list[str]] = []
    for u in sorted(panels, key=lambda u: -_area((0, 0, *panels[u]))):
        g = next((g for g in groups if _similar(panels[g[0]], panels[u])), None)
        (g.append(u) if g is not None else groups.append([u]))
    size_of = lambda g: panels[g[0]]  # noqa: E731
    out: dict[str, tuple[str, str]] = {}
    modals = [u for u in panels if roles.get(u) == "modal"]
    if len(groups) <= 1:
        return {u: ("normal", "one frame size in the design") for u in modals}
    big, small = sorted(sorted(groups, key=lambda g: (-len(g), -_area((0, 0, *size_of(g)))))[:2],
                        key=lambda g: -_area((0, 0, *size_of(g))))
    fmt = lambda g: f"{size_of(g)[0]:.0f}x{size_of(g)[1]:.0f}"  # noqa: E731
    for u in modals:
        if _LARGE_HINT.search(f" {hints.get(u, '')} "):
            out[u] = ("large", f"name/title says rules or history ({hints[u].strip()!r})")
        elif u in big:
            out[u] = ("large", f"frame {fmt(big)}, the bigger of the two frame sizes ({len(big)} popup(s))")
        elif u in small:
            out[u] = ("normal", f"frame {fmt(small)}, the smaller of the two frame sizes ({len(small)} popup(s))")
        else:
            a = math.log(_area((0, 0, *panels[u])))
            near = min((big, small), key=lambda g: abs(a - math.log(_area((0, 0, *size_of(g))))))
            out[u] = ("large" if near is big else "normal",
                      f"frame {panels[u][0]:.0f}x{panels[u][1]:.0f}, nearest to {fmt(near)}")
    return out


def frame_splits(units: list[dict], roles: dict[str, str], idx: dict[int, dict]) -> list[dict]:
    """split proposals that cut a popup's frame panel alone: the close button (x / close / đóng -> popup_close) and
    the action button (btn … -> popup_button) merged into the frame image. The panel layer itself (the largest one)
    stays."""
    out = []
    for u in units:
        if roles.get(u["unit"]) not in ("modal", "alert"):
            continue
        p = panel(u["tree"], u["size"])
        if not p or not p.get("psd"):
            continue
        roots = [idx[i] for i in p["psd"] if i in idx]
        if len(roots) == 1 and roots[0].get("children"):
            roots = [c for c in roots[0]["children"] if c.get("visible", True)]
        if len(roots) < 2:
            continue
        base = max((r for r in roots if r.get("w")), key=lambda r: r["w"] * r["h"], default=None)
        got = set()
        for r in roots:
            if r is base:
                continue
            kind = CLOSE_NAME if is_close_name(r["name"]) else BUTTON_NAME if is_button_name(r["name"]) else None
            if kind and kind not in got:
                got.add(kind)
                what = "close button" if kind == CLOSE_NAME else "action button"
                out.append({"id": r["id"], "name": kind,
                            "note": f"guess: {what} {r['name']!r} baked into the popup frame {p['name']!r} of "
                                    f"{u['unit']}: cut out so the frame panel is alone (popup theme)"})
    return out


# ------------------------------------------------------------------------------------------- frame extraction

def parts(manifest: dict, splits: dict[int, str | None]) -> dict:
    """Frame pieces of one popup unit: panel, full-stage dims, close, action button (image or image + label group),
    title (topmost text in the top band of the panel) and the content (the rest, as a pruned tree)."""
    size = manifest["size"]
    tree = manifest["tree"]
    nodes = list(_walk(tree))
    dims = [n for n, _ in nodes if n["type"] in ("image", "box", "svg") and _full_stage(n, size)]
    pan = panel(tree, size)
    res = {"size": size, "panel": pan, "dims": dims, "close": None, "button": None, "button_image": None,
           "button_text": None, "title": None, "why": {}}
    if pan is None:
        res["content"] = prune(tree, {n["id"] for n in dims})
        return res
    px, py, pw, ph = pan["box"]
    named = lambda n, name: any(splits.get(i) == name for i in n.get("psd") or [])  # noqa: E731
    imgs = [n for n, _ in nodes if n["type"] == "image" and n is not pan and n not in dims and n.get("box")]
    close = next((n for n in imgs if named(n, CLOSE_NAME)), None)
    if close is not None:
        res["why"]["close"] = f"split {CLOSE_NAME}"
    else:
        close = next((n for n in imgs if "," not in n.get("name", "") and is_close_name(n.get("name", ""))
                      and n["box"][1] + n["box"][3] / 2 <= py + 0.35 * ph), None)
        if close is not None:
            res["why"]["close"] = f"image named {close['name']!r} at the top of the frame"
    res["close"] = close
    btn = next((n for n in imgs if named(n, BUTTON_NAME)), None)
    if btn is not None:
        res["why"]["button"] = f"split {BUTTON_NAME}"
    else:
        cands = [n for n, _ in nodes if n["type"] in ("image", "group") and n is not pan and n is not close
                 and n.get("box") and is_button_name(n.get("name", "")) and "," not in n.get("name", "")
                 and n["box"][1] + n["box"][3] / 2 >= py + 0.6 * ph
                 and abs(n["box"][0] + n["box"][2] / 2 - (px + pw / 2)) <= 0.15 * pw]
        btn = max(cands, key=lambda n: _area(n["box"]), default=None)
        if btn is not None:
            res["why"]["button"] = f"{btn['type']} named {btn['name']!r}, centred at the bottom of the frame"
    if btn is not None:
        inner = [n for n, _ in _walk([btn])]
        res["button"] = btn
        res["button_image"] = max((n for n in inner if n["type"] == "image"), key=lambda n: _area(n["box"]),
                                  default=None)
        res["button_text"] = next((n for n in inner if n["type"] == "text"), None)
    in_btn = {n["id"] for n, _ in _walk([btn])} if btn is not None else set()
    texts = [n for n, _ in nodes if n["type"] == "text" and n.get("box") and n["id"] not in in_btn
             and py - 0.05 * ph <= n["box"][1] <= py + 0.3 * ph]
    res["title"] = min(texts, key=lambda n: (n["box"][1], -float(n["css"]["font-size"].rstrip("px"))), default=None)
    drop = {n["id"] for n in [pan, *dims, close, btn] if n is not None}
    res["content"] = prune(tree, drop)  # the title is removed later, only when the theme shows it
    return res


def _bounds(d: D.Draft, nodes: list[dict]) -> list[float] | None:
    bs = [b for b in (d.bounds(n) for n in nodes) if b]
    if not bs:
        return None
    x0, y0 = min(b[0] for b in bs), min(b[1] for b in bs)
    return [x0, y0, max(b[0] + b[2] for b in bs) - x0, max(b[1] + b[3] for b in bs) - y0]


def _rel(b, pan_box, frame_size=None) -> list[float]:
    """A stage box relative to the theme frame. A popup whose own frame has another size keeps its place relative to
    the frame centre (the overlay centres both), so frame_size = the theme frame's size."""
    fw, fh = frame_size or pan_box[2:]
    ox, oy = pan_box[0] + pan_box[2] / 2 - fw / 2, pan_box[1] + pan_box[3] / 2 - fh / 2
    return [round(b[0] - ox, 2), round(b[1] - oy, 2), round(b[2], 2), round(b[3], 2)]


def _title_style(n: dict, font_table: dict) -> dict:
    face, _ = fonts.lookup(font_table, n["font_postscript"])
    css = {k: v for k, v in n["css"].items() if k not in ("text-align", "font-family", "font-weight")}
    return {"font-family": f"\"{face['family']}\"", "font-weight": str(face["weight"]), **css}


def _title_theme(n: dict, pan_box, font_table: dict) -> dict:
    """Title band: the panel's width, centred on the representative title, at its line box top."""
    lb, extra = D.line_box(n, font_table)
    px, py, pw, _ = pan_box
    cx = lb[0] + lb[2] / 2
    left = cx - pw / 2
    t = {"text": n["content"], "box": [round(left - px, 2), round(lb[1] - py, 2), pw, round(lb[3], 2)],
         "css": {**_title_style(n, font_table), "white-space": extra.get("white-space", "pre")},
         "font_postscript": n["font_postscript"], "lines": len(n["content"].split("\n")), "frame_w": pw}
    if n.get("transform"):
        ox, oy = n["transform"]["origin"]
        t["css"]["transform-origin"] = f"{D._px(ox - left)} {D._px(oy - lb[1])}"
    return t


def title_fits(n: dict, pan_box, title: dict, font_table: dict) -> tuple[bool, str, list[float]]:
    """Whether a popup's title is drawn like the theme title (same style, about the same place: centre offset from the
    frame centre, distance from the frame top): then it is the component's title, else it stays part of the content.
    Returns (fits, why, [dx, dy] from the theme title)."""
    c, tc = n["css"], title["css"]
    if n["font_postscript"] != title["font_postscript"]:
        return False, f"font {n['font_postscript']} vs theme {title['font_postscript']}", [0, 0]
    for k in ("font-size", "color", "transform", "text-shadow", "letter-spacing"):
        if c.get(k) != tc.get(k):
            return False, f"{k} {c.get(k)} vs theme {tc.get(k)}", [0, 0]
    if len(n["content"].split("\n")) != title["lines"]:
        return False, "different number of lines", [0, 0]
    lb, _ = D.line_box(n, font_table)
    size = float(c["font-size"].rstrip("px"))
    tol = max(8.0, size * 0.15)  # one frame class: a few px of designer drift is still the same title
    dx = round((lb[0] + lb[2] / 2 - (pan_box[0] + pan_box[2] / 2)) - (title["box"][0] + title["box"][2] / 2
                                                                       - title["frame_w"] / 2), 1)
    dy = round((lb[1] - pan_box[1]) - title["box"][1], 1)
    if abs(dx) > tol or abs(dy) > tol:
        return False, f"placed differently in the frame (dx {dx:+.0f}, dy {dy:+.0f} px)", [dx, dy]
    return True, "same style and place as the theme title", [dx, dy]


def _pick(cands: list[str], peers: list[str], pp: dict) -> tuple[str, str]:
    """Most representative unit: its frame size is shared by the most popups of the class (and its look-alikes),
    then it has a close, a button, a title, then the least content (the cleanest frame)."""
    def same(u):
        return sum(1 for v in peers if v != u and pp[v]["panel"] and _similar(pp[u]["panel"]["box"][2:],
                                                                           pp[v]["panel"]["box"][2:]))
    key = lambda u: (-same(u), pp[u]["close"] is None, pp[u]["button"] is None, pp[u]["title"] is None,  # noqa: E731
                     _count(pp[u]), u)
    rep = min(cands, key=key)
    w, h = pp[rep]["panel"]["box"][2:]
    return rep, (f"frame {w:.0f}x{h:.0f} shared by {same(rep) + 1} popup(s)"
                 + "".join(f", {k}" for k in ("close", "button", "title") if pp[rep][k] is not None)
                 + f", {_count(pp[rep])} content element(s)")


def _count(p: dict) -> int:
    """Content elements of a unit besides its title."""
    return len(prune(p["content"], {p["title"]["id"]} if p["title"] else set()))


def prepare(out: Path, mp: dict, font_table: dict, log=print) -> dict | None:
    """Frame extraction + theme + per-popup plan -> <out>/popups.json and popups.md. None when the design has no
    popup unit."""
    manifests = {d.name: json.loads((d / "manifest.json").read_text(encoding="utf-8"))
                 for d in sorted(out.iterdir()) if (d / "manifest.json").exists()}
    pops = [u for u in manifests if info(u, mp)]
    if not pops:
        return None
    splits: dict[int, str | None] = {}
    for s in mp.get("split", []):
        if isinstance(s, dict):
            splits[int(s["id"])] = s.get("name")
    pp = {u: parts(manifests[u], splits) for u in pops}
    roles = {u: info(u, mp)[0] for u in pops}
    sizes = {u: mp["units"][u].get("size") for u in pops if roles[u] == "modal"}
    guessed = {}
    if any(s not in SIZES for s in sizes.values()):
        panels = {u: tuple(pp[u]["panel"]["box"][2:]) for u in pops if pp[u]["panel"]}
        hints = {u: f"{_words(u.split('__')[-1])} {_words(pp[u]['title']['content']) if pp[u]['title'] else ''}"
                 for u in panels}
        guessed = classify(panels, roles, hints)
        for u, s in sizes.items():
            if s not in SIZES:
                sizes[u] = guessed.get(u, ("normal", ""))[0]
                log(f"popups: {u} has no \"size\" in mapping.json: {sizes[u]} ({guessed.get(u, ('', 'no frame'))[1]})")
    cls_of = {u: (sizes[u] if roles[u] == "modal" else "alert") for u in pops}
    members = {c: [u for u in pops if cls_of[u] == c and pp[u]["panel"]] for c in ("large", "normal", "alert")}
    look = {"large": members["large"], "normal": members["normal"] + members["alert"],
            "alert": members["alert"] + members["normal"]}
    theme: dict[str, dict] = {}
    plans: dict[str, dict] = {}
    for c in ("large", "normal", "alert"):
        cands = members[c] or (members["alert"] if c == "normal" else members["normal"] if c == "alert" else [])
        if not cands:
            continue
        rep, why = _pick(cands, look[c], pp)
        r = pp[rep]
        pb = r["panel"]["box"]
        W, H = r["size"]
        t = {"rep": rep, "why": why + ("" if members[c] else f" (no {c} popup: taken from a look-alike class)"),
             "frame": {"id": r["panel"]["id"], "file": r["panel"]["file"], "box": pb,
                       "offset": [round(pb[0] + pb[2] / 2 - W / 2, 2), round(pb[1] + pb[3] / 2 - H / 2, 2)]},
             "title": _title_theme(r["title"], pb, font_table) if r["title"] else None,
             "close": {"id": r["close"]["id"], "file": r["close"]["file"], "box": _rel(r["close"]["box"], pb)}
             if r["close"] else None,
             "button": None}
        bi = r["button_image"]
        if bi is not None:
            t["button"] = {"id": bi["id"], "file": bi["file"], "box": _rel(bi["box"], pb),
                           "label": _title_style(r["button_text"], font_table) if r["button_text"] else None}
        # content area: union of the content of the class's popups whose title is the theme title
        boxes, src = [], []
        for u in members[c] or [rep]:  # a look-alike class's representative only lends its content box
            plan = _unit_plan(u, manifests[u], pp[u], t, c, roles[u], mp, font_table)
            if u in members[c]:
                plans[u] = plan
            if plan["own_area"] and (plan["title"] is None or plan["title"]["themed"]):
                boxes.append(plan["own_area"])
                src.append(u)
        if boxes:
            x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
            area = [x0, y0, max(b[0] + b[2] for b in boxes) - x0, max(b[1] + b[3] for b in boxes) - y0]
            t["area_from"] = f"union of the content of {', '.join(src)}"
        else:
            top = (t["title"]["box"][1] + t["title"]["box"][3]) if t["title"] else 0.15 * pb[3]
            bottom = t["button"]["box"][1] if t["button"] else 0.9 * pb[3]
            area = [0.08 * pb[2], top + 0.03 * pb[3], 0.84 * pb[2], max(bottom - top - 0.06 * pb[3], 0.2 * pb[3])]
            t["area_from"] = "default insets (no popup of this class has content)"
        t["area"] = [round(v, 2) for v in area]
        theme[c] = t
        for u in members[c]:
            p = plans[u]
            own = p.pop("own_area")
            fits = own is None or all((own[0] >= area[0] - 2, own[1] >= area[1] - 2,
                                       own[0] + own[2] <= area[0] + area[2] + 2, own[1] + own[3] <= area[1] + area[3] + 2))
            p["area"] = t["area"] if fits else own
            p["area_override"] = not fits
            if not fits:
                p["notes"].append(f"content {own} does not fit the {c} content area {t['area']}: own area")
            pbu = pp[u]["panel"]["box"]
            p["origin"] = [round(pbu[0] + pbu[2] / 2 - pb[2] / 2 + p["area"][0], 2),
                           round(pbu[1] + pbu[3] / 2 - pb[3] / 2 + p["area"][1], 2)]
    for u in pops:
        if u not in plans:
            plans[u] = {"class": None, "role": roles[u], "notes": ["no frame image: built as a page draft"]}
            log(f"popups: {u} has no frame image (no image besides a full-stage dim layer)")
    data = {"theme": theme, "units": plans, "guessed_sizes": {u: list(v) for u, v in guessed.items()}}
    (out / PLAN_FILE).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / REPORT_FILE).write_text(report(data), encoding="utf-8")
    log("popups: theme " + "; ".join(f"{c} from {t['rep']}" for c, t in theme.items())
        + f" -> {out / PLAN_FILE}, {out / REPORT_FILE}")
    return data


def _unit_plan(u: str, manifest: dict, p: dict, t: dict, c: str, role: str, mp: dict, font_table: dict) -> dict:
    pb = p["panel"]["box"]
    notes = []
    tw, th = t["frame"]["box"][2:]
    if not _similar(pb[2:], (tw, th), 0.02):
        notes.append(f"own frame {pb[2]:.0f}x{pb[3]:.0f}, shown in the {c} frame {tw:.0f}x{th:.0f}")
    plan = {"class": c, "role": role, "rep": u == t["rep"],
            "panel": {"id": p["panel"]["id"], "file": p["panel"]["file"], "box": pb},
            "dims": [n["id"] for n in p["dims"]],
            "close": {"id": p["close"]["id"], "file": p["close"]["file"]} if p["close"] else None,
            "button": None, "title": None, "notes": notes}
    if p["close"] is None and t["close"]:
        notes.append("no close button found: hidden (hideCloseButton / canClose false)")
    if p["button"] is not None:
        bi, bt = p["button_image"], p["button_text"]
        plan["button"] = {"id": p["button"]["id"], "file": bi["file"] if bi else None,
                          "text": bt["content"] if bt else None, "ids": [n["id"] for n, _ in _walk([p["button"]])]}
        if t["button"] is None:
            notes.append("has a button but the theme frame has none")
        elif bool(bt) != bool(t["button"]["label"]):
            notes.append("button label " + ("is HTML text here but baked into the theme button art" if bt
                                            else "is baked into this button art but HTML text in the theme"))
    drop = set()
    if p["title"] is not None:
        ok, why, off = (title_fits(p["title"], pb, t["title"], font_table) if t["title"]
                        else (False, "theme has no title", [0, 0]))
        plan["title"] = {"id": p["title"]["id"], "text": p["title"]["content"], "themed": ok, "why": why}
        if ok:
            drop.add(p["title"]["id"])
            if any(abs(v) >= 2 for v in off):
                notes.append(f"title drawn {off[0]:+.0f},{off[1]:+.0f} px from the theme title")
    content = prune(p["content"], drop)
    plan["exclude"] = sorted({n["id"] for n in [p["panel"], *p["dims"]]}
                             | ({p["close"]["id"]} if p["close"] else set())
                             | (set(plan["button"]["ids"]) if plan["button"] else set()) | drop)
    b = _bounds(D.Draft(manifest, font_table, mp, u), content)
    plan["own_area"] = _rel(b, pb, (tw, th)) if b else None
    plan["count"] = len(content)
    return plan


def report(data: dict) -> str:
    lines = ["# Popup frames (psd2ui popups: frame)", "",
             "The project's popup styles are themed from these frames (`// psd2ui:modal-theme` in "
             "src/styles/base/_modal.scss); each popup only builds its content inside the content area.", ""]
    names = {"large": "`.ReactModal__Content.modal-large`", "normal": "`.ReactModal__Content`",
             "alert": "`.swal2-popup` (alerts)"}
    for c, t in data["theme"].items():
        f = t["frame"]
        lines += [f"## {c} — {names[c]}", "", f"- representative: `{t['rep']}` ({t['why']})",
                  f"- frame: `{f['file']}` {f['box'][2]:.0f}x{f['box'][3]:.0f}, centre offset {f['offset']} from "
                  "the stage centre"]
        if t["title"]:
            lines.append(f"- title: {t['title']['text']!r} band {t['title']['box']} "
                         f"({t['title']['css'].get('font-size')} {t['title']['css'].get('color')})")
        else:
            lines.append("- title: none")
        lines.append(f"- close: `{t['close']['file']}` {t['close']['box']}" if t["close"] else "- close: none found "
                     "(split the close layer as popup_close)")
        lines.append(f"- button: `{t['button']['file']}` {t['button']['box']}"
                     + (" (label is HTML text)" if t["button"]["label"] else " (label baked into the art)")
                     if t["button"] else "- button: none found (split the button layer as popup_button)")
        lines += [f"- content area: {t['area']} — {t['area_from']}", ""]
    lines += ["## Popups", "", "| unit | class | title | close | button | content | notes |", "|---|---|---|---|---|---|---|"]
    for u, p in data["units"].items():
        if p.get("class") is None:
            lines.append(f"| {u} | - | - | - | - | - | {'; '.join(p['notes'])} |")
            continue
        ti = p["title"]
        title = "-" if ti is None else (f"{ti['text']!r} (theme)" if ti["themed"] else f"{ti['text']!r} in content: {ti['why']}")
        lines.append(f"| {u} | {p['class']}{' (rep)' if p['rep'] else ''} | {title} | {'yes' if p['close'] else '-'} | "
                     f"{'yes' if p['button'] else '-'} | {p['count']} element(s)"
                     f"{', own area' if p['area_override'] else ''} | {'; '.join(p['notes'])} |")
    if data.get("guessed_sizes"):
        lines += ["", "Sizes guessed (no `size` in mapping.json): "
                  + "; ".join(f"{u}: {s} ({w})" for u, (s, w) in data["guessed_sizes"].items())]
    return "\n".join(lines) + "\n"


def load(out: Path) -> dict | None:
    f = out / PLAN_FILE
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


# ------------------------------------------------------------------------------------------- theme CSS

def _px(v: float) -> str:
    return D._px(v)


def _place(box, extra: dict | None = None) -> dict:
    return {"position": "absolute", "left": _px(box[0]), "top": _px(box[1]), "width": _px(box[2]),
            "height": _px(box[3]), "margin": "0", **(extra or {})}


def _bg(file: str) -> str:
    return f"url('{file}') center / 100% 100% no-repeat"


def _rule(sel: str, decls: dict) -> str:
    return f"{sel} {{ " + " ".join(f"{k}: {v};" for k, v in decls.items()) + " }"


def _text_decls(css: dict) -> dict:
    out = {"padding": "0", "text-align": "center", "text-transform": "none", **css}
    if not any(k.startswith("background") for k in css):
        out["background"] = "none"
    out.setdefault("transform", "none")
    return out


def _button_decls(b: dict, alert: bool) -> dict:
    d = {"display": "block", "width": "100%", "height": "100%", "min-width": "0", "margin": "0", "padding": "0",
         "border": "0", "border-radius": "0", "box-shadow": "none" + (" !important" if alert else ""),
         "background": _bg(b["file"]), "cursor": "pointer"}
    if b["label"]:
        d.update({**b["label"], "line-height": _px(b["box"][3]), "text-align": "center"})
    else:  # the label is part of the art: keep the button text for accessibility only
        d.update({"font-size": "0", "color": "transparent"})
    return d


def _close_decls(c: dict, alert: bool) -> dict:
    return _place(c["box"], {"right": "auto", "bottom": "auto", "padding": "0", "border": "0", "border-radius": "0",
                             "background": _bg(c["file"]), "font-size": "0", "color": "transparent",
                             "text-indent": "-9999px", "overflow": "hidden", "opacity": "1",
                             "box-shadow": "none" + (" !important" if alert else ""), "z-index": "9",
                             "cursor": "pointer"})


def _frame_decls(t: dict, alert: bool) -> dict:
    f = t["frame"]
    imp = " !important" if alert else ""  # sweetalert2: display (inline style), padding and shadow are !important
    return {"position": "relative", "left": _px(f["offset"][0]), "top": _px(f["offset"][1]),
            "width": _px(f["box"][2]), "height": _px(f["box"][3]), "min-height": "0", "max-width": "none",
            "padding": "0" + imp, "border": "0", "border-radius": "0", "box-shadow": "none !important",
            "background": _bg(f["file"]), "overflow": "visible", "display": "block" + imp, "gap": "0"}


def theme_css(theme: dict) -> str:
    """The theme as plain CSS in PSD px (react turns it into the px2res SCSS block). Selectors are as specific as
    the projects' base rules (`.ReactModal__Content .x`, `.swal2-container.swal2-center .swal2-popup .x`) and come
    later, so they win without !important except where the base or sweetalert2 use it."""
    rules: list[str] = []
    for c in ("normal", "large"):
        t = theme.get(c)
        if not t:
            continue
        r = MODAL_ROOT + (".modal-large" if c == "large" else "")
        rules.append(_rule(r, {**_frame_decls(t, False), "margin": "auto"}))
        if t["title"]:
            tb = t["title"]["box"]
            rules.append(_rule(f"{r} .modal-description", _place(tb, {"padding": "0", "background": "none",
                                                                        "transform": "none"})))
            rules.append(_rule(f"{r} .modal-description .modal-title",
                               {"margin": "0", "height": _px(tb[3]), **_text_decls(t["title"]["css"])}))
        rules.append(_rule(f"{r} .modal-content", _place(t["area"], {"padding": "0", "flex": "none",
                                                                     "display": "block", "overflow": "visible",
                                                                     "border": "0"})))
        rules.append(_rule(f"{r} .modal-content .modal-scrollbar", {"width": "100%", "height": "100%"}))
        if t["button"]:
            rules.append(_rule(f"{r} .modal-button", _place(t["button"]["box"], {"padding": "0", "display": "block",
                                                                                 "gap": "0"})))
            rules.append(_rule(f"{r} .modal-button .modal-button-confirm", _button_decls(t["button"], False)))
            rules.append(_rule(f"{r} .modal-button .modal-button-cancel", {"display": "none"}))
        if t["close"]:
            rules.append(_rule(f"{r} .close", _close_decls(t["close"], False)))
    t = theme.get("alert")
    if t:
        a = ALERT_ROOT
        rules.append(_rule(a, {**_frame_decls(t, True), "color": "inherit"}))
        if t["title"]:
            tb = t["title"]["box"]
            rules.append(_rule(f"{a} .swal2-title", _place(tb, {"max-width": "none", "border-radius": "0",
                                                                **_text_decls(t["title"]["css"])})))
        rules.append(_rule(f"{a} .swal2-html-container",
                           {**_place(t["area"]), "height": _px(t["area"][3]) + " !important", "padding": "0",
                            "flex": "none", "overflow": "visible !important", "text-align": "left",
                            "line-height": "normal", "word-break": "normal", "overflow-wrap": "normal"}))
        rules.append(_rule(f"{a} .swal2-html-container .popup-alert__message:empty", {"display": "none"}))
        if t["button"]:
            rules.append(_rule(f"{a} .swal2-actions", _place(t["button"]["box"], {"padding": "0", "gap": "0",
                                                                                  "bottom": "auto",
                                                                                  "justify-content": "center"})))
            rules.append(_rule(f"{a} .swal2-actions .swal2-confirm", _button_decls(t["button"], True)))
        if t["close"]:
            rules.append(_rule(f"{a} .swal2-close", {**_close_decls(t["close"], True), "transform": "none"}))
    return "\n".join(rules)


def preview_css(theme: dict, size) -> str:
    """theme.css of a popup preview: the stage centres the popup like the overlay does in the app."""
    stage = _rule(".stage", {"position": "relative", "width": _px(size[0]), "height": _px(size[1]),
                             "overflow": "hidden", "display": "flex", "align-items": "center",
                             "justify-content": "center"})
    return stage + "\n" + theme_css(theme) + "\n"


# ------------------------------------------------------------------------------------------- per popup draft

def draft(manifest: dict, plan: dict, theme: dict, mp: dict, unit: str, font_table: dict) -> tuple[str, str, list[str]]:
    """Layout round of a popup: the DOM the project's <Modal> / showMessage render (styled by theme.css) with the
    popup's own content in `.popup-body`, laid out by the page draft relative to the content area."""
    role, slug, atype = info(unit, mp)
    d = D.Draft(manifest, font_table, mp, unit)
    d.used |= {c.lower() for c in THEME_CLASSES} | {BODY, AREA}
    nodes = prune(manifest["tree"], set(plan["exclude"]))
    ox, oy = plan["origin"]
    aw, ah = plan["area"][2:]
    body = d.emit(nodes, ox, oy, 4)
    css = [*d.keyframes.values(), _rule(f".{BODY}", {"position": "relative", "width": _px(aw), "height": _px(ah)}),
           *d.css]
    if plan["area_override"]:
        if role == "modal":
            sel = f".ReactModal__Overlay {MODAL_ROOT}.{AREA} .modal-content"
            css.append(_rule(sel, {"left": _px(plan["area"][0]), "top": _px(plan["area"][1]),
                                   "width": _px(aw), "height": _px(ah)}))
        else:
            sel = f".swal2-container .swal2-popup.popup-alert.popup-{slug} .swal2-html-container"
            css.append(_rule(sel, {"left": _px(plan["area"][0]), "top": _px(plan["area"][1]),
                                   "width": _px(aw), "height": _px(ah) + " !important"}))
    t = theme[plan["class"]]
    title = plan["title"]["text"] if plan["title"] and plan["title"]["themed"] else None
    title_html = "<br>".join(D._esc(x) for x in title.split("\n")) if title else None
    inner = [f'      <div class="{BODY}">', *body, "      </div>"]
    if role == "modal":
        cls = " ".join(["ReactModal__Content"] + (["modal-large"] if plan["class"] == "large" else [])
                       + ([AREA] if plan["area_override"] else []))
        html = ['<div class="stage ReactModal__Overlay">', f'  <div class="{cls}">',
                '    <div class="modal-description">'
                + (f'<div class="modal-title">{title_html}</div>' if title else "") + "</div>",
                '    <div class="modal-content">', *[x[2:] for x in inner], "    </div>"]
        if plan["button"] and t["button"]:
            html.append('    <div class="modal-button"><button class="modal-button-confirm"></button></div>')
        if plan["close"] and t["close"]:
            html.append('    <a class="close"></a>')
        html += ["  </div>", "</div>"]
    else:
        html = ['<div class="stage swal2-container">',
                f'  <div class="swal2-popup swal2-modal popup-alert popup-{atype} popup-{slug}">']
        if plan["close"] and t["close"]:
            html.append('    <button class="swal2-close"></button>')
        if title:
            html.append(f'    <h2 class="swal2-title"><span>{title_html}</span></h2>')
        html += ['    <div class="swal2-html-container">', *[x[2:] for x in inner], "    </div>"]
        if plan["button"] and t["button"]:
            label = plan["button"]["text"] or "OK"
            html.append(f'    <div class="swal2-actions"><button class="swal2-confirm swal2-styled">'
                        f'{D._esc(label)}</button></div>')
        html += ["  </div>", "</div>"]
    return "\n".join(html), "\n".join(css), d.notes


def alias_targets(targets, plan: dict, theme: dict):
    """Check targets of a popup as the app shows it: its frame / close / button images are the theme's files (at the
    popup's own PSD boxes), the full-stage dim layer is the overlay."""
    if not targets or not plan or plan.get("class") is None:
        return targets
    t = theme[plan["class"]]
    alias = {Path(plan["panel"]["file"]).name: Path(t["frame"]["file"]).name}
    if plan["close"] and t["close"]:
        alias[Path(plan["close"]["file"]).name] = Path(t["close"]["file"]).name
    if plan["button"] and plan["button"]["file"] and t["button"]:
        alias[Path(plan["button"]["file"]).name] = Path(t["button"]["file"]).name
    texts, regions = targets
    dims = set(plan["dims"])
    regions = [{**r, "file": alias.get(r.get("file"), r.get("file"))} if r.get("file") else r
               for r in regions if r["id"] not in dims]
    return texts, regions


def prompt_section(role: str, plan: dict, out: Path) -> str:
    where = ".modal-content" if role == "modal" else ".swal2-html-container"
    return (f"\nPopup (frame mode) — overrides the general rules above where they differ:\n"
            f"- The frame, title, close and action button come from the shared popup theme (`{out / REPORT_FILE}`, "
            f"`theme.css` next to the preview), built from the {plan['class']} frame. Keep the generated skeleton "
            f"(the DOM the project's {'<Modal>' if role == 'modal' else 'showMessage (sweetalert2)'} renders) "
            "unchanged and do not restyle its classes.\n"
            f"- Only the content is yours: everything inside `.{BODY}` (in {where}), styled by rules on `.{BODY}` "
            f"and its own classes. Positions are relative to the content area {plan['area']} (frame px).\n"
            "- A full-screen dim layer is the overlay: do not build it.\n")


# ------------------------------------------------------------------------------------------- install

def install_block(scss: Path, block: str, unit: str) -> str:
    """Insert or replace the managed `// psd2ui:<unit>` block in an SCSS file. Returns 'added' | 'updated'."""
    text = scss.read_text(encoding="utf-8") if scss.exists() else ""
    pat = re.compile(rf"// psd2ui:{re.escape(unit)} begin.*?// psd2ui:{re.escape(unit)} end\n?", re.S)
    if pat.search(text):
        scss.write_text(pat.sub(lambda _m: block, text), encoding="utf-8")
        return "updated"
    scss.write_text(text.rstrip("\n") + "\n\n" + block, encoding="utf-8")
    return "added"


def remove_block(scss: Path, unit: str) -> bool:
    """Drop a managed `// psd2ui:<unit>` block (left by an earlier install). True when one was removed."""
    if not scss.exists():
        return False
    text = scss.read_text(encoding="utf-8")
    pat = re.compile(rf"\n*// psd2ui:{re.escape(unit)} begin.*?// psd2ui:{re.escape(unit)} end\n?", re.S)
    new = pat.sub("\n", text)
    if new == text:
        return False
    scss.write_text(new, encoding="utf-8")
    return True


def modal_dir(project: Path) -> Path:
    """Where the project's <Modal> lives (src/components/Modal/Modal.tsx or src/components/Modal.tsx): generated
    modals go next to it, so `import Modal from './Modal'` works in both layouts."""
    comp = project / "src" / "components"
    return comp if (comp / "Modal.tsx").exists() and not (comp / "Modal" / "Modal.tsx").exists() else comp / "Modal"
