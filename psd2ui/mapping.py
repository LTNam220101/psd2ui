"""Stage 2b — map: connect REQUIREMENT.md (create-requirement skill) with the cut design.

Produces <out>/mapping.json:
{
  "units":    {"<unit>": {"component": "EventHome", "requirement_screen": "…", "role": "screen|tab|page|modal|alert",
                          "alert_type": "success|error|confirm (alerts)", "size": "large|normal (modals)", "route": "/",
                          "trigger": "how the state opens (popups/tabs)",
                          "open": {"route": "/", "steps": ["<selector>", {"click": "<sel>", "times": 3},
                                                           {"js": "<code>"}, {"wait": 500}]}}},
  "elements": {"<unit>": {"<element id>": {"field": "user.turns", "note": "…"}}},
  "lists":    {"<unit>": [{"field": "missions", "elements": ["<id>", …], "note": "repeated item layout"}]},
  "split":    [<psd layer id> | {"id": <psd layer id>, "name": "reward"}, …],
  "animations": {"<unit>": {"<element or group id>": {"preset": "float", "trigger": "idle|enter|hover", "delay": 0.2}}},
  "header":   {"<unit>": "<group or element id of the persistent header in that unit>"},
  "scroll":   {"<unit>": [{"id": "<group or element id>", "axis": "y|x", "note": "why"}]},
  "images":   {"<unit>": {"<image id>": "content|decor"}},
  "background": "cover|fit",
  "popups": "frame|manual",
  "questions": ["design vs requirement conflicts / gaps"]
}
- units.<u>.open: exact steps that open a unit in the app, for `verify --unit` when its trigger cannot be resolved
  (story slides = N clicks on next, date-gated popups = a debug hook via js). Written by whoever builds the feature.
  `js` steps must be idempotent ("go to state X"): verify re-runs them after resizing to each viewport.
- elements: texts/images whose content comes from data (counters, names, dates, rewards) -> `data-field`
  in the layout and a TODO in React.
- lists: elements that are instances of one repeated item (missions, rewards, ranking rows) -> built as a
  list with identical structure (`data-list`).
- split: PSD layers that the automatic cut merged into a bigger image but must be separate because they are
  dynamic or interactive (reward icons inside an artwork, a button inside a panel). `assets` honours it.
- animations: motion plan (presets from motion.py). Requirement-specified effects first, then the defaults by
  role. Something baked inside a merged image can only move on its own after a split.
- header: the persistent site header per page unit -> one shared Header component (`react`), removed from pages.
- scroll: containers that scroll (history tables, rules text, long lists, ribbons): the draft keeps their visible
  size with overflow auto and their content in flow, and leaves scrollbar art out. A list item id = that list scrolls;
  the unit name (popups only) = the popup content scrolls. Prefilled from masks, scrollbars, lists and long texts.
- images: overrides of the content (`<img>`) / decor (CSS background) default of the draft.
- background: "cover" (default) = the event background also fills the viewport bands outside the 16:9 stage;
  "fit" = it stays inside the 1920x1080 stage (only when the design/requirement says so).
- popups: "frame" (default) = the project's popup styles are themed from the design's frames (normal / large modal,
  alert; units.<u>.size picks the modal frame) and each popup gets only its content (popup.py); "manual" = the team
  builds popups by hand.

Two ways to produce it:
  - agent (Claude Code / Codex / omp): `psd2ui map DIR` writes MAPPING_TASK.md and, when DIR has no mapping.json
    yet, a prefilled one (`prefill`: deterministic guesses from the layer trees, marked by a `_prefilled` key) that
    the agent corrects and completes instead of writing ids from scratch
  - API: `psd2ui map DIR --model provider:id`
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from PIL import Image, ImageStat

from . import llm, motion, plan, popup
from . import psd as P

TASK = """# Map the requirement to the design

You are preparing a Photoshop design for implementation. Connect the requirement document with the cut design
and write the result to `{mapping_path}` (JSON, schema below). Do not invent requirements: if something in the
design is not covered by the requirement (or the other way round), put it in "questions".
{prefilled}
## Requirement ({req_path})

{requirement}

## Design units

Each unit becomes one React component. Look at each reference image before deciding.
{units}

## Output schema (`{mapping_path}`)

```json
{{
  "units":    {{"<unit>": {{"component": "PascalCaseName", "requirement_screen": "screen/flow name from the requirement",
                         "role": "screen|tab|page|modal|alert", "alert_type": "success|error|confirm (alert only)",
                         "size": "large|normal (modal only)",
                         "route": "/path (screens only)", "trigger": "what opens it (popups/tabs), e.g. click 'Thể lệ'"}}}},
  "elements": {{"<unit>": {{"<element id>": {{"field": "camelCase data path, e.g. user.turns", "note": "rule from the requirement"}}}}}},
  "lists":    {{"<unit>": [{{"field": "missions", "elements": ["<element ids that are instances of the repeated item>"],
                          "note": "item structure / sorting / states from the requirement"}}]}},
  "split":    [{{"id": <psd layer id>, "name": "snake_case asset name, e.g. reward"}}, …],
  "animations": {{"<unit>": {{"<element or group id>": {{"preset": "<preset>", "trigger": "idle|enter|hover",
                                                     "delay": 0.0, "note": "why"}}}}}},
  "header":   {{"<unit>": "<id of the group (or image) that is the persistent header in that page unit>"}},
  "scroll":   {{"<unit>": [{{"id": "<group or element id that scrolls>", "axis": "y|x", "note": "why"}}]}},
  "images":   {{"<unit>": {{"<image id>": "content|decor"}}}},
  "background": "cover",
  "popups": "frame",
  "questions": ["…"]
}}
```

Rules:
- Popups are never pages: role "modal" for content popups (rules, history, missions, reward lists…, component name
  `Modal<Name>`), role "alert" for notifications (claim success, error, login required, confirm a choice…, set
  "alert_type"). Still give each its "trigger": the page element that opens it.
- "popups": "frame" (default): psd2ui restyles the project's popups from the design — two modal frames (modal "size":
  "large" = the big frame, usually rules/history; "normal" = the other) and one alert frame drawn like the normal
  modal — and builds only each popup's content. Split the close button (name `popup_close`) and the action button
  (name `popup_button`) out of a popup's frame image so the frame panel is cut alone (the prefill proposes them).
  "manual": the team builds popups by hand, so layout/react/verify --unit all skip popup units.
- "elements": only content that comes from data or changes at runtime (counters, user name, dates, rewards,
  progress, statuses). Static labels stay out.
- "split": psd layer ids (the `#id` of the `layer` lines under an image, or from spec.md). Split when a
  dynamic/interactive thing (reward icon, item, button, avatar) was merged into a larger image; pick the layer
  (or group) that is exactly one such item, one id per item. Leave static artwork merged.
- Use the element ids exactly as listed (e.g. t114, choi, b125, g126). After a split, `psd2ui assets` re-cuts and
  the new images get their own ids; run `psd2ui map --check` again and add them to "elements"/"lists"/"animations".
- "header": the persistent site header shown on every page (logo, nav tabs, user info, rules/history buttons), one id
  per page unit (screen/tab/page). It becomes one shared Header component and is removed from the pages. Omit it when
  the design has no persistent header.
- "background": "cover" (default: the event background also fills the viewport outside the 16:9 stage); "fit" only
  when the design/requirement says the background must stay inside the 1920x1080 stage.
- "scroll": containers whose content scrolls (history tables, rules text, long lists, a horizontal ribbon in a fixed
  window): the group (or element: a long text) that scrolls, "y" or "x". The id of a list item = that list's items
  scroll in their own box (the header row above stays); in a popup, the unit name itself = the popup content scrolls.
  The layout keeps the design's visible size, sets overflow auto and leaves the drawn scrollbar out. In a "large"
  modal (frame mode) the content area scrolls already (haveScroll): no inner scroll box is added. The prefill lists
  confident candidates and asks about the doubtful ones in "questions".
- "images": only to correct the content/decor default. Content (meaningful pictures: items, icons, avatars, rewards,
  data images) becomes `<img>`; decor (backgrounds, frames, panels, ornaments, large artwork, button art under a
  label) a CSS background. Default: mapped in elements/lists, a repeated-list item, a split cut or a small item-like
  name = content; everything else decor.
- "animations": the motion plan. Effects named in the requirement come first; otherwise follow the defaults below.
  One entry per id; for a second preset (e.g. hover on a pulsing button) use the id of its group.
  To animate something that is baked into a merged image (a star inside an artwork), split it first.
  Presets: {presets}
{defaults}
{answer_hint}"""


def _spec_index(out: Path) -> dict[int, dict]:
    spec = json.loads((out / "spec.json").read_text(encoding="utf-8"))
    idx: dict[int, dict] = {}

    def walk(nodes):
        for n in nodes:
            idx[n["id"]] = n
            walk(n.get("children", []))
    for s in spec["screens"]:
        walk(s["layers"])
    return idx


def _inner_layers(node: dict, depth: int, pad: str, budget: list[int]) -> list[str]:
    """Visible descendants of a merged image's layer, so split candidates are visible to the mapper."""
    rows = []
    for c in node.get("children", []):
        if not c["visible"] or c.get("adjustment") or "x" not in c or budget[0] <= 0:
            continue
        budget[0] -= 1
        rows.append(f"{pad}- layer #{c['id']} {c['kind']} \"{c['name'][:40]}\" [{c['x']}, {c['y']}, {c['w']}, {c['h']}]")
        if depth < 2:
            rows += _inner_layers(c, depth + 1, pad + "  ", budget)
    return rows


def _unit_brief(out: Path, unit: dict, idx: dict[int, dict]) -> str:
    lines = [f"### `{unit['unit']}` ({unit['kind']}, {unit['size'][0]}x{unit['size'][1]})",
             f"Reference image: `{unit['reference']}`"]
    sec = out / unit["screen"] / "sections"
    if unit["kind"] == "screen" and sec.is_dir():
        lines.append(f"Zoom crops: `{sec}`. Full layer tree with ids: `{out / unit['screen'] / 'spec.md'}`")
    rows = []

    def walk(nodes, depth):
        for n in nodes:
            pad = "  " * depth
            t = n["type"]
            if t == "group":
                rows.append(f"{pad}- group {n.get('id', '')} \"{n['name'][:40]}\" {n['box']}")
                walk(n["children"], depth + 1)
            elif t == "text":
                rows.append(f"{pad}- text {n['id']} \"{n['content'][:60].replace(chr(10), ' / ')}\" {n['box']}")
            elif t in ("image", "svg", "background"):
                rows.append(f"{pad}- {t} {n['id']} ({n.get('name', '')[:40]}) {n.get('box')}")
                if t == "image" and (len(n.get("psd", [])) > 1 or any(idx.get(lid, {}).get("children")
                                                                       for lid in n.get("psd", []))):
                    # merged layers / a group cut as one image: its inner layers are the split candidates
                    budget = [20]
                    for lid in n.get("psd", []):
                        if lid in idx:
                            rows.extend(_inner_layers(idx[lid], 0, pad + "    ", budget))
            elif t == "box":
                rows.append(f"{pad}- box {n['id']} ({n.get('name', '')[:40]}) {n['box']} (CSS)")
    walk(unit["tree"], 0)
    lines += rows
    return "\n".join(lines)


def load_units(out: Path) -> list[dict]:
    units = []
    for d in sorted(out.iterdir()):
        m = d / "manifest.json"
        if m.exists():
            units.append(json.loads(m.read_text(encoding="utf-8")))
    return units


def load(out: Path) -> dict:
    p = out / "mapping.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


# ------------------------------------------------------------------ prefill: deterministic first guess (agent mode)

PREFILLED = ("Guesses from the layer trees by `psd2ui map` (component names, roles, header, lists, dynamic-looking "
             "texts, list animations): review every entry against the requirement and the reference images, correct "
             "and complete it, then delete this key.")
PREFILLED_TASK = """
`{mapping_path}` already exists, prefilled with deterministic guesses from the layer trees (key `_prefilled`; every
guess has a "note" saying why). Edit it in place instead of writing from scratch: open the reference images, correct
and complete every entry with the requirement (requirement_screen, triggers, data fields, split, questions; remove
wrong lists/elements, add the missing ones). "split" already lists candidates (item icons, badges, data texts baked
into bigger images): keep the dynamic/interactive ones, remove decoration, add what is missing — every split is
decided now so `assets` re-cuts once. Then delete the `_prefilled` key.
"""
_GENERIC = re.compile(r"text|txt|content|state|items?|g\d+|[a-z]")
_HEADER = re.compile(r"\b(menu|header|nav|navbar|navigation|topbar)\b")
_NAV = re.compile(r"\b(menu|nav|navbar|tabs?)\b")
_BUTTON = re.compile(r"\b(btn|button|nut)\b")
_CLOSE = re.compile(r"\b(remove|close|x)\b")
ALERT_WORDS = (("success", ("thanh cong", "success", "chuc mung", "nhan duoc", "hoan thanh")),
               ("error", ("loi", "error", "that bai", "fail", "khong du", "khong the", "het luot")),
               ("confirm", ("xac nhan", "confirm", "ban co chac", "dong y")))


def _words(s: str) -> str:
    """'Thể lệ' -> 'the le'; '' for names without latin letters or digits (CJK), so they never match each other."""
    slug = P.slugify(s)
    return "" if slug == "layer" and "layer" not in s.lower() else slug.replace("_", " ")


def _name(s: str) -> str | None:
    """Meaningful slug of a layer/unit name ('4 match' -> 'match'); None for Photoshop defaults ('Group 9', '1',
    'copy 2', 'text')."""
    s = plan.clean_name(re.sub(r"^[\d\s._-]+", "", s))
    return None if s is None or _GENERIC.fullmatch(s) else s


def _pascal(slug: str) -> str:
    return "".join(p[:1].upper() + p[1:] for p in slug.split("_") if p)


def _camel(slug: str) -> str:
    p = _pascal(re.sub(r"^[\d_]+", "", slug))
    return p[:1].lower() + p[1:]


def _walk(nodes: list[dict], anc: tuple = ()):
    for n in nodes:
        yield n, anc
        if n["type"] == "group":
            yield from _walk(n["children"], anc + (n,))


def _close(a: float, b: float, tol: float = 0.15) -> bool:
    return abs(a - b) <= tol * max(abs(a), abs(b), 1)


def _same(a: dict, b: dict) -> bool:
    return a["name"] == b["name"] and all(abs(p - q) <= 8 for p, q in zip(a["box"], b["box"]))


def _header_groups(tree: list[dict], w: int, h: int) -> list[dict]:
    """Outermost groups along the top edge spanning most of the width: where a persistent site header lives."""
    found = []
    for n, anc in _walk(tree):
        b = n.get("box")
        if (n["type"] == "group" and n.get("id") and not any(a in found for a in anc)
                and b[1] < 0.1 * h and b[3] <= 0.2 * h and b[2] >= 0.6 * w):
            found.append(n)
    return found


def _regular(items: list[dict]) -> list[dict] | None:
    """Items on an evenly spaced row, column or full grid, sized alike along the stacking axis (groups: rows whose
    progress bars differ in width still match) or in both dimensions (images). A copy of another size (the
    highlighted variant) is left out. Returns them in reading order."""
    ax = max((0, 1), key=lambda a: max(k["box"][a] for k in items) - min(k["box"][a] for k in items))
    dims = (ax,) if items[0]["type"] == "group" else (0, 1)
    med = {a: sorted(k["box"][2 + a] for k in items)[len(items) // 2] for a in dims}
    keep = [k for k in items if all(_close(k["box"][2 + a], med[a]) for a in dims)]
    if len(keep) < 3:
        return None
    lines = []
    for a in (0, 1):
        size = sorted(k["box"][2 + a] for k in keep)[len(keep) // 2]
        tol = max(8, 0.1 * size)
        pos = []
        for s in sorted(k["box"][a] for k in keep):
            if not pos or s - pos[-1] > tol:
                pos.append(s)
        steps = [q - p for p, q in zip(pos, pos[1:])]
        if steps and (max(steps) - min(steps) > 0.15 * max(steps) or min(steps) < 0.3 * size):
            return None
        lines.append((pos, tol))
    if len(lines[0][0]) * len(lines[1][0]) != len(keep):
        return None
    (_, _), (ys, ytol) = lines
    return sorted(keep, key=lambda k: (sum(p <= k["box"][1] + ytol for p in ys), k["box"][0]))


def _shape(n: dict) -> tuple:
    """Type + sorted child types: copies of one item match even when one copy differs deeper (a 'VS' instead of
    a score) or its layers were reordered."""
    return n["type"], tuple(sorted(c["type"] for c in n.get("children", [])))


def _lists(tree: list[dict], skip: list[dict]) -> list[tuple[dict | None, list[dict]]]:
    """(container, items) for every set of >= 3 structurally identical, evenly spaced siblings. Header and
    menu/tab groups are skipped (navigation, not data); items are not searched again (their copies would repeat)."""
    found = []

    def scan(container, kids):
        by: dict[tuple, list[dict]] = {}
        for k in kids:
            if k["type"] in ("group", "image") and k.get("id") and k.get("box"):
                by.setdefault(_shape(k), []).append(k)
        inside = []
        for items in by.values():
            reg = _regular(items) if len(items) >= 3 else None
            if reg:
                found.append((container, reg))
                inside += reg
        for k in kids:
            if k["type"] == "group" and k not in inside and k not in skip and not _NAV.search(_words(k["name"])):
                scan(k, k["children"])
    scan(None, tree)
    return found


def _dynamic(content: str) -> tuple[str, str | None] | None:
    """(kind, label) when a text looks like data: counters, amounts, dates, times, percentages, fractions,
    'Label: value', lorem-ipsum placeholders. Body copy (long texts) and columns of row numbers never count."""
    c = content.strip()
    if c.count("\n") >= 2:
        return None
    m = re.fullmatch(r"([^:\n\d]{2,30}):\s*(.*\d.*)", c)
    if m and len(c) <= 40:
        return "value", m.group(1)
    for kind, rx, limit in (("percent", r"\d\s*%", 40), ("time", r"\b\d{1,2}:\d{2}\b", 40),
                            ("date", r"\b\d{2}/\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b", 40),
                            ("progress", r"\b\d+\s*/\s*\d+\b", 40), ("count", r"^[xX×]\s?\d+$", 20),
                            ("placeholder", r"(?i)^lorem ipsum", 40), ("value", r"\d", 20)):
        if len(c) <= limit and re.search(rx, c):
            return kind, None
    return None


def _elements(u: dict, header: dict | None, ctx: str) -> dict:
    els = {}
    for n, anc in _walk(u["tree"]):
        if n["type"] != "text" or not n.get("id"):
            continue
        c = n.get("content", "")
        if header is not None and (n is header or header in anc):
            if re.search(r"[A-Za-z]\d|\d[A-Za-z]", c):  # 'FC FCMVN1' next to the user icon
                els[n["id"]] = {"field": "user.name", "note": f"guess: user name in the header ({c!r})"}
            continue
        d = _dynamic(c)
        if d is None:
            continue
        kind, label = d
        if label is not None:
            field = _camel(P.slugify(label))
        else:
            near = next((s for s in (_name(a["name"]) for a in reversed(anc)) if s), None)
            field = f"{_camel(near or ctx)}.{kind}"
        els[n["id"]] = {"field": field, "note": f"guess: {kind} in {c[:40]!r}"}
    return els


def _dim(out: Path, n: dict) -> bool:
    """A flat-colour full-stage layer (any opacity): a popup's dim overlay, not a page backdrop. Sparse art on
    transparency is not flat (its transparent pixels differ from the art). A CSS box / background: one flat colour."""
    if n.get("css") is not None:
        return "gradient" not in n["css"].get("background", "gradient") and set(n["css"]) <= {"background", "opacity"}
    f = out / n["file"] if n.get("file") else None
    if f is None or not f.is_file():
        return False
    return max(ImageStat.Stat(Image.open(f).convert("RGBA").resize((64, 36))).stddev) < 8


def _state_role(out: Path, u: dict, has_menu: bool, has_list: bool) -> tuple[str, str | None, str]:
    """(role, alert_type, why) of a hidden-group unit. A centred panel smaller than the stage holding everything else
    (over nothing or a dim layer) is a popup: an alert when it holds a few elements, few short texts and <= 2
    buttons, else a modal. A unit with its own site menu or a picture backdrop, or whose content is not one centred
    panel, is a tab (a state of the page)."""
    w, h = u["size"]
    top = [n for n in u["tree"] if n.get("box")]
    full = [n for n in top if n["box"][2] >= 0.9 * w and n["box"][3] >= 0.9 * h]
    rest = [n for n in top if n not in full]
    if has_menu:
        return "tab", None, "has a site menu like the screen's"
    if not rest:
        return "tab", None, ("full-stage art only: a backdrop variant" if all(n["type"] != "group" for n in full)
                             else "content spans the whole stage: an in-page state")
    if any(n["type"] in ("image", "background", "box") and not _dim(out, n) for n in full):
        return "tab", None, "own full-stage backdrop"
    bx, by, bw, bh = max(rest, key=lambda n: n["box"][2] * n["box"][3])["box"]
    mx, my = 0.05 * w, 0.05 * h  # a close button may stick out of the panel's corner
    if not (bw <= 0.9 * w and bh <= 0.9 * h and abs(bx + bw / 2 - w / 2) <= 0.05 * w and all(
            n["box"][0] >= bx - mx and n["box"][1] >= by - my and n["box"][0] + n["box"][2] <= bx + bw + mx
            and n["box"][1] + n["box"][3] <= by + bh + my for n in rest)):
        return "tab", None, "content is not one centred panel: an in-page state"
    nodes = [n for n, _ in _walk(u["tree"])]
    texts = [n for n in nodes if n["type"] == "text"]
    leaves = sum(n["type"] != "group" for n in nodes) - len(full)
    names = [p for n in nodes for p in n.get("name", "").split(",")]
    buttons = sum(1 for p in names if _BUTTON.search(_words(p)) and not _CLOSE.search(_words(p)))
    what = (f"centred panel{' over a dim layer' if full else ''}, {leaves} element(s), {len(texts)} text(s), "
            f"{buttons} button(s)")
    if (leaves <= 6 and len(texts) <= 3 and sum(len(t.get("content", "")) for t in texts) <= 150 and buttons <= 2
            and not has_list):
        words = f" {' '.join(_words(s) for s in [u['unit'], *names, *(t.get('content', '') for t in texts)])} "
        kind = next((k for k, kws in ALERT_WORDS if any(f" {kw} " in words for kw in kws)), None)
        return "alert", kind or "success", f"small {what}" + ("" if kind else "; no alert keyword: success by default")
    return "modal", None, what


def _font(n: dict) -> float:
    m = re.match(r"[\d.]+", n.get("css", {}).get("font-size", ""))
    return float(m.group()) if m else n["box"][3]


def _trigger(u: dict, chain: list[dict], cands: dict[str, list[dict]]) -> str | None:
    """The element of an ancestor unit that opens this one: anything labelled like the unit's name, else a baked
    button image or a header/menu text labelled like its title (biggest short text outside its own header), e.g.
    popup 'Thể lệ' <- image 'THỂ LỆ' of the screen. Plain texts are not matched by title (shared labels like
    'Nhận quà' appear on both sides)."""
    titles = [n for n, anc in _walk(u["tree"]) if n["type"] == "text" and not any(a in cands[u["unit"]] for a in anc)
              and len(n.get("content", "")) <= 30 and not re.search(r"\d", n["content"])]
    title = _words(max(titles, key=_font)["content"]) if titles else ""
    name = _words(u["unit"].split("__")[-1])
    for label, by_name in ((name, True), (title, False)):
        for p in chain if label else ():
            for n, anc in _walk(p["tree"]):
                text = n.get("content") if n["type"] == "text" else n.get("name") if n["type"] == "image" else None
                if (text and n.get("id") and _words(text) == label
                        and (by_name or n["type"] == "image" or any(a in cands[p["unit"]] for a in anc))):
                    return f"click '{text}' (`{n['id']}` in {p['unit']})"
    return None


def prefill(out: Path) -> dict:
    """Deterministic first guess of mapping.json from the units' layer trees: the agent corrects it instead of
    writing it from scratch (fewer tokens, no id typos). Every unit/element/list carries a "note" with the reason."""
    units = load_units(out)
    by = {u["unit"]: u for u in units}
    parent = {c: u["unit"] for u in units for c in u.get("state_units", [])}
    cands = {u["unit"]: _header_groups(u["tree"], *u["size"]) for u in units}
    screens = [u["unit"] for u in units if u["kind"] == "screen"]

    def menu(name: str, among: list[str]) -> dict | None:
        """Header group: named menu/header/nav, or the same name+box as a top group of another unit in `among`."""
        return next((g for g in cands[name] if _HEADER.search(_words(g["name"]))
                     or any(_same(g, o) for other in among if other != name for o in cands[other])), None)

    data: dict = {"_prefilled": PREFILLED, "units": {}, "elements": {}, "lists": {}, "split": [], "animations": {},
                  "header": {}, "background": "cover", "popups": "frame", "questions": []}
    used: set[str] = set()
    found_by: dict[str, list] = {}
    for u in units:
        name = u["unit"]
        found = _lists(u["tree"], cands[name])
        found_by[name] = found
        chain, p = [], parent.get(name)
        while p in by and by[p] not in chain:
            chain.append(by[p])
            p = parent.get(p)
        head = menu(name, screens)
        if u["kind"] == "screen":
            first = name == screens[0]
            role, atype, why = ("screen", None, "the main screen") if first else ("page", None, "another artboard")
        else:
            role, atype, why = _state_role(out, u, head is not None, bool(found))
        suffix = name.split("__")[-1] if "__" in name else re.sub(r"_?\d+x\d+", "", name)
        comp = _pascal(P.slugify(suffix)) or "Screen"
        comp = f"Screen{comp}" if comp[0].isdigit() else comp
        comp = f"Modal{comp}" if role == "modal" and not comp.startswith("Modal") else comp
        comp = next(c for c in (comp if i == 1 else f"{comp}{i}" for i in range(1, 99)) if c not in used)
        used.add(comp)
        entry = {"component": comp, "role": role}
        if atype:
            entry["alert_type"] = atype
        if role in ("screen", "page"):
            entry["route"] = "/" if role == "screen" else "/" + P.slugify(suffix).replace("_", "-")
        trig = _trigger(u, chain, cands) if chain else None
        if trig:
            entry["trigger"] = trig
        entry["note"] = f"guess: {why}"
        data["units"][name] = entry
        page = role in ("screen", "page", "tab")
        if page and head is None:
            head = menu(name, [n for n in by if n != name])
        if page and head is not None:
            data["header"][name] = head["id"]
        els = _elements(u, head if page else None, P.slugify(suffix) if "__" in name else "event")
        if els:
            data["elements"][name] = els
        if found:
            lists, anims = [], {}
            for container, items in found:
                field = (_name(container["name"]) if container else None) or _name(items[0].get("name", "")) or "items"
                lists.append({"field": _camel(field), "elements": [k["id"] for k in items],
                              "note": f"guess: {len(items)} identical, evenly spaced "
                                      f"{items[0]['type']}s in {container['id'] if container else 'the unit root'}"})
                for i, k in enumerate(items):
                    anims[k["id"]] = {"preset": "fade-up", "trigger": "enter", "delay": round(0.06 * i, 2),
                                      "note": "default: repeated list items enter with a 0.06 s stagger"}
            data["lists"][name] = lists
            data["animations"][name] = anims
    roles = {n: e["role"] for n, e in data["units"].items() if e["role"] in ("modal", "alert")}
    panels, hints = {}, {}
    for u in units:
        if u["unit"] in roles:
            pr = popup.parts(u, {})
            if pr["panel"]:
                panels[u["unit"]] = tuple(pr["panel"]["box"][2:])
                hints[u["unit"]] = f"{_words(u['unit'].split('__')[-1])} {_words(pr['title']['content']) if pr['title'] else ''}"
    for name, (size, why) in popup.classify(panels, roles, hints).items():
        e = data["units"][name]
        e["size"] = size
        e["note"] += f"; size {size}: {why}"
    idx = _spec_index(out)
    frames = popup.frame_splits(units, roles, idx)
    taken = {s["id"] for s in frames}
    data["split"] = frames + [s for s in _split_guesses(units, idx) if s["id"] not in taken]
    data["scroll"], questions, bars = _scroll_guesses(units, idx, data["units"], found_by)
    data["questions"] += questions
    taken = {s["id"] for s in data["split"]}
    data["split"] += [b for b in bars if b["id"] not in taken]
    return data


_LIST_SCROLL = re.compile(r"\b(lich su|history|log|nhat ky|bxh|xep hang|ranking|rank|leaderboard|danh sach|list)\b")


def _spec_box(layer: dict) -> list[float] | None:
    """Bounds of a spec layer; groups (no own bounds in spec.json) = union of their visible children."""
    if layer.get("kind") != "group" and "x" in layer and layer.get("w"):
        return [layer["x"], layer["y"], layer["w"], layer["h"]]
    bs = [b for b in (_spec_box(c) for c in layer.get("children", [])
                      if c.get("visible", True) and not c.get("adjustment")) if b]
    if not bs:
        return None
    x0, y0 = min(b[0] for b in bs), min(b[1] for b in bs)
    return [x0, y0, max(b[0] + b[2] for b in bs) - x0, max(b[1] + b[3] for b in bs) - y0]


def _beyond(inner, outer) -> tuple[float, float]:
    """How far `inner` goes past `outer` along x and y (max over both sides, 0 when inside)."""
    return (max(0.0, outer[0] - inner[0], inner[0] + inner[2] - outer[0] - outer[2]),
            max(0.0, outer[1] - inner[1], inner[1] + inner[3] - outer[1] - outer[3]))


def _scroll_guesses(units: list[dict], idx: dict[int, dict], roles: dict, found_by: dict
                    ) -> tuple[dict, list[str], list[dict]]:
    """Scroll containers: ({unit: [{"id", "axis", "note"}]}, questions for the doubtful ones, split proposals for
    scrollbar art baked into a bigger image). Confident: a masked group whose content goes past its mask; content
    beside a scrollbar (thin track + shorter thumb, or a layer named scroll / thanh cuộn); a list that goes past its
    popup's panel or a history / ranking list of >= 4 rows in a popup; a long text (rules) in a popup or panel.
    Doubtful (questions): other long vertical lists in popups, long horizontal ribbons, masked content baked into an
    image, clipped content going past its clip base."""
    from . import draft as D
    guesses: dict[str, list[dict]] = {}
    questions: list[str] = []
    bars: list[dict] = []
    for u in units:
        name = u["unit"]
        role = roles.get(name, {}).get("role")
        popup_unit = role in ("modal", "alert")
        out: list[dict] = []
        nodes = [n for n, _ in _walk(u["tree"])]
        parent = {id(c): n for n in nodes if n["type"] == "group" for c in n["children"]}
        title = " ".join(_words(n.get("content", "")) for n in nodes if n["type"] == "text"
                         and len(n.get("content", "")) <= 40)
        words = f"{_words(name.split('__')[-1])} {title}"

        def add(nid: str, axis: str, note: str) -> None:
            if not any(e["id"] == nid for e in out):
                out.append({"id": nid, "axis": axis, "note": f"guess: {note}"})

        def ask(nid: str, label: str, axis: str, why: str) -> None:
            questions.append(f"Is {nid} ({label}) in {name} scrollable ({axis})? {why}")

        # 1. masked group whose content goes past the mask
        for n in nodes:
            if n["type"] != "group" or not isinstance(n.get("psd"), int) or not idx.get(n["psd"], {}).get("mask"):
                continue
            inner = _spec_box({"kind": "group", "children": idx[n["psd"]].get("children", [])})
            if inner is None:
                continue
            bx, by = _beyond(inner, n["box"])
            if max(bx, by) > 8:
                axis = "y" if by >= bx else "x"
                add(n["id"], axis, f"masked group, its content goes {round(max(bx, by))} px past the mask")
        # 2. scrollbar art: own nodes, or layers baked into a bigger image
        sbars = [(n["box"], n) for n in D.scrollbars(u["tree"])]
        for n in nodes:
            if n["type"] != "image" or not n.get("psd") or not isinstance(n["psd"], list):
                continue
            for lid in n["psd"]:
                for layer, _ in _spec_walk(idx.get(lid)):
                    b = _spec_box(layer)
                    if b and D._thin(b) and D._SCROLLBAR.search(_words(layer["name"])) and layer.get("visible", True):
                        sbars.append((b, None))
                        bars.append({"id": layer["id"], "name": "scrollbar",
                                     "note": f"guess: scrollbar art baked into {n['id']}: cut alone so the draft "
                                             "leaves it out (the project styles the scrollbar)"})
        art = {id(x) for _, own in sbars if own is not None for x in D._walk([own])}
        for sb, own in sbars:
            vertical = sb[3] > sb[2]
            a, c = (0, 1) if vertical else (1, 0)

            def in_span(b, sb=sb, c=c) -> bool:
                return b[c] >= sb[c] - 8 and b[c] + b[2 + c] <= sb[c] + sb[2 + c] + 8
            # leaves along the bar, before it, not the frame it is drawn on, and not part of a group that reaches
            # outside the bar's span (a tab label above the list)
            content = [n for n in nodes if id(n) not in art and n["type"] != "group" and n.get("box")
                       and _beyond(sb, n["box"]) != (0.0, 0.0) and in_span(n["box"])
                       and n["box"][a] + n["box"][2 + a] <= sb[a] + 4
                       and (parent.get(id(n)) is None or in_span(parent[id(n)]["box"]))]
            if not any(sb[a] - (n["box"][a] + n["box"][2 + a]) <= 200 for n in content):
                continue
            axis = "y" if vertical else "x"
            def chain(n):
                out_, p = [], parent.get(id(n))
                while p is not None:
                    out_.append(p)
                    p = parent.get(id(p))
                return out_
            common = [p for p in chain(content[0]) if all(any(p is q for q in chain(n)) for n in content[1:])]
            g = common[0] if common else None  # the deepest group holding all of it
            why = f"content beside the scrollbar at {[round(v) for v in sb]}"
            if g is not None:
                add(g["id"], axis, why)
            elif popup_unit:
                add(name, axis, why + ": the popup content scrolls")
            else:
                ask(content[0].get("id", "?"), "content beside a scrollbar", axis,
                    f"{why}; it is not one PSD group: group it in the PSD or say which group scrolls.")
        # 3. lists: past the popup panel, or a history-like list in a popup
        panel = popup.parts(u, {})["panel"] if popup_unit else None
        for _container, items in found_by.get(name, []):
            iu = D.union([k["box"] for k in items])
            cx = [k["box"][0] + k["box"][2] / 2 for k in items]
            cy = [k["box"][1] + k["box"][3] / 2 for k in items]
            vertical = max(cy) - min(cy) >= max(cx) - min(cx)
            axis = "y" if vertical else "x"
            last = items[-1]["id"]  # the last item: a header row detected as the first item never decides it
            label = f"list of {len(items)} {items[0]['type']}s"
            if panel is not None and max(_beyond(iu, panel["box"])) > 8:
                add(last, axis, f"{label} goes past the popup panel (a list item id: the list scrolls)")
            elif popup_unit and vertical and len(items) >= 4 and _LIST_SCROLL.search(words):
                add(last, "y", f"{label} in a history / ranking popup, more rows come from the API (a list item "
                               "id: the list scrolls)")
            elif popup_unit and vertical and len(items) >= 4 and items[0]["type"] == "group":
                ask(last, label, "y", "a long list of rows in a popup; more rows may come from the API.")
            elif not vertical and len(items) >= 6 and iu[2] >= 0.6 * u["size"][0]:
                ask(last, label, "x", "a long horizontal ribbon; more items may come than fit.")
        # 4. long text (rules) in a popup or on a panel
        for n in nodes:
            if n["type"] != "text" or not n.get("id"):
                continue
            lh = float(re.match(r"[\d.]+", n["css"].get("line-height", "0") or "0").group() or 0) or _font(n)
            lines = max(n["content"].count("\n") + 1, round(n["box"][3] / lh) if lh else 1)
            if lines < 6 or len(n["content"]) < 150:
                continue
            panelled = popup_unit or any(o["type"] in ("image", "box") and o is not n and o.get("box")
                                         and _beyond(n["box"], o["box"]) == (0.0, 0.0) for o in nodes)
            if panelled:
                add(n["id"], "y", f"long text ({lines} lines) in a fixed panel")
        # masked content baked into an image / clipped content past its base: questions only
        for n in nodes:
            if n["type"] != "image" or not isinstance(n.get("psd"), list):
                continue
            for lid in n["psd"]:
                for layer, _ in _spec_walk(idx.get(lid)):
                    if layer.get("kind") == "group" and layer.get("mask") and layer.get("children"):
                        inner = _spec_box({"kind": "group", "children": layer["children"]})
                        own = _spec_box(layer)
                        if inner and own and max(_beyond(inner, own)) > 8:
                            ask(f"#{layer['id']}", f"{layer['name'][:30]!r}, baked into {n['id']}", "y",
                                "its content goes past its mask; split it to build it as a scroll box.")
        if out:
            guesses[name] = out
    return guesses, questions, bars


def _spec_walk(layer: dict | None):
    if layer is None:
        return
    yield layer, None
    for c in layer.get("children", []):
        yield from _spec_walk(c)


_ITEM = re.compile(r"(?i)\b(badge|icon|avatar|reward|item|qua|gift|rank|check|coin|gem|ticket|player|flag)\b|^\d{5,}$")


def _split_guesses(units: list[dict], idx: dict[int, dict], limit: int = 60) -> list[dict]:
    """Layers merged into a bigger image that look dynamic: data-like texts (365, 10.000 trận) and item-like pieces
    (smart objects / pixel layers named like a reward/badge/icon/player or by an item id), at most a quarter of their
    image. Proposed so the one re-cut happens right after mapping; the mapper removes
    the wrong ones."""
    merged = []  # (image node, inner spec layers)
    for u in units:
        for n, _anc in _walk(u["tree"]):
            if n["type"] != "image" or not n.get("psd") or not n.get("box"):
                continue
            inner = []

            def walk(layer, top):
                if not layer.get("visible", True) or layer.get("adjustment"):
                    return
                if not top:
                    inner.append(layer)
                for c in layer.get("children", []):
                    walk(c, False)
            roots = [idx[i] for i in n["psd"] if i in idx]
            for r in roots:
                walk(r, len(roots) == 1)
            merged.append((n, inner))
    out, taken = [], set()
    for n, inner in merged:
        area = n["box"][2] * n["box"][3] or 1
        for l in inner:
            if l["id"] in taken or "w" not in l or l["w"] * l["h"] > 0.25 * area:
                continue
            text = (l.get("text") or {}).get("content", "")
            why = None
            if l.get("kind") == "text" and _dynamic(text):
                why = f"data-like text {text[:20]!r} baked into {n['id']}"
            elif l.get("kind") in ("smartobject", "pixel") and _ITEM.search(re.sub(r"[_\W]+", " ", l["name"]).strip()):
                why = f"item-like piece {l['name'][:30]!r} inside {n['id']}"
            if why:
                taken.add(l["id"])
                base = P.slugify(text if l.get("kind") == "text" else l["name"])
                out.append({"id": l["id"], "name": "item" if base.isdigit() or base == "layer" else base,
                            "note": f"guess: {why}"})
    return out[:limit]


def task_text(out: Path, req_path: Path, answer_hint: str, prefilled: bool = False, embed: bool = True) -> str:
    """embed=False (agent mode): the requirement is referenced by path, not pasted (the agent has read it already
    or reads it once; pasting it doubled MAPPING_TASK.md)."""
    units = load_units(out)
    idx = _spec_index(out)
    req = (req_path.read_text(encoding="utf-8").strip() if embed else
           f"Read `{req_path}` (only the sections you need: screens/flows, functional requirements, business rules).")
    return TASK.format(mapping_path=out / "mapping.json", req_path=req_path, requirement=req,
                       units="\n\n".join(_unit_brief(out, u, idx) for u in units), answer_hint=answer_hint,
                       presets=", ".join(f"{k} ({v[0]})" for k, v in motion.PRESETS.items()),
                       defaults=motion.DEFAULTS,
                       prefilled=PREFILLED_TASK.format(mapping_path=out / "mapping.json") if prefilled else "")


def validate(out: Path, data: dict) -> list[str]:
    """Problems in a mapping (unknown units/element ids). Empty list = ok."""
    units = {u["unit"]: u for u in load_units(out)}
    ids, types = {}, {}
    for name, u in units.items():
        s: set = set()

        def walk(nodes, s=s, name=name):
            for n in nodes:
                if n.get("id"):
                    s.add(n["id"])
                    types[(name, n["id"])] = n["type"]
                walk(n.get("children", []))
        walk(u["tree"])
        ids[name] = s
    probs = []
    for sec in ("units", "elements", "lists", "animations", "header", "scroll", "images"):
        for name in data.get(sec, {}):
            if name not in units:
                probs.append(f"{sec}: unknown unit {name!r}")
    for name, entries in data.get("scroll", {}).items():
        if not isinstance(entries, list):
            probs.append(f"scroll.{name}: expected a list of {{\"id\", \"axis\": \"y\"|\"x\", \"note\"}}")
            continue
        role = data.get("units", {}).get(name, {}).get("role")
        for e in entries:
            if not isinstance(e, dict) or not isinstance(e.get("id"), str):
                probs.append(f"scroll.{name}: entry {e!r} needs an \"id\" (group or element id)")
                continue
            if e["id"] == name and role not in ("modal", "alert"):
                probs.append(f"scroll.{name}: the whole unit scrolls only in a popup (the popup content); name the "
                             "group or element that scrolls")
            elif e["id"] != name and name in ids and e["id"] not in ids[name]:
                probs.append(f"scroll.{name}: unknown element id {e['id']!r}")
            if e.get("axis", "y") not in ("y", "x"):
                probs.append(f"scroll.{name}.{e['id']}: axis {e.get('axis')!r} (y|x)")
    for name, imgs in data.get("images", {}).items():
        if not isinstance(imgs, dict):
            probs.append(f"images.{name}: expected {{\"<image id>\": \"content\"|\"decor\"}}")
            continue
        for iid, kind in imgs.items():
            if name in ids and types.get((name, iid)) not in ("image", "svg"):
                probs.append(f"images.{name}: {iid!r} is not an image of the unit"
                             + (f" (it is a {types[(name, iid)]})" if (name, iid) in types else ""))
            if kind not in ("content", "decor"):
                probs.append(f"images.{name}.{iid}: {kind!r} (content|decor)")
    for name, els in data.get("elements", {}).items():
        for eid in els:
            if name in ids and eid not in ids[name]:
                probs.append(f"elements.{name}: unknown element id {eid!r}")
    for name, lists in data.get("lists", {}).items():
        for lst in lists:
            for eid in lst.get("elements", []):
                if name in ids and eid not in ids[name]:
                    probs.append(f"lists.{name}.{lst.get('field')}: unknown element id {eid!r}")
    for name, anims in data.get("animations", {}).items():
        for eid, a in anims.items():
            if name in ids and eid not in ids[name]:
                probs.append(f"animations.{name}: unknown element id {eid!r}")
            k = motion.kind(a.get("preset", ""))
            if k is None:
                probs.append(f"animations.{name}.{eid}: unknown preset {a.get('preset')!r} ({', '.join(motion.PRESETS)})")
            elif a.get("trigger", k) != k:
                probs.append(f"animations.{name}.{eid}: preset {a['preset']} is a {k} preset, trigger says {a['trigger']}")
    for name, u in data.get("units", {}).items():
        role = u.get("role")
        if role and role not in ("screen", "tab", "page", "modal", "alert"):
            probs.append(f"units.{name}: role {role!r} (screen|tab|page|modal|alert)")
        if role == "alert" and u.get("alert_type", "success") not in ("success", "error", "confirm"):
            probs.append(f"units.{name}: alert_type {u.get('alert_type')!r} (success|error|confirm)")
        if role == "modal" and u.get("component") and not u["component"].startswith("Modal"):
            probs.append(f"units.{name}: modal component names start with Modal (project convention), "
                         f"e.g. Modal{u['component']}")
        if "size" in u:
            if role == "alert":
                probs.append(f"units.{name}: size {u['size']!r} on an alert (alerts have one frame, drawn like the "
                             "normal modal): remove it")
            elif role != "modal":
                probs.append(f"units.{name}: size {u['size']!r} applies to modals only")
            elif u["size"] not in popup.SIZES:
                probs.append(f"units.{name}: size {u['size']!r} (large|normal)")
    for comp in {v.get("component") for v in data.get("units", {}).values()}:
        if comp and not re.fullmatch(r"[A-Z][A-Za-z0-9]*", comp):
            probs.append(f"component name {comp!r} is not PascalCase")
    for name, hid in data.get("header", {}).items():
        if name in ids and hid not in ids[name]:
            probs.append(f"header.{name}: unknown element id {hid!r}")
        elif name in units and data.get("units", {}).get(name, {}).get("role") in ("modal", "alert"):
            probs.append(f"header.{name}: {name} is a popup; the header belongs to page units")
    for x in data.get("split", []):
        if not (isinstance(x, int) or (isinstance(x, dict) and isinstance(x.get("id"), int))):
            probs.append(f"split entry {x!r}: expected a layer id or {{\"id\": <int>, \"name\": \"...\"}}")
    if data.get("popups", "frame") not in popup.MODES:
        probs.append(f"popups {data['popups']!r} (frame|manual" + ("; \"build\" was replaced by \"frame\")"
                                                                   if data["popups"] == "build" else ")"))
    if data.get("background", "cover") not in ("cover", "fit"):
        probs.append(f"background {data['background']!r} (cover|fit)")
    for name, u in data.get("units", {}).items():
        o = u.get("open")
        if o is None:
            continue
        steps = o.get("steps") if isinstance(o, dict) else None
        if not isinstance(steps, list) or ("route" in o and not str(o["route"]).startswith("/")):
            probs.append(f"units.{name}.open: expected {{\"route\": \"/path\" (optional), \"steps\": [...]}}")
            continue
        for st in steps:
            if not (isinstance(st, str) or (isinstance(st, dict) and len({"click", "js", "wait"} & st.keys()) == 1)):
                probs.append(f"units.{name}.open step {st!r}: a selector, {{\"click\": sel, \"times\": n}}, "
                             "{\"js\": code} or {\"wait\": ms}")
    return probs


def run(out: Path, req_path: Path, model: str | None, max_tokens: int, log=print) -> dict | None:
    if model is None:
        mp = out / "mapping.json"
        if not mp.exists():
            data = prefill(out)
            mp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"map: prefilled {mp} with guesses: {len(data['units'])} unit(s), {len(data['header'])} header(s), "
                f"{sum(len(v) for v in data['lists'].values())} list(s), "
                f"{sum(len(v) for v in data['elements'].values())} dynamic text(s)")
        task = out / "MAPPING_TASK.md"
        task.write_text(task_text(out, req_path, f"\nWhen written, run: `psd2ui map {out} --check`\n",
                                  prefilled="_prefilled" in load(out), embed=False), encoding="utf-8")
        log(f"map: agent task -> {task}  (correct/complete {mp}, then `psd2ui map {out} --check`)")
        return None
    units = load_units(out)
    images = [Image.open(u["reference"]) for u in units[:8]]
    text = llm.complete(model, task_text(out, req_path, "\nAnswer with the JSON only, in one ```json block.\n")
                        + "\nThe attached images are the unit reference images, in the order listed.", images,
                        max_tokens=max_tokens)
    m = re.search(r"```json\s*\n(.*?)```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        raise llm.LLMError("mapping answer has no JSON")
    data = json.loads(m.group(1))
    (out / "mapping.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return check(out, log)


def check(out: Path, log=print) -> dict:
    data = load(out)
    if not data:
        raise SystemExit(f"no {out / 'mapping.json'}")
    probs = validate(out, data)
    for p in probs:
        log(f"map: {p}")
    if probs:
        raise SystemExit("mapping.json has problems (see above)")
    n_el = sum(len(v) for v in data.get("elements", {}).values())
    n_ls = sum(len(v) for v in data.get("lists", {}).values())
    n_an = sum(len(v) for v in data.get("animations", {}).values())
    log(f"map: {len(data.get('units', {}))} unit(s), {n_el} dynamic element(s), {n_ls} list(s), "
        f"{n_an} animation(s), {len(data.get('split', []))} split layer(s), "
        f"{len(data.get('questions', []))} question(s)")
    for q in data.get("questions", []):
        log(f"  ? {q}")
    if data.get("split"):
        log("map: split layers set -> re-run `psd2ui assets` so they become separate images")
    if "_prefilled" in data:
        log("map: mapping.json is still the unreviewed prefilled guess: correct it with the requirement, "
            "then delete `_prefilled`")
    return data
