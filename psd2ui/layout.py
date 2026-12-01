"""Stage 3 — layout: element tree + reference image -> HTML + CSS (Flexbox/Grid), rendered in Chrome and
diffed against the PSD; the diff report drives fix rounds.

Who writes the layout:
  - agent mode (default, no API key): Claude Code / Codex / omp running this CLI is the model.
    `psd2ui layout DIR` writes layout/TASK.md; the agent writes layout/llm/round_<n>.md;
    `psd2ui layout DIR --check` verifies it and writes layout/FIX.md for the next round.
  - API mode: `--model provider:id` calls the model and runs the fix rounds automatically.

Per unit writes <out>/<unit>/layout/:
  layout.html, layout.css    current/best answer, asset paths as assets/<file> (input to the react stage)
  index.html, style.css      the same, runnable preview (open in a browser)
  fonts.css                  @font-face for the preview (from --project / --fonts)
  theme.css                  popups (frame mode): the shared popup theme, loaded before style.css
  input.json                 the element list given to the model
  TASK.md / FIX.md           agent mode: what to write next
  llm/round_<n>.md           answers
  verify_r<n>/               compare report per round
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from PIL import Image

from . import compare, fonts, llm, motion, popup
from . import draft as D
from . import mapping as M

PROMPT = """You convert a Photoshop design into a static HTML + CSS layout that is pixel-faithful and structurally clean.

Inputs: {image_ref} is the design rendered by Photoshop ({w}x{h} px). The JSON below lists every element to build.
Coordinates are px on the {w}x{h} stage; box = [x, y, width, height].
- image/svg: `src` is the exported asset; its box is exact (includes shadows and glows). Never scale or crop it.
- text: `text` is the exact content (\\n = line break); `css` is exact from the PSD (font, size, line-height, colour,
  letter-spacing, transform, shadows, stroke). Its box is the INK bounds of the glyphs, which is smaller than the CSS line box.
- box: a panel, bar, button shape, divider or frame drawn with CSS (flat colour / gradient, border, rounded corners,
  shadows), checked against the PSD render: use its css as given (`box-sizing: border-box` at the box size), never
  an image for it. A box that is its group's bottom-most child and covers the group can be the group's own background.
- group: the PSD group that contained these children (a hint for component structure, its box excludes effects).
- z: stacking order, higher paints above lower.
- field (optional): the element shows data from the API; list (optional): the element is one instance of a repeated item.
- motion (optional): the planned animation for this element or group (see Motion rules).
- header (optional): the persistent site header (logo, nav tabs, user info, rules/history buttons).
- image (images/svgs): "content" (a meaningful picture: item, icon, avatar, reward, data) or "decor" (background, frame,
  panel, ornament, large artwork, button art under a text label).
- scroll (optional): "y" / "x": this group/element scrolls (history table, rules text, long list, ribbon). Scrollbar
  art drawn next to it is not in this list: the project styles the scrollbar.

Output exactly two fenced code blocks and nothing else: first ```html, then ```css.

HTML rules:
- One root <div class="stage">. Allowed tags: div, span, p, h1, h2, h3, button, ul, li, img, br, a.
  Allowed attributes: class, src, alt, data-psd, data-field, data-list, data-anim, data-header. No inline styles, scripts or comments.
- Groups that carry `motion` (or that you animate) become one wrapper element around their children.
- Every element of the JSON appears exactly once. Text elements carry data-psd="<psd>" and the exact text (\\n -> <br>).
- Images: "content" images are `<img class="…" src="<src>" alt="<name or field>">` with the box size and
  `object-fit: contain`; "decor" images are an element (or the container they sit under) whose class sets
  `background: url('<src>') no-repeat; background-size: 100% 100%;` at the box size.
- Elements with `field` carry data-field="<field>". Elements of one `list` are built as identical items (same classes,
  same inner structure) inside one container carrying data-list="<list>", laid out with flex/grid and `gap`.
- Interactive things named in the requirement (buttons, tabs, links) are <button> / <a>.
- The element with `header` is one wrapper carrying data-header around all its children: `psd2ui react` moves it
  into the shared Header component (z-index 500), so nothing outside it may depend on it.

CSS rules:
- px units only. No @media, no @font-face (fonts are provided), no external resources.
- Class selectors only (plus :hover/:active/::before/::after on them): no tag, id or universal selectors, which in
  CSS modules leak to the whole app. Reset buttons on their own class (border: 0; padding: 0; background-color: transparent).
- `.stage {{ position: relative; width: {w}px; height: {h}px; overflow: hidden; }}`{bg_rule}
- Layout in flow: siblings stacked or aligned in a row / column / grid go in a flex (or grid) container; gaps are
  `gap` when equal, else margins; offsets inside a container are its `padding` and the children's margins; centred
  things use align-items / align-self. Content inside a panel or button is placed by that container's padding and
  alignment (a label centred on a button image: the button is a flex container with centred items, the image its
  background). Keep every box at its size, so the flow reproduces the design exactly.
- position: absolute only where elements genuinely overlap (a badge over a card, a decoration over content, text
  over its button art when they are not one container), relative to the nearest containing component, not the stage.
- An element with `scroll` is a scroll container: the size it has in the design (the visible part), `overflow-y: auto`
  (y) or `overflow-x: auto` (x), its children in flow inside so the content beyond the box is reachable. In a large
  popup (frame mode) the content area scrolls already: do not add a second scroll container there.
- Match every image box within 1px and every text ink box within 2px. When a draft (round_0.md) exists, keep its
  text positions: they are computed from the font's real metrics, not from the ink box centre.
- A text with `transform` is rotated/skewed in the PSD: lay it out at `unrotated_box` (as if not rotated), then apply
  `transform: <css>` with `transform-origin` at `origin` (stage px, relative to the element's box). Keep the draft's
  values; an animation that uses `transform` goes on a wrapper so it does not replace the rotation.
- Keep stacking: DOM order and z-index must respect z.
- BEM class names in kebab-case from the requirement's vocabulary when available, else the element/group names and
  their role (e.g. menu, menu__tab, menu__tab--active, reward-card__icon).

{motion}{context}
Elements JSON:
{elements}
"""

REFINE = """Your previous HTML/CSS was rendered and compared with the design.
{image_ref} stacks three panels: top = design (Photoshop), middle = your render, bottom = red where pixels differ.

Verification report:
{report}

Fix every listed position, size and style problem while keeping the Flexbox/Grid structure. Keep all elements.
Output the complete corrected ```html and ```css blocks and nothing else.

Previous HTML:
```html
{html}
```

Previous CSS:
```css
{css}
```
"""

BLOCK = re.compile(r"```(html|css)\s*\n(.*?)```", re.S | re.I)


def parse(text: str) -> tuple[str, str]:
    blocks = {k.lower(): v.strip() for k, v in BLOCK.findall(text)}
    if "html" not in blocks or "css" not in blocks:
        raise llm.LLMError("model response lacks ```html and ```css blocks")
    return blocks["html"], blocks["css"]


def llm_elements(nodes: list[dict], font_table: dict, missing: set[str], fields: dict | None = None,
                 lists: dict | None = None, anims: dict | None = None, header: str | None = None, *,
                 kinds: dict | None = None, scroll: dict | None = None, drop: set | None = None) -> list[dict]:
    """Manifest tree -> element list for the model. fields/lists/anims: element id -> data field / list / motion;
    header: id of the persistent header (mapping "header"); kinds: image id -> content | decor; scroll: id -> axis;
    drop: scrollbar art left out."""
    fields, lists, anims = fields or {}, lists or {}, anims or {}
    kinds, scroll, drop = kinds or {}, scroll or {}, drop or set()
    out = []
    for n in nodes:
        t = n["type"]
        e = None
        if n.get("id") in drop:
            continue
        if t == "group":
            kids = llm_elements(n["children"], font_table, missing, fields, lists, anims, header, kinds=kinds,
                                scroll=scroll, drop=drop)
            if kids:
                g = {"group": n["name"], "id": n.get("id"), "box": n["box"], "children": kids}
                if n.get("id") in anims:
                    g["motion"] = anims[n["id"]]
                if header is not None and n.get("id") == header:
                    g["header"] = True
                if n.get("id") in scroll:
                    g["scroll"] = scroll[n["id"]]
                out.append(g)
        elif t in ("image", "svg") and not n.get("error"):
            e = {"id": n["id"], "type": t, "src": n["file"], "box": n["box"], "z": n["z"]}
            if n["id"] in kinds:
                e["image"] = kinds[n["id"]]
        elif t == "box":
            e = {"id": n["id"], "type": "box", "box": n["box"], "css": n["css"], "z": n["z"]}
        elif t == "text":
            face, found = fonts.lookup(font_table, n["font_postscript"])
            if not found:
                missing.add(n["font_postscript"])
            css = dict(n["css"], **{"font-family": f"\"{face['family']}\"", "font-weight": face["weight"]})
            if face["italic"]:
                css["font-style"] = "italic"
            e = {"id": n["id"], "type": "text", "psd": n["psd"], "text": n["content"], "box": n["box"],
                 "css": css, "z": n["z"]}
            if n.get("runs"):
                e["runs"] = n["runs"]
            if n.get("transform"):  # rotated/skewed: lay out the unrotated box, turn it around `origin` (stage px)
                tf = n["transform"]
                e["transform"] = {"css": n["css"].get("transform"), "unrotated_box": tf.get("box"),
                                  "origin": tf.get("origin")}
        if e is not None:
            if e["id"] in fields:
                e["field"] = fields[e["id"]]
            if e["id"] in lists:
                e["list"] = lists[e["id"]]
            if e["id"] in anims:
                e["motion"] = anims[e["id"]]
            if header is not None and e["id"] == header:
                e["header"] = True
            if e["id"] in scroll:
                e["scroll"] = scroll[e["id"]]
            out.append(e)
    return out


def _rel(s: str) -> str:
    """Asset paths of a layout (assets/<file>) as seen from <unit>/layout/ (the preview files)."""
    return re.sub(r"(?<![\w/.])assets/", "../../assets/", s)


def write_preview(ldir: Path, html: str, css: str, bg_color: str) -> Path:
    (ldir / "layout.html").write_text(html + "\n", encoding="utf-8")
    (ldir / "layout.css").write_text(css + "\n", encoding="utf-8")
    (ldir / "style.css").write_text(_rel(css) + "\n", encoding="utf-8")
    # popup units (frame mode): the shared popup theme underneath, as _modal.scss is in the app
    base = '<link rel="stylesheet" href="theme.css">\n' if (ldir / "theme.css").exists() else ""
    doc = ("<!doctype html>\n<html><head><meta charset=\"utf-8\">\n<link rel=\"stylesheet\" href=\"fonts.css\">\n"
           f"<style>html,body{{margin:0;padding:0;background:{bg_color}}}</style>\n" + base +
           "<link rel=\"stylesheet\" href=\"style.css\">\n</head><body>\n" + _rel(html) + "\n</body></html>\n")
    (ldir / "index.html").write_text(doc, encoding="utf-8")
    return ldir / "index.html"


def report_text(rep: dict, planned: int = 0) -> str:
    lines = [f"Overall pixel mismatch: {rep['overall_mismatch_pct']}%"]
    lines += [f"- {n}" for n in rep["notes"]]
    ok_texts = {t["psd"] for t in rep["texts"] if not t["issues"]}
    # a text whose ink box, size, colour and font check out only differs by anti-aliasing: not worth listing
    worst = [r for r in rep["regions"]
             if r["mismatch_pct"] >= 5 and not ("psd" in r and r["psd"] in ok_texts)][:12]
    if worst:
        lines.append("Worst elements (id, box, mismatch):")
        lines += [f"- {r['id']} {r['box']} {r['mismatch_pct']}%" for r in worst]
    bad_i = [r for r in rep.get("images", []) if r["issues"]]
    if bad_i:
        lines.append("Image problems (element id, file, class, PSD box -> page box):")
        lines += [f"- {r['id']} {r['file']} .{r.get('cls', '?')} {r['box']} -> {r.get('page', '-')}: {'; '.join(r['issues'])}"
                  for r in bad_i]
    bad = [t for t in rep["texts"] if t["issues"]]
    if bad:
        lines.append("Text problems (data-psd, text, issues):")
        lines += [f"- {t['psd']} \"{t['text']}\": {'; '.join(t['issues'])}" for t in bad]
    motion_rows = rep.get("motion", [])
    broken = [a for a in motion_rows if a["problems"]]
    if broken:
        lines.append("Motion problems (class, data-anim, issues):")
        lines += [f"- {a['cls']} [{a['anim']}]: {'; '.join(a['problems'])}" for a in broken]
    if planned and len(motion_rows) < planned:
        lines.append(f"Motion: {planned} animations planned in mapping.json, only {len(motion_rows)} elements carry "
                     "data-anim: add the missing ones (see `motion` in the elements JSON).")
    return "\n".join(lines)


def score(rep: dict) -> float:
    return (rep["overall_mismatch_pct"] + 0.5 * sum(1 for t in rep["texts"] if t["issues"])
            + 0.5 * sum(1 for r in rep.get("images", []) if r["issues"])
            + 0.5 * sum(1 for a in rep.get("motion", []) if a["problems"]))


def context_text(unit: str, requirement: str | None, mp: dict) -> str:
    """Requirement + mapping section of the prompt (empty without a requirement)."""
    parts = []
    u = mp.get("units", {}).get(unit)
    if u:
        parts.append("This component: " + json.dumps(u, ensure_ascii=False))
    if requirement:
        parts.append("Requirement document (for naming, semantics and which elements are interactive or dynamic; "
                     "the design decides the visuals):\n\n" + requirement.strip())
    return ("\nContext:\n" + "\n\n".join(parts) + "\n") if parts else ""


def run_unit(out: Path, unit: str, mode: str, font_table: dict, *, model: str | None = None, refine: int = 1,
             max_tokens: int = 16000, requirement: str | None = None, with_motion: bool = True,
             record: bool = False, draft: bool = True, log=print) -> dict | None:
    """mode: "api" (call --model, auto fix rounds) | "agent" (write TASK.md) | "check" (verify latest answer)."""
    udir = out / unit
    manifest = json.loads((udir / "manifest.json").read_text(encoding="utf-8"))
    w, h = manifest["size"]
    ldir = udir / "layout"
    (ldir / "llm").mkdir(parents=True, exist_ok=True)
    mp = M.load(out)
    fields = {k: v.get("field") for k, v in mp.get("elements", {}).get(unit, {}).items()}
    lists = {eid: lst["field"] for lst in mp.get("lists", {}).get(unit, []) for eid in lst.get("elements", [])}
    anims = {eid: {k: v for k, v in a.items() if k != "note"} for eid, a in mp.get("animations", {}).get(unit, {}).items()}
    missing: set[str] = set()
    drop = D.dropped_scrollbars(manifest, mp, unit)
    kinds_of = D.Draft(manifest, font_table, mp, unit)
    kinds = {n["id"]: kinds_of.image_kind(n)[0] for n in _walk(manifest["tree"])
             if n["type"] in ("image", "svg") and n.get("id")}
    scroll = {e["id"]: e.get("axis", "y") for e in mp.get("scroll", {}).get(unit, []) if isinstance(e, dict)}
    elements = llm_elements(manifest["tree"], font_table, missing, fields, lists, anims, mp.get("header", {}).get(unit),
                            kinds=kinds, scroll=scroll, drop=drop)
    bg = next((n for n in manifest["tree"] if n["type"] == "background" and not n.get("error")), None)
    (ldir / "input.json").write_text(json.dumps(elements, ensure_ascii=False, indent=1), encoding="utf-8")
    faces = [fonts.lookup(font_table, n["font_postscript"])[0]
             for n in _walk(manifest["tree"]) if n["type"] == "text"]
    (ldir / "fonts.css").write_text(fonts.font_face_css(faces), encoding="utf-8")
    if missing:
        log(f"[{unit}] fonts not found (guessed family/weight, preview uses fallback fonts): {sorted(missing)}")

    ref = Path(manifest["reference"])
    targets = compare.targets_from_manifest(manifest, font_table)
    if drop:  # scrollbar art is not built: the project styles the scrollbar
        targets = (targets[0], [r for r in targets[1] if r["id"] not in drop])
    if bg and bg.get("css"):
        bg_rule = ("\n- `.stage` also gets `" + "; ".join(f"{k}: {v}" for k, v in D.backdrop_css(bg["css"]).items())
                   + ";` (the background is drawn with CSS)")
    else:
        bg_rule = (f"\n- `.stage` also gets `background: url('{bg['file']}') no-repeat; background-size: 100% 100%;`"
                   if bg else "")
    ctx = context_text(unit, requirement, mp)
    pop = popup.info(unit, mp)
    plans = popup.load(out) if pop else None
    plan = (plans or {}).get("units", {}).get(unit) if pop else None
    if pop and (plan is None or plan.get("class") is None):
        if plan is None:
            log(f"[{unit}] no popup frame plan ({out / popup.PLAN_FILE}): run `psd2ui layout`/`build` on the design "
                "(not --unit alone) first; built as a page draft")
        pop = None
    if pop:
        (ldir / "theme.css").write_text(_rel(popup.preview_css(plans["theme"], (w, h))), encoding="utf-8")
        targets = popup.alias_targets(targets, plan, plans["theme"])
        ctx = popup.prompt_section(pop[0], plan, out) + ctx
    elif (ldir / "theme.css").exists():
        (ldir / "theme.css").unlink()
    fmt = dict(w=w, h=h, bg_rule=bg_rule, context=ctx,
               motion=motion.prompt_section() if with_motion else "No animation: add no animation or transition.\n",
               elements=json.dumps(elements, ensure_ascii=False))
    bg_color = "#000"
    rounds = sorted(ldir.glob("llm/round_*.md"), key=lambda p: int(p.stem.split("_")[1]))
    check_cmd = f"psd2ui layout {out} --check --unit {unit}"

    if mode == "agent":
        sec = out / manifest["screen"] / "sections"
        img = f"the image `{ref}`" + (f" (zoom crops: `{sec}`)" if manifest["kind"] == "screen" else "")
        task = PROMPT.format(image_ref=img, **fmt)
        # popups: rounds built for another popup skeleton (before the current frame mode) get a new draft
        stale = pop is not None and rounds and not any(popup.SKELETON in r.read_text(encoding="utf-8")
                                                       for r in rounds)
        make_draft = draft and (not rounds or stale)
        if make_draft:
            if pop:
                html, css, notes = popup.draft(manifest, plan, plans["theme"], mp, unit, font_table)
            else:
                html, css, notes = D.build(manifest, font_table, mp, unit)
            n0 = int(rounds[-1].stem.split("_")[1]) + 1 if stale else 0
            if stale:
                log(f"[{unit}] rounds for an older popup skeleton: new draft round_{n0}.md")
            (ldir / "llm" / f"round_{n0}.md").write_text(f"```html\n{html}\n```\n\n```css\n{css}\n```\n",
                                                     encoding="utf-8")
            for nt in notes:
                log(f"[{unit}] draft: {nt}")
            task += (f"\n---\nA generated draft is in `{ldir / 'llm' / f'round_{n0}.md'}`: flow layout (flex columns/rows "
                     "with padding, gap and margins; absolute only for overlapping elements), exact boxes, text placed "
                     "with the font metrics, content images as <img>, decor as backgrounds, scroll containers, mapping "
                     f"attributes and motion already applied. It has been checked: read `{ldir / 'FIX.md'}`. Improve it "
                     f"into round_{n0 + 1}.md: semantic BEM names, components, <button>/<a> for interactive things, "
                     "grid where a block reads better as one; keep the flow and every check green. Then run "
                     f"`{check_cmd}`.\n")
        else:
            task += (f"\n---\nOpen the image first. Write your answer (the ```html and ```css blocks) to "
                     f"`{ldir / 'llm' / 'round_0.md'}`, then run `{check_cmd}` and follow `{ldir / 'FIX.md'}`.\n")
        (ldir / "TASK.md").write_text(task, encoding="utf-8")
        log(f"[{unit}] agent task -> {ldir / 'TASK.md'}" + (f" (+ checked draft round_{n0}.md)" if make_draft else ""))
        if make_draft:
            return run_unit(out, unit, "check", font_table, requirement=requirement, with_motion=with_motion, log=log)
        return None

    if mode == "check":
        if not rounds:
            raise SystemExit(f"[{unit}] no answer yet: write {ldir / 'llm' / 'round_0.md'} (see TASK.md)")
        n = int(rounds[-1].stem.split("_")[1])
        html, css = parse(rounds[-1].read_text(encoding="utf-8"))
        page = write_preview(ldir, html, css, bg_color)
        rep = compare.run(ref, ldir / f"verify_r{n}", url=page.resolve().as_uri(), targets=targets,
                          selector=".stage", log=lambda m: log(f"[{unit}] round {n} {m}"))
        if record:
            video = compare.record_motion(page.resolve().as_uri(), (w, h), ldir / f"verify_r{n}" / "motion.gif")
            log(f"[{unit}] motion recording -> {video}")
        vdir = ldir / f"verify_r{n}"
        bad = sum(1 for t in rep["texts"] if t["issues"])
        bad_i = sum(1 for r in rep["images"] if r["issues"])
        bad_m = sum(1 for a in rep["motion"] if a["problems"])
        clean = not (bad or bad_i or bad_m) and not (len(anims) > len(rep["motion"]))
        cur, nxt = rounds[-1], ldir / "llm" / f"round_{n + 1}.md"
        # the answer is a file the agent already has: point at it instead of pasting it (FIX.md stays small)
        fix = [f"# {unit} — round {n} checked", "",
               f"{len(rep['texts'])} texts ({bad} off), {len(rep['images'])} images ({bad_i} off), "
               f"{len(rep['motion'])} animated ({bad_m} broken), pixel mismatch {rep['overall_mismatch_pct']}%.", "",
               report_text(rep, len(anims)), "",
               f"Look at `{vdir / 'compare.png'}` (PSD / page / diff) and `{vdir / 'regions'}` (PSD | page crops)."]
        if clean:
            fix += ["", "**Clean**: every text and image is in place. The remaining mismatch is anti-aliasing / effects. "
                    f"Only write `{nxt.name}` for structure work still open in TASK.md (names, flex/grid, buttons); "
                    "otherwise this unit is done."]
        else:
            fix += ["", f"Next: copy `{cur}` to `{nxt}`, fix only what is listed above (edit the rules in place, keep "
                    f"everything else), then run `{check_cmd}`. Repeat until it says Clean."]
        if rep["motion"]:
            fix += ["", "Motion is already checked every round (the list above). Record it (`--motion`: motion.gif + "
                    "motion.png, +12 s per check) only once, when the unit is Clean and you need to see the animation."]
        (ldir / "FIX.md").write_text("\n".join(fix) + "\n", encoding="utf-8")
        log(f"[{unit}] round {n}: {bad} text / {bad_i} image issue(s), {len(rep['motion'])} animated / {bad_m} "
            f"motion problem(s) -> {'clean' if clean else 'next steps in ' + str(ldir / 'FIX.md')}")
        return {"unit": unit, "round": n, "report": rep, "fonts_missing": sorted(missing)}

    if not model:
        raise SystemExit("API mode needs --model provider:model-id (anthropic|gemini|openai)")
    for f in rounds:
        f.unlink()
    log(f"[{unit}] asking {model} for the layout ({len(elements)} top-level elements)")
    text = llm.complete(model, PROMPT.format(image_ref="the attached image", **fmt), [Image.open(ref)],
                        max_tokens=max_tokens)
    (ldir / "llm" / "round_0.md").write_text(text, encoding="utf-8")
    best = None
    for rnd in range(refine + 1):
        html, css = parse(text)
        page = write_preview(ldir, html, css, bg_color)
        rep = compare.run(ref, ldir / f"verify_r{rnd}", url=page.resolve().as_uri(), targets=targets,
                          selector=".stage", log=lambda m: log(f"[{unit}] round {rnd} {m}"))
        if best is None or score(rep) < score(best[2]):
            best = (html, css, rep, rnd)
        if rnd == refine:
            break
        comp = Image.open(ldir / f"verify_r{rnd}" / "compare.png")
        text = llm.complete(model, REFINE.format(image_ref="The attached image", report=report_text(rep, len(anims)),
                                                 html=html, css=css), [comp], max_tokens=max_tokens)
        (ldir / "llm" / f"round_{rnd + 1}.md").write_text(text, encoding="utf-8")
    html, css, rep, rnd = best
    write_preview(ldir, html, css, bg_color)
    log(f"[{unit}] best round {rnd}: mismatch {rep['overall_mismatch_pct']}% -> {ldir / 'index.html'}")
    return {"unit": unit, "round": rnd, "report": rep, "fonts_missing": sorted(missing)}


def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n.get("children", []))
