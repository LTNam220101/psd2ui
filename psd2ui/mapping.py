"""Stage 2b — map: connect REQUIREMENT.md (create-requirement skill) with the cut design.

Produces <out>/mapping.json:
{
  "units":    {"<unit>": {"component": "EventHome", "requirement_screen": "…", "role": "screen|tab|page|modal|alert",
                          "alert_type": "success|error|confirm (alerts)", "route": "/",
                          "trigger": "how the state opens (popups/tabs)"}},
  "elements": {"<unit>": {"<element id>": {"field": "user.turns", "note": "…"}}},
  "lists":    {"<unit>": [{"field": "missions", "elements": ["<id>", …], "note": "repeated item layout"}]},
  "split":    [<psd layer id> | {"id": <psd layer id>, "name": "reward"}, …],
  "animations": {"<unit>": {"<element or group id>": {"preset": "float", "trigger": "idle|enter|hover", "delay": 0.2}}},
  "header":   {"<unit>": "<group or element id of the persistent header in that unit>"},
  "questions": ["design vs requirement conflicts / gaps"]
}
- elements: texts/images whose content comes from data (counters, names, dates, rewards) -> `data-field`
  in the layout and a TODO in React.
- lists: elements that are instances of one repeated item (missions, rewards, ranking rows) -> built as a
  list with identical structure (`data-list`).
- split: PSD layers that the automatic cut merged into a bigger image but must be separate because they are
  dynamic or interactive (reward icons inside an artwork, a button inside a panel). `assets` honours it.
- animations: motion plan (presets from motion.py). Requirement-specified effects first, then the defaults by
  role. Something baked inside a merged image can only move on its own after a split.
- header: the persistent site header per page unit -> one shared Header component (`react`), removed from pages.

Two ways to produce it:
  - agent (Claude Code / Codex / omp): `psd2ui map DIR` writes MAPPING_TASK.md, the agent writes mapping.json
  - API: `psd2ui map DIR --model provider:id`
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from PIL import Image

from . import llm, motion

TASK = """# Map the requirement to the design

You are preparing a Photoshop design for implementation. Connect the requirement document with the cut design
and write the result to `{mapping_path}` (JSON, schema below). Do not invent requirements: if something in the
design is not covered by the requirement (or the other way round), put it in "questions".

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
                         "route": "/path (screens only)", "trigger": "what opens it (popups/tabs), e.g. click 'Thể lệ'"}}}},
  "elements": {{"<unit>": {{"<element id>": {{"field": "camelCase data path, e.g. user.turns", "note": "rule from the requirement"}}}}}},
  "lists":    {{"<unit>": [{{"field": "missions", "elements": ["<element ids that are instances of the repeated item>"],
                          "note": "item structure / sorting / states from the requirement"}}]}},
  "split":    [{{"id": <psd layer id>, "name": "snake_case asset name, e.g. reward"}}, …],
  "animations": {{"<unit>": {{"<element or group id>": {{"preset": "<preset>", "trigger": "idle|enter|hover",
                                                     "delay": 0.0, "note": "why"}}}}}},
  "header":   {{"<unit>": "<id of the group (or image) that is the persistent header in that page unit>"}},
  "questions": ["…"]
}}
```

Rules:
- Popups use the project's building blocks, never a page: role "modal" for content popups (rules, history,
  missions, reward lists… -> the project's <Modal> component, component name `Modal<Name>`), role "alert" for
  notifications (claim success, error, login required, confirm a choice… -> showSuccess / showError /
  showConfirm, set "alert_type"). Both are styled in src/styles/base/_modal.scss.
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
        rows.append(f"{pad}- layer #{c['id']} {c['kind']} \"{c['name'][:50]}\" box=[{c['x']}, {c['y']}, {c['w']}, {c['h']}]")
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
                rows.append(f"{pad}- group `{n.get('id', '')}` \"{n['name']}\" box={n['box']}")
                walk(n["children"], depth + 1)
            elif t == "text":
                rows.append(f"{pad}- text `{n['id']}` \"{n['content'][:80].replace(chr(10), ' / ')}\" box={n['box']}")
            elif t in ("image", "svg", "background"):
                rows.append(f"{pad}- {t} `{n['id']}` layers={n.get('psd')} ({n.get('name', '')[:60]}) box={n.get('box')}")
                if t == "image":
                    budget = [40]
                    for lid in n.get("psd", []):
                        if lid in idx:
                            rows.extend(_inner_layers(idx[lid], 0, pad + "    ", budget))
            elif t == "box":
                rows.append(f"{pad}- box `{n['id']}` box={n['box']}")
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


def task_text(out: Path, req_path: Path, answer_hint: str) -> str:
    units = load_units(out)
    idx = _spec_index(out)
    return TASK.format(mapping_path=out / "mapping.json", req_path=req_path,
                       requirement=req_path.read_text(encoding="utf-8").strip(),
                       units="\n\n".join(_unit_brief(out, u, idx) for u in units), answer_hint=answer_hint,
                       presets=", ".join(f"{k} ({v[0]})" for k, v in motion.PRESETS.items()),
                       defaults=motion.DEFAULTS)


def validate(out: Path, data: dict) -> list[str]:
    """Problems in a mapping (unknown units/element ids). Empty list = ok."""
    units = {u["unit"]: u for u in load_units(out)}
    ids = {}
    for name, u in units.items():
        s = set()

        def walk(nodes, s=s):
            for n in nodes:
                if n.get("id"):
                    s.add(n["id"])
                walk(n.get("children", []))
        walk(u["tree"])
        ids[name] = s
    probs = []
    for sec in ("units", "elements", "lists", "animations", "header"):
        for name in data.get(sec, {}):
            if name not in units:
                probs.append(f"{sec}: unknown unit {name!r}")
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
    return probs


def run(out: Path, req_path: Path, model: str | None, max_tokens: int, log=print) -> dict | None:
    if model is None:
        task = out / "MAPPING_TASK.md"
        task.write_text(task_text(out, req_path, f"\nWhen written, run: `psd2ui map {out} --check`\n"), encoding="utf-8")
        log(f"map: agent task -> {task}  (write {out / 'mapping.json'}, then `psd2ui map {out} --check`)")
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
    return data
