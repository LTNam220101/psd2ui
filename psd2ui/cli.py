"""psd2ui — PSD -> exact assets + spec -> requirement mapping -> Flexbox/Grid layout -> React/SCSS,
verified against the PSD render.

The judgement steps (map, layout) are done by whoever runs the CLI:
  - agent mode (default): Claude Code / Codex / omp is the model. The CLI writes *TASK.md files, the agent
    writes the answer, `--check` verifies it and writes FIX.md. No API key needed.
  - API mode: add --model provider:model-id (anthropic|gemini|openai) and the CLI calls the model itself.

  psd2ui run     DESIGN.psd --out DIR [--requirement REQUIREMENT.md] [--model P:ID] [--project PATH]
  psd2ui extract DESIGN.psd --out DIR          layer tree, text styles, reference render
  psd2ui assets  DESIGN.psd --out DIR          automatic cut plan + exact export -> DIR/assets, DIR/<unit>/manifest.json
  psd2ui map     DIR [--check]                 REQUIREMENT.md <-> design units/elements -> DIR/mapping.json
  psd2ui layout  DIR [--check]                 Flexbox/Grid HTML/CSS per unit, verified against the PSD
  psd2ui react   DIR                           layout -> DIR/react/<Component>/{index.tsx,Style.module.scss}
  psd2ui install DIR --project PATH            copy assets -> public/images, components -> src/pages
  psd2ui prune   --project PATH [--out DIR] [--prefix P] [--apply]   delete the installed images the UI does not use
  psd2ui verify  DIR --unit U|all --url URL    diff the running app against each unit (inputs from mapping.json)
  psd2ui verify  --ref PNG --url URL           diff any page against a reference
  psd2ui api     PROJECT [--design DIR] [--probe]   API wiring plan -> design/api/API_PLAN.md + api.json
  psd2ui verify-api PROJECT --url URL [--actions F]  record the app's API calls per route, check them vs the schema
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
from pathlib import Path

from . import compare, extract, fonts, layout, llm, plan, popup, prune, react, render
from . import draft as D
from . import mapping as M
from . import psd as P


def log(msg: str) -> None:
    print(msg, flush=True)


def load_psd(path: str):
    p = Path(path).expanduser().resolve()
    if not p.exists():
        sys.exit(f"no such file: {p}")
    t = time.time()
    psd = P.open_psd(p)
    log(f"opened {p.name}: {psd.width}x{psd.height} in {time.time() - t:.1f}s")
    return p, psd


def units_in(out: Path, only: list[str] | None) -> list[str]:
    units = sorted(d.name for d in out.iterdir() if (d / "manifest.json").exists())
    if only:
        missing = set(only) - set(units)
        if missing:
            sys.exit(f"unknown unit(s) {sorted(missing)}; available: {units}")
        units = [u for u in units if u in only]
    if not units:
        sys.exit(f"no units in {out}: run `psd2ui assets` first")
    return units


def popup_units(out: Path, mp: dict) -> set[str]:
    """Popup units (role modal/alert) and every hidden unit drawn inside one (a tab of a popup)."""
    parent = {}
    for d in out.iterdir():
        f = d / "manifest.json"
        if f.exists():
            for c in json.loads(f.read_text(encoding="utf-8")).get("state_units", []):
                parent[c] = d.name
    pops = set()
    for u in units_in(out, None):
        x, seen = u, set()
        while x and x not in seen:
            if popup.info(x, mp):
                pops.add(u)
                break
            seen.add(x)
            x = parent.get(x)
    return pops


def build_units(out: Path, only: list[str] | None, mp: dict) -> list[str]:
    """Units to build. mapping.json "popups": "frame" (default): popup units are built on the shared popup theme and
    the hidden states drawn inside a popup (not app states) are left out; "manual": the team builds popups by hand,
    popup units and their states are left out. Units named with --unit are always processed."""
    units = units_in(out, only)
    if only:
        return units
    pops = popup_units(out, mp) & set(units)
    if popup.mode(mp) == "manual":
        skip, why = pops, "popups are built by hand (mapping.json \"popups\": \"manual\")"
    else:
        skip, why = {u for u in pops if not popup.info(u, mp)}, "states drawn inside a popup"
    if skip:
        log(f"{why}: skipping {len(skip)} unit(s): {', '.join(sorted(skip))}")
    return [u for u in units if u not in skip]


def requirement_path(a) -> Path | None:
    """--requirement, else ./REQUIREMENT.md (written by the create-requirement skill) when present."""
    if getattr(a, "requirement", None):
        p = Path(a.requirement).expanduser()
        if not p.exists():
            sys.exit(f"no such requirement file: {p}")
        return p
    p = Path("REQUIREMENT.md")
    return p if p.exists() else None


def component_name(unit: str, names: dict[str, str], mp: dict) -> str:
    if unit in names:
        return names[unit]
    comp = mp.get("units", {}).get(unit, {}).get("component")
    if comp:
        return comp
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", unit) if p]
    name = "".join(p[:1].upper() + p[1:] for p in parts) or "Screen"
    return name if name[0].isalpha() else f"Screen{name}"


def cmd_extract(a) -> dict:
    psd_path, psd = load_psd(a.psd)
    return extract.run(psd_path, psd, Path(a.out), render.pick_renderer(a.renderer), a.artboard, log)


def cmd_assets(a, spec: dict | None = None, loaded=None):
    psd_path, psd = loaded or load_psd(a.psd)
    out = Path(a.out)
    renderer = render.pick_renderer(a.renderer)
    if spec is None:
        spec_path = out / "spec.json"
        spec = (json.loads(spec_path.read_text(encoding="utf-8")) if spec_path.exists()
                else extract.run(psd_path, psd, out, renderer, a.artboard, log))
    if renderer == "psd-tools":
        log("WARNING: psd-tools renderer: assets are approximate (drop shadows, some adjustments); "
            "use Photoshop (--renderer photoshop) for pixel-exact exports")
    res = plan.run(psd_path, psd, spec, out, renderer, a.format, a.prefix, log)
    project = getattr(a, "project", None)
    if project:  # images in public/images and Base.module.scss fresh right after the cut, before mapping / build
        project = Path(project).expanduser()
        if not (project / "package.json").exists():
            sys.exit(f"{project} does not look like a project (no package.json)")
        img_dir = project / "public" / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        kept = install_assets(out, img_dir, project, False)
        if kept:
            log(f"kept the project's own version of: {', '.join(kept)}")
        generate_css(project)
    return res


def cmd_map(a) -> dict | None:
    out = Path(a.out)
    if a.check:
        return M.check(out, log)
    req = requirement_path(a)
    if req is None:
        sys.exit("map needs a requirement: --requirement PATH or ./REQUIREMENT.md")
    units_in(out, None)
    return M.run(out, req, a.model, a.max_tokens, log)


def font_table(a) -> dict:
    project = Path(a.project).expanduser() if getattr(a, "project", None) else None
    fdir = Path(a.fonts).expanduser() if getattr(a, "fonts", None) else None
    table = fonts.resolve(project, fdir)
    if not table:
        log("note: no --project/--fonts given: font families are guessed from PostScript names and the preview "
            "uses fallback fonts, so text positions will be approximate")
    return table


def cmd_layout(a) -> list[dict | None]:
    out = Path(a.out)
    table = font_table(a)
    req = requirement_path(a)
    req_text = req.read_text(encoding="utf-8") if req else None
    mode = "check" if a.check else ("api" if a.model else "agent")

    def one(u: str, m: str = mode):
        r = layout.run_unit(out, u, m, table, model=a.model, refine=a.refine, max_tokens=a.max_tokens,
                            requirement=req_text, with_motion=not a.no_motion,
                            record=getattr(a, "motion", False), draft=not getattr(a, "no_draft", False), log=log)
        if r is None and m == "agent" and getattr(a, "check_existing", False) \
                and any((out / u / "layout" / "llm").glob("round_*.md")):
            r = one(u, "check")  # build: units that already have rounds are re-checked, not re-drafted
        return r

    mp = M.load(out)
    units = build_units(out, a.unit, mp)
    if any(popup.info(u, mp) for u in units):  # frames of every popup of the design -> popups.json (shared theme)
        popup.prepare(out, mp, table, log)
    if mode == "api":
        return [one(u) for u in units]
    # drafts and checks are independent per unit (each its own browser): run a few at once
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, min(getattr(a, "jobs", 4), len(units)))) as ex:
        res = list(ex.map(one, units))
    if mode == "agent" and not getattr(a, "check_existing", False):
        log("next: for each unit write layout/llm/round_0.md from its TASK.md, then "
            f"`psd2ui layout {out} --check --unit <unit>`")
    return res


def generate_css(project: Path) -> None:
    """The project's `generate-css` script (Base.module.scss from public/images), with its own package manager."""
    import subprocess
    scripts = json.loads((project / "package.json").read_text(encoding="utf-8")).get("scripts", {})
    if "generate-css" not in scripts:
        log("no generate-css script in package.json: skipped")
        return
    pm = next((m for f, m in (("bun.lockb", "bun"), ("bun.lock", "bun"), ("pnpm-lock.yaml", "pnpm"),
                                ("yarn.lock", "yarn")) if (project / f).exists()), "npm")
    r = subprocess.run([pm, "run", "generate-css"], cwd=project, capture_output=True, text=True)
    log(f"{pm} run generate-css: " + ("ok" if r.returncode == 0 else f"failed\n{(r.stdout + r.stderr)[-800:]}"))


def cmd_build(a) -> None:
    """One step from the mapped design to the project: drafts (generated + checked: pages, and popups on the shared
    popup theme), React pages / modals / alert calls, shared header and background, install, generate-css. Then a
    summary of what is left to wire."""
    out, project = Path(a.out), Path(a.project).expanduser()
    t0 = time.time()
    a.check, a.model, a.refine, a.max_tokens, a.unit, a.check_existing = False, None, 1, 16000, None, True
    res = [r for r in cmd_layout(a) if r]
    bad = [r["unit"] for r in res if any(t["issues"] for t in r["report"]["texts"])
           or any(i["issues"] for i in r["report"].get("images", []))]
    a.name = None
    cmd_react(a)
    a.force, a.quiet_next = False, True
    cmd_install(a)
    generate_css(project)
    mp = M.load(out)
    routes: dict[str, list[str]] = {}
    for u, e in mp.get("units", {}).items():
        r = e.get("route") or (e.get("open") or {}).get("route")
        if r and not popup.info(u, mp):
            routes.setdefault(r, []).append(e.get("component") or u)
    log(f"build: {len(res)} unit(s) drafted+checked, React pages installed in {time.time() - t0:.0f} s"
        + (f"; not clean (see <unit>/layout/FIX.md): {', '.join(bad)}" if bad else "; all clean"))
    log("next: routes in src/App.tsx — " + "; ".join(f"{r}: {', '.join(c)}" for r, c in sorted(routes.items()))
        + f" — merge {out}/react/layout/Header.tsx into src/layouts/Header.tsx, then one feature worker per route")
    built = set(build_units(out, None, mp))
    plans = popup.load(out)
    for u, p in (plans or {}).get("units", {}).items():
        if u not in built or p.get("class") is None:
            continue
        e = mp["units"][u]
        trig = f" — opened by: {e['trigger']}" if e.get("trigger") else ""
        if p["role"] == "modal":
            comp = component_name(u, {}, mp)
            comp = comp if comp.startswith("Modal") else f"Modal{comp}"
            flag = f"{comp[0].lower()}{comp[1:]}Status"
            log(f"popup {comp} ({p['class']}): add `{flag}?: boolean` to src/store, render <{comp} /> once (e.g. "
                f"MainLayout), open with updateState('{flag}', true){trig}")
        else:
            comp = component_name(u, {}, mp)
            log(f"popup {comp} (alert): src/components/Alert/{comp}.ts builds its customHtml; show it with the "
                f"call in its doc comment{trig}")
    if plans:
        log(f"popup frames and what each popup uses: {out / popup.REPORT_FILE}")


def cmd_react(a) -> list[Path]:
    """Screens/tabs/pages -> react/pages/<Component>/ (CSS module). Popups (frame mode) follow the project
    conventions: modal -> react/modals/Modal<Name>.tsx (<Modal>) + Modal<Name>.module.scss (its content), alert ->
    react/alerts/<Name>.ts (customHtml builder + the showSuccess/showError/showConfirm call) + <Name>.module.scss;
    the popup frames -> react/modal_theme.json, edits of the project's base popup rules applied by `install`."""
    out = Path(a.out)
    names = dict(n.split("=", 1) for n in (a.name or []))
    mp = M.load(out)
    rdir = out / "react"
    written = []
    shared_bg = event_background(out, mp)
    header_done = False
    units = build_units(out, a.unit, mp)
    plans = popup.load(out) if any(popup.info(u, mp) for u in units) else None
    shutil.rmtree(rdir / "modal_scss", ignore_errors=True)  # appended _modal.scss blocks of earlier versions
    for old in (rdir / "alerts").glob("*.md") if (rdir / "alerts").exists() else []:
        old.unlink()
    for u in units:
        ldir = out / u / "layout"
        if not (ldir / "layout.html").exists():
            log(f"[{u}] no layout yet, skipped (run `psd2ui layout`)")
            continue
        w, h = json.loads((out / u / "manifest.json").read_text(encoding="utf-8"))["size"]
        html = (ldir / "layout.html").read_text(encoding="utf-8")
        css = (ldir / "layout.css").read_text(encoding="utf-8")
        comp = component_name(u, names, mp)
        pop = popup.info(u, mp)
        plan = (plans or {}).get("units", {}).get(u) if pop else None
        if pop and plan is None:
            log(f"[{u}] popup without a frame plan ({out / popup.PLAN_FILE}): run `psd2ui build` / `layout` first")
            continue
        if pop and plan.get("class") is None:
            pop = None  # no frame image: built like a page
        try:
            if pop and pop[0] == "modal":
                comp = comp if comp.startswith("Modal") else f"Modal{comp}"
                tsx, block = react.convert_modal(html, css, comp, u, stage_w=w, stage_h=h)
                f = rdir / "modals" / f"{comp}.tsx"
                s = rdir / "modals" / f"{comp}.module.scss"
            elif pop:
                tsx, block = react.convert_alert(html, css, comp, u, pop[2], stage_w=w, stage_h=h,
                                                 trigger=mp.get("units", {}).get(u, {}).get("trigger", ""))
                f = rdir / "alerts" / f"{comp}.ts"
                s = rdir / "alerts" / f"{comp}.module.scss"
            else:
                manifest = json.loads((out / u / "manifest.json").read_text(encoding="utf-8"))
                bg = next((n for n in manifest["tree"] if n["type"] == "background" and not n.get("error")), None)
                stage_bg = "transparent" if bg and shared_bg and same_background(out, bg, shared_bg) else None
                cut = react.split_header(html, css)
                if cut:
                    html, css, h_html, h_css, note = cut
                    if note:
                        log(f"[{u}] header: {note}")
                    if not header_done:  # one shared header, from the first page unit that has it
                        h_tsx, h_scss = react.convert(h_html, h_css, "Header", stage_w=w, stage_h=h, stage=False,
                                                      module="./Header.module.scss")
                        hd = rdir / "layout"
                        hd.mkdir(parents=True, exist_ok=True)
                        (hd / "Header.tsx").write_text(h_tsx, encoding="utf-8")
                        (hd / "Header.module.scss").write_text(h_scss, encoding="utf-8")
                        written.append(hd / "Header.tsx")
                        header_done = True
                        log(f"[{u}] header -> {hd}/Header.tsx, Header.module.scss (shared, z-index 500)")
                tsx, scss = react.convert(html, css, comp, stage_w=w, stage_h=h, stage_background=stage_bg)
                d = rdir / "pages" / comp
                d.mkdir(parents=True, exist_ok=True)
                (d / "index.tsx").write_text(tsx, encoding="utf-8")
                (d / "Style.module.scss").write_text(scss, encoding="utf-8")
                written.append(d)
                log(f"[{u}] page -> {d}/index.tsx, Style.module.scss" + (" (header removed)" if cut else "")
                    + (" (background on #main-body)" if stage_bg else (" (own backdrop on .stage)" if bg else ""))
                    + ("" if (w, h) == (1920, 1080) else f"  (stage {w}x{h}: px2res assumes the project's $windowWidth/Height)"))
                continue
        except ValueError as e:
            log(f"[{u}] skipped: {e}")
            continue
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(tsx, encoding="utf-8")
        s.parent.mkdir(parents=True, exist_ok=True)
        s.write_text(block, encoding="utf-8")
        written.append(f)
        log(f"[{u}] {pop[0]} ({plan['class']}) -> {f}, content styles -> {s}")
    if plans and plans["theme"]:
        rep = next(iter(plans["theme"].values()))["rep"]
        w, h = json.loads((out / rep / "manifest.json").read_text(encoding="utf-8"))["size"]
        s = rdir / "modal_theme.json"
        s.parent.mkdir(parents=True, exist_ok=True)
        s.write_text(json.dumps({"stage": [w, h], "rules": popup.theme_rules(plans["theme"])}, ensure_ascii=False,
                                indent=1), encoding="utf-8")
        log(f"popup theme ({', '.join(plans['theme'])}) -> {s} (edits of src/styles/base/_modal.scss, by `install`)")
    if shared_bg:
        blk = rdir / "base_scss" / "background.scss"
        blk.parent.mkdir(parents=True, exist_ok=True)
        cover_bg = mp.get("background", "cover") == "cover"
        if shared_bg.get("css"):  # a flat colour / gradient: CSS on the page, no image
            decls = D.backdrop_css(shared_bg["css"]) or {}
            body = "".join(f"  {k}: {v};\n" for k, v in decls.items() if k.startswith("background"))
            main = "".join(f"  {k}: {v};\n" for k, v in decls.items())
            what = f"CSS background ({shared_bg['css'].get('background', '')[:60]})"
        else:
            url = f"/images/{Path(shared_bg['file']).name}"
            # stage: exact (content is aligned to it); body: the same image covering the bands a non-16:9 screen
            # leaves around the stage. mapping "background": "fit" keeps it inside 1920x1080 (special backgrounds).
            body = f"  background: url({url}) center / cover no-repeat;\n"
            main = f"  background-image: url({url});\n  background-size: 100% 100%;\n"
            what = Path(shared_bg["file"]).name
        blk.write_text("// psd2ui:background begin — generated, re-run `psd2ui install` to update\n"
                       + (f"body {{\n{body}}}\n" if cover_bg and body else "")
                       + f"#main-body {{\n{main}}}\n// psd2ui:background end\n", encoding="utf-8")
        log(f"event background {what} -> {blk} (for src/styles/base/_base.scss)")
    return written


def event_background(out: Path, mp: dict) -> dict | None:
    """Background node of the main screen (role screen, else the first page unit): the site background, an image
    (`file`) or CSS (`css`)."""
    pages = [u for u in units_in(out, None) if not popup.info(u, mp)]
    roles = {u: mp.get("units", {}).get(u, {}).get("role") for u in pages}
    for u in sorted(pages, key=lambda u: roles[u] != "screen"):
        tree = json.loads((out / u / "manifest.json").read_text(encoding="utf-8"))["tree"]
        bg = next((n for n in tree if n["type"] == "background" and not n.get("error")), None)
        if bg:
            return bg
    return None


def same_background(out: Path, a: dict, b: dict) -> bool:
    """Two background nodes draw the same: equal CSS, or equal pixels."""
    if a.get("css") or b.get("css"):
        return a.get("css") == b.get("css")
    return same_image(out / a["file"], out / b["file"])


def same_image(a: Path, b: Path) -> bool:
    """Equal pixels (JPEG noise tolerated): each unit renders its own background file."""
    if a == b:
        return True
    from PIL import Image
    import numpy as np
    ia, ib = Image.open(a).convert("RGB"), Image.open(b).convert("RGB")
    if ia.size != ib.size:
        return False
    return float(np.abs(np.asarray(ia, np.int16) - np.asarray(ib, np.int16)).mean()) < 2.0


def _sha1(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()


def install_assets(out: Path, img_dir: Path, project: Path, force: bool) -> list[str]:
    """Copy <out>/assets to public/images. The ledger <out>/.cache/installed.json remembers what psd2ui wrote, so a
    re-cut updates its own files in place (never a file the project already had, or one edited since, unless
    --force) and lists files it installed earlier that the cut no longer produces (deleted when nothing in src/
    references them). Returns the names kept as they were."""
    ledger_f = out / ".cache" / "installed.json"
    ledger_all = json.loads(ledger_f.read_text(encoding="utf-8")) if ledger_f.exists() else {}
    ledger: dict[str, str] = ledger_all.get(str(project.resolve()), {})
    pruned = set() if force else prune.load_pruned(out, project)  # deleted by `prune`: a re-cut does not bring them back
    current = {f.name: f for f in sorted((out / "assets").glob("*")) if f.is_file() and f.name not in pruned}
    if force and prune.pruned_file(out).exists():
        prune.save_pruned(out, project, set())
    skipped, added, updated = [], 0, 0
    for name, f in current.items():
        dest = img_dir / name
        new = _sha1(f)
        if dest.exists():
            have = _sha1(dest)
            if have == new:
                ledger[name] = new
                continue
            if not force and ledger.get(name) != have:  # the project's own file, or edited after install
                skipped.append(name)
                continue
            updated += 1
        else:
            added += 1
        shutil.copy2(f, dest)
        ledger[name] = new
    stale = [n for n in ledger if n not in current]
    srcs = [p for p in (project / "src").rglob("*") if p.is_file() and p.suffix in
            (".ts", ".tsx", ".js", ".jsx", ".scss", ".css")] if stale else []
    # a duplicate merged by the cut: its references in src/ move to the kept file (`wc_flag_10` -> `wc_flag`,
    # as an image path or a Base.module.scss class), so the project needs no manual rename
    dups = json.loads((out / "duplicates.json").read_text(encoding="utf-8")) if (out / "duplicates.json").exists() else {}
    moves = {n: Path(dups[f"assets/{n}"]).name for n in stale
             if f"assets/{n}" in dups and Path(dups[f"assets/{n}"]).name in current}
    changed = plan.rewrite_file_refs([p for p in srcs if p.name != "Base.module.scss"], moves)  # Base: regenerated
    if changed:
        log(f"assets: references to {len(moves)} merged duplicate(s) moved to the kept file in {changed} src file(s)")
    src_text = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in srcs
                         if p.name != "Base.module.scss")
    for n in stale:
        dest = img_dir / n
        if re.search(rf"(?<![\w.-]){re.escape(n)}(?![\w-])", src_text):
            log(f"stale asset {n}: no longer cut, but still referenced in src/ — replace the reference, re-run install")
            continue
        if dest.exists() and _sha1(dest) == ledger[n]:
            dest.unlink()
        del ledger[n]
    ledger_all[str(project.resolve())] = ledger
    ledger_f.parent.mkdir(parents=True, exist_ok=True)
    ledger_f.write_text(json.dumps(ledger_all, indent=1, sort_keys=True), encoding="utf-8")
    log(f"assets -> {img_dir}: {added} added, {updated} updated" + (f", {len(skipped)} kept" if skipped else ""))
    return skipped


def cmd_prune(a) -> None:
    """Dry run by default: list the installed images nothing in the project uses. --apply deletes them (and the
    Base.module.scss classes of the ones that had one), remembered so a re-cut / re-install does not bring them back."""
    project = Path(a.project).expanduser()
    out = Path(a.out) if a.out else None
    if out is None and not a.prefix:
        sys.exit("prune needs --out DIR (images installed by psd2ui) and/or --prefix P (e.g. Figma assets)")
    cand = prune.candidates(project, out, a.prefix)
    unused, notes = prune.find_unused(project, cand)
    for n in notes:
        log(f"prune: {n}")
    log(f"prune: {len(unused)} of {len(cand)} installed image(s) unused" + ("" if a.apply else " (dry run, --apply deletes)"))
    for n in unused:
        log(f"  {n}")
    if not a.apply or not unused:
        return
    for n in unused:
        (project / "public" / "images" / n).unlink()
    if out is not None:
        lf = out / ".cache" / "installed.json"
        if lf.exists():
            led = json.loads(lf.read_text(encoding="utf-8"))
            for n in unused:
                led.get(str(project.resolve()), {}).pop(n, None)
            lf.write_text(json.dumps(led, indent=1, sort_keys=True), encoding="utf-8")
        prune.save_pruned(out, project, prune.load_pruned(out, project) | set(unused))
    generate_css(project)
    log(f"prune: deleted {len(unused)} image(s); verify again (`verify --unit all`) before reporting")


def cmd_install(a) -> None:
    out, project = Path(a.out), Path(a.project).expanduser()
    if not (project / "package.json").exists():
        sys.exit(f"{project} does not look like a project (no package.json)")
    rdir = out / "react"
    img_dir = project / "public" / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    skipped = install_assets(out, img_dir, project, a.force)
    for d in sorted((rdir / "pages").glob("*")) if (rdir / "pages").exists() else []:
        dest = project / "src" / "pages" / d.name
        if dest.exists() and not a.force:
            skipped.append(f"src/pages/{d.name}")
            continue
        shutil.copytree(d, dest, dirs_exist_ok=True)
        log(f"installed page {dest}")
    for f in sorted((rdir / "layout").glob("*")) if (rdir / "layout").exists() else []:
        dest = project / "src" / "layouts" / f.name
        if dest.exists() and not a.force:
            skipped.append(f"src/layouts/{f.name}")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dest)
        log(f"installed {dest}" + ("  (rendered by MainLayout above every page; wire its buttons to the store flags)"
                                    if f.suffix == ".tsx" else ""))
    bg_blk = rdir / "base_scss" / "background.scss"
    if bg_blk.exists():
        base = project / "src" / "styles" / "base" / "_base.scss"
        how = popup.install_block(base, bg_blk.read_text(encoding="utf-8"), "background")
        log(f"{how} psd2ui:background block in {base} (#main-body)")
    mdir = popup.modal_dir(project)
    if (rdir / "modals").exists() and not (mdir / "Modal.tsx").exists():
        log(f"note: no Modal.tsx in {mdir}: the generated modals import it from './Modal'")
    for kind, dest_dir in (("modals", mdir), ("alerts", project / "src" / "components" / "Alert")):
        for f in sorted((rdir / kind).glob("*")) if (rdir / kind).exists() else []:
            dest = dest_dir / f.name
            rel = dest.relative_to(project).as_posix()
            if dest.exists() and not a.force:
                skipped.append(rel)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dest)
            if f.suffix in (".tsx", ".ts"):
                log(f"installed {kind[:-1]} {rel} (+ {f.stem}.module.scss)")
    modal_scss = project / "src" / "styles" / "base" / "_modal.scss"
    mp = M.load(out)
    # blocks appended by earlier versions (theme, whole modals, alert content): the theme now edits the base rules
    for name in [popup.THEME_BLOCK, *(u for u, e in mp.get("units", {}).items() if e.get("role") in ("modal", "alert"))]:
        if popup.remove_block(modal_scss, name):
            log(f"removed the appended psd2ui:{name} block from {modal_scss}")
    theme = rdir / "modal_theme.json"
    if theme.exists():
        changed, created = popup.apply_theme(modal_scss, json.loads(theme.read_text(encoding="utf-8")))
        log(f"popup frames -> {modal_scss}: {changed} declaration(s) changed in the existing popup rules"
            + (f", {created} nested rule(s) added" if created else "") + ("" if changed or created else " (up to date)"))
    if skipped:
        log(f"kept existing (use --force to overwrite): {', '.join(skipped)}")
    if not getattr(a, "quiet_next", False):
        log("next: add page routes in src/App.tsx, run `generate-css`, then "
            f"`psd2ui verify {out} --unit all --url http://localhost:5173 --project {project}`")


def cmd_bench(a) -> None:
    from . import bench
    renderer = render.pick_renderer(a.renderer)
    paths = [Path(p).expanduser().resolve() for p in a.psds]
    for p in paths:
        if not p.exists():
            sys.exit(f"no such file: {p}")
    rows = bench.run(paths, Path(a.out), renderer, log, warm=a.warm)
    log("\n" + bench.table(rows))
    if a.save_baseline:
        bench.save(rows, Path(a.save_baseline))
        log(f"baseline saved -> {a.save_baseline}")
    bench.save(rows, Path(a.out) / "bench.json")
    if a.baseline:
        bad, notes = bench.compare(rows, json.loads(Path(a.baseline).read_text(encoding="utf-8")))
        for n in notes:
            log(f"note: {n}")
        for b in bad:
            log(f"REGRESSION: {b}")
        if bad:
            sys.exit(1)
        log("bench: no regression vs baseline")


def cmd_verify(a) -> None:
    if a.design:
        if not a.unit:
            sys.exit("verify DIR needs --unit <unit> (repeatable) or --unit all")
        return verify_units(a)
    if a.unit or not a.ref:
        sys.exit("verify needs DIR --unit <unit> (e.g. psd2ui verify design/event --unit all --url URL), or --ref PNG")
    ref = Path(a.ref)
    targets = None
    if a.manifest:
        table = fonts.resolve(Path(a.project).expanduser(), None) if a.project else None
        targets = compare.targets_from_manifest(json.loads(Path(a.manifest).read_text(encoding="utf-8")), table)
    elif a.spec:
        targets = compare.targets_from_spec(json.loads(Path(a.spec).read_text(encoding="utf-8")), ref)
    compare.run(ref, Path(a.out) if a.out else ref.parent / "verify", url=a.url,
                shot_path=Path(a.shot) if a.shot else None, targets=targets, selector=a.selector,
                clicks=a.click or [], wait=a.wait, freeze=a.animations == "freeze", threshold=a.threshold,
                tol=a.tol, viewports=compare.parse_viewports(a.viewports) if a.viewports else (),
                cover=not a.background_fit, isolate=bool(a.isolate), log=log)


def verify_units(a) -> None:
    """verify DIR --unit U|all: --ref, --manifest, --out, the route, the captured element and the clicks that open a
    popup/state come from mapping.json and the unit manifests (compare.unit_plan); explicit flags win."""
    out = Path(a.design)
    mp = M.load(out)
    names = units_in(out, None)
    every = "all" in a.unit
    todo = build_units(out, None, mp) if every else units_in(out, a.unit)
    given = {"ref": a.ref, "manifest": a.manifest, "out": a.out, "shot": a.shot, "click": a.click,
             "selector": a.selector, "route": a.route}
    if len(todo) > 1 and any(given.values()):
        sys.exit(f"--{'/--'.join(k for k, v in given.items() if v)} apply to one unit: use them with a single --unit")
    if not a.url and not a.shot:
        sys.exit("verify DIR --unit needs --url (the app root, e.g. http://localhost:5173)")
    manifests = {u: json.loads((out / u / "manifest.json").read_text(encoding="utf-8")) for u in names}
    table = fonts.resolve(Path(a.project).expanduser(), None) if a.project else None
    viewports = compare.parse_viewports(a.viewports) if a.viewports else ()
    plans = popup.load(out)  # popups (frame mode): frame / close / button are the theme's images

    def one(u: str) -> dict:
        plan = compare.override(compare.unit_plan(out, u, mp, manifests), ref=a.ref, manifest=a.manifest, out=a.out,
                                route=a.route, selector=a.selector, clicks=a.click or [], isolate=a.isolate)
        if every and u not in mp.get("units", {}) and plan["route"] is None and not plan["skip"]:
            plan["skip"] = f"{u} has no mapping.json entry (no route)"
        url = compare.page_url(a.url, plan["route"]) if a.url else None
        if plan["skip"]:
            log(f"[{u}] skipped: {plan['skip']}; open it with --click '<CSS selector>'"
                + (f": psd2ui verify {a.design} --unit {u} --url {a.url} --click '<selector>'" if not every else ""))
            return compare.summary_row(u, skipped=plan["skip"])
        clicks = plan["clicks"]
        if plan["opens"] and url and not a.shot:
            clicks, how, problem = compare.resolve_opening(url, tuple(manifests[u]["size"]), plan, a.wait)
            for h in how:
                log(f"[{u}] trigger {h}")
            if problem:
                log(f"[{u}] {problem}" + (f"\n  e.g. psd2ui verify {a.design} --unit {u} --url {a.url} "
                                          "--click '<selector>'" if not every else ""))
                return compare.summary_row(u, skipped=problem.split("; pass")[0])
        log(f"[{u}] {url or a.shot}" + (f" route {plan['route']}" if plan["route"] else " (no route in mapping.json: "
                                                                                         "--url as is)")
            + (f", element {plan['selector']}" if plan["selector"] else "")
            + (f", steps {' '.join(compare.step_text(c) for c in clicks)}" if clicks else "")
            + (", page behind hidden" if plan["isolate"] else ""))
        ref = Path(plan["ref"])
        if a.spec and not a.manifest:
            targets = compare.targets_from_spec(json.loads(Path(a.spec).read_text(encoding="utf-8")), ref)
        else:
            targets = compare.mark_dynamic(compare.targets_from_manifest(
                json.loads(Path(plan["manifest"]).read_text(encoding="utf-8")), table), mp, u)
            if plans and popup.info(u, mp) and not a.manifest:
                targets = popup.alias_targets(targets, plans["units"].get(u), plans["theme"])
        try:
            rep = compare.run(ref, Path(plan["out"]), url=url, shot_path=Path(a.shot) if a.shot else None,
                              targets=targets, selector=plan["selector"], clicks=clicks, wait=a.wait,
                              freeze=a.animations == "freeze", threshold=a.threshold, tol=a.tol, viewports=viewports,
                              cover=not a.background_fit, isolate=plan["isolate"], log=lambda m, u=u: log(f"[{u}] {m}"))
        except Exception as e:  # one broken unit (timeout, missing file) must not stop `--unit all`
            if len(todo) == 1:
                raise
            log(f"[{u}] failed: {e}")
            return compare.summary_row(u, skipped=f"failed: {str(e).splitlines()[0]}")
        return compare.summary_row(u, {**rep, "report": str(Path(plan["out"]) / "report.md")})

    # units are independent browser sessions against the dev server: run a few at once (each thread owns its own
    # Playwright instance)
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, min(a.jobs, len(todo)))) as ex:
        rows = list(ex.map(one, todo))
    if len(todo) > 1:
        log(f"verify: {len(todo)} unit(s) in {time.time() - t0:.0f} s ({a.jobs} at a time)")
    if len(todo) > 1:
        table_md = compare.summary_table(rows)
        (out / "verify").mkdir(parents=True, exist_ok=True)
        (out / "verify" / "summary.md").write_text(table_md, encoding="utf-8")
        log("\n" + table_md + f"-> {out / 'verify' / 'summary.md'}")
    elif rows and rows[0]["note"].startswith("skipped"):
        sys.exit(1)


def _cookie(a) -> str | None:
    """Session cookie: --cookie, else $PSD2UI_COOKIE (never written to any output)."""
    import os
    return a.cookie or os.environ.get("PSD2UI_COOKIE") or None


def cmd_api(a) -> None:
    from . import api
    project = Path(a.project).expanduser().resolve()
    out = Path(a.out).expanduser() if a.out else project / "design" / "api"
    api.run(project, out, schema=a.schema, design=Path(a.design).expanduser() if a.design else None,
            do_probe=a.probe, cookie=_cookie(a), host=a.host, log=log)


def cmd_verify_api(a) -> None:
    from . import apiverify
    project = Path(a.project).expanduser().resolve()
    out = Path(a.out).expanduser() if a.out else project / "design" / "api" / "verify"
    ok = apiverify.run(project, a.url, out, routes=a.routes, cookie=_cookie(a),
                       actions=Path(a.actions).expanduser() if a.actions else None, schema=a.schema, wait=a.wait,
                       jobs=a.jobs, log=log)
    if not ok:
        sys.exit(1)


def cmd_run(a) -> None:
    out = Path(a.out)
    loaded = load_psd(a.psd)
    spec = extract.run(loaded[0], loaded[1], out, render.pick_renderer(a.renderer), a.artboard, log)
    cmd_assets(a, spec, loaded)
    req = requirement_path(a)
    a.check, a.unit = False, None
    if req is None:
        log("note: no REQUIREMENT.md: skipping the requirement mapping")
    elif not a.model:
        cmd_map(a)
        log(f"next (agent): write {out / 'mapping.json'} from MAPPING_TASK.md, `psd2ui map {out} --check`, "
            f"re-run `psd2ui assets` if it lists split layers, then `psd2ui layout {out}`")
        return
    else:
        mp = cmd_map(a)
        if mp and mp.get("split"):
            cmd_assets(a, spec, loaded)
            M.check(out, log)
    cmd_layout(a)
    if not a.model:
        return
    cmd_react(a)
    if a.install:
        if not a.project:
            sys.exit("--install needs --project")
        cmd_install(a)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="psd2ui", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def psd_args(p):
        p.add_argument("psd")
        p.add_argument("--out", required=True, help="output dir, e.g. design/<event>")
        p.add_argument("--artboard", action="append", help="only these artboards (repeatable)")
        p.add_argument("--renderer", choices=["auto", "photoshop", "psd-tools"], default="auto",
                       help="auto = Photoshop when installed (pixel-exact), else psd-tools (approximate)")

    def asset_args(p):
        p.add_argument("--format", choices=["png", "webp"], default="png", help="raster format (background: jpg / webp)")
        p.add_argument("--prefix", default="", help="asset file name prefix, e.g. 'bday_' (avoids clashes in public/images)")

    def model_args(p):
        p.add_argument("--model", help="API mode: provider:model-id (anthropic|gemini|openai). Omit when an agent runs this")
        p.add_argument("--max-tokens", type=int, default=16000, help="API mode: output limit per call")
        p.add_argument("--requirement", help="requirement markdown (default ./REQUIREMENT.md if present)")

    def layout_args(p):
        model_args(p)
        p.add_argument("--refine", type=int, default=1, help="API mode: render/diff/fix rounds after the first answer")
        p.add_argument("--no-motion", action="store_true", help="static layout: no animation presets")
        p.add_argument("--no-draft", action="store_true", help="agent mode: no generated round_0.md draft")
        p.add_argument("--project", help="React project: fonts from its @font-face rules")
        p.add_argument("--fonts", help="directory of font files (when there is no project)")

    p = sub.add_parser("extract", help="layer tree + reference")
    psd_args(p)
    p = sub.add_parser("assets", help="auto cut plan + export")
    psd_args(p)
    asset_args(p)
    p.add_argument("--project", help="React project: install the cut images into public/images and run its "
                   "generate-css right away (Base.module.scss fresh before mapping/build)")
    p = sub.add_parser("map", help="requirement <-> design mapping")
    p.add_argument("out")
    model_args(p)
    p.add_argument("--check", action="store_true", help="validate the mapping.json written by the agent")
    p = sub.add_parser("layout", help="Flexbox/Grid layout per unit")
    p.add_argument("out")
    layout_args(p)
    p.add_argument("--check", action="store_true", help="agent mode: verify the latest answer, write FIX.md")
    p.add_argument("--motion", action="store_true", help="with --check: record motion.gif + motion.png contact sheet")
    p.add_argument("--unit", action="append", help="only these units (repeatable)")
    p.add_argument("--jobs", type=int, default=4, help="units drafted/checked at the same time (default 4)")
    p = sub.add_parser("build", help="mapped design -> project: drafts + react + install + generate-css")
    p.add_argument("out")
    layout_args(p)
    p.add_argument("--jobs", type=int, default=4, help="units drafted/checked at the same time (default 4)")
    p = sub.add_parser("react", help="layout -> React TSX + SCSS module (px2res)")
    p.add_argument("out")
    p.add_argument("--unit", action="append")
    p.add_argument("--name", action="append", help="unit=ComponentName (default: mapping.json, else from the unit)")
    p = sub.add_parser("install", help="copy assets/components into a React project")
    p.add_argument("out")
    p.add_argument("--project", required=True)
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("prune", help="delete installed images that nothing in the project uses")
    p.add_argument("--project", required=True)
    p.add_argument("--out", help="design dir: the images psd2ui installed from it (install ledger)")
    p.add_argument("--prefix", help="also every public/images file starting with this prefix (Figma assets)")
    p.add_argument("--apply", action="store_true", help="delete (default: list only)")
    p = sub.add_parser("verify", help="diff the app (or any page) against the PSD reference")
    p.add_argument("design", nargs="?", metavar="DIR",
                   help="design dir (design/<event>) with --unit: --ref/--manifest/--out, route, popup element and "
                   "opening clicks come from mapping.json; explicit flags win")
    p.add_argument("--unit", action="append", help="with DIR: unit to verify (repeatable), or 'all' + summary table")
    p.add_argument("--ref", help="reference PNG (default with DIR: DIR/<unit>/reference.png)")
    p.add_argument("--url", help="page URL; with DIR the app root, the unit's route is appended")
    p.add_argument("--route", help="with DIR: route instead of mapping.json units[...].route (or the parent screen's)")
    p.add_argument("--shot", help="existing screenshot instead of a browser capture")
    p.add_argument("--spec", help="spec.json: text/layer checks for a real page")
    p.add_argument("--manifest", help="unit manifest.json: text/element checks (default with DIR: the unit's)")
    p.add_argument("--project", help="with --manifest: compare font families as resolved from the project")
    p.add_argument("--selector", help="stage element (default #main-body, .stage, else viewport; with DIR popups: "
                   ".ReactModal__Overlay / .swal2-container)")
    p.add_argument("--click", action="append", help="click selector before capture (repeatable; with DIR replaces "
                   "the clicks derived from the mapping trigger)")
    p.add_argument("--isolate", action=argparse.BooleanOptionalAction, default=None,
                   help="hide the page behind the captured element on black (default with DIR: on for popups)")
    p.add_argument("--wait", type=int, default=800)
    p.add_argument("--animations", choices=["freeze", "keep"], default="freeze")
    p.add_argument("--threshold", type=int, default=40)
    p.add_argument("--tol", type=float, default=4.0)
    p.add_argument("--viewports", help="also check these screen sizes: 'default' (1366x768, 2560x1080, 2340x1080, "
                   "1024x768) or a list like 1366x768,2560x1080 (needs --url)")
    p.add_argument("--jobs", type=int, default=4, help="with --unit all: units verified at the same time (default 4)")
    p.add_argument("--background-fit", action="store_true",
                   help="the event background stays inside the stage: flat bands around it are not an issue")
    p.add_argument("--out")
    p = sub.add_parser("api", help="API wiring plan: endpoints, client code, cache effects, TODO -> field matches")
    p.add_argument("project", help="React project (create-ui output with `TODO: replace with API` markers)")
    p.add_argument("--design", help="design dir with mapping.json (field notes help matching)")
    p.add_argument("--schema", help="OpenAPI URL or file (default: the project's generate script / openapi-ts config)")
    p.add_argument("--out", help="output dir (default PROJECT/design/api): API_PLAN.md, api.json, samples/")
    p.add_argument("--probe", action="store_true", help="GET every endpoint that needs no unknown param (never another "
                   "method) with the cookie; save samples, check them against the schema")
    p.add_argument("--cookie", help="session cookie 'name=value; …' (default $PSD2UI_COOKIE); never stored")
    p.add_argument("--host", help="API host for --probe (default: the schema URL's host)")
    p = sub.add_parser("verify-api", help="run the app, record its API calls per route, check them against the schema")
    p.add_argument("project")
    p.add_argument("--url", required=True, help="app root on the dev server, e.g. http://localhost:5173")
    p.add_argument("--routes", nargs="+", help="routes to load (default: every <Route> of the app)")
    p.add_argument("--cookie", help="session cookie for the app origin (default $PSD2UI_COOKIE); never stored")
    p.add_argument("--actions", help="JSON {route: [steps]}: click/js/wait + expect / expect_refetch / expect_text")
    p.add_argument("--schema", help="OpenAPI URL or file (default: as `psd2ui api`)")
    p.add_argument("--wait", type=int, default=1500, help="ms to wait after load for late requests (default 1500)")
    p.add_argument("--jobs", type=int, default=4, help="routes checked at the same time (default 4)")
    p.add_argument("--out", help="output dir (default PROJECT/design/api/verify): report.md, report.json")
    p = sub.add_parser("bench", help="benchmark extract+assets on PSDs, reconstruction accuracy, regression check")
    p.add_argument("psds", nargs="+")
    p.add_argument("--out", default="bench/out")
    p.add_argument("--renderer", choices=["auto", "photoshop", "psd-tools"], default="auto")
    p.add_argument("--save-baseline", metavar="FILE")
    p.add_argument("--warm", action="store_true", help="keep the render cache (measure re-run speed)")
    p.add_argument("--baseline", metavar="FILE", help="compare with a saved baseline; exit 1 on regression")
    p = sub.add_parser("run", help="all stages (agent mode stops where the agent has to answer)")
    psd_args(p)
    asset_args(p)
    layout_args(p)
    p.add_argument("--name", action="append", help="unit=ComponentName")
    p.add_argument("--install", action="store_true", help="API mode: also copy into --project")
    p.add_argument("--force", action="store_true")

    a = ap.parse_args(argv)
    try:
        if a.cmd == "extract":
            cmd_extract(a)
        elif a.cmd == "assets":
            cmd_assets(a)
        elif a.cmd == "map":
            cmd_map(a)
        elif a.cmd == "layout":
            cmd_layout(a)
        elif a.cmd == "react":
            cmd_react(a)
        elif a.cmd == "build":
            if not a.project:
                sys.exit("build needs --project (the React project)")
            cmd_build(a)
        elif a.cmd == "install":
            cmd_install(a)
        elif a.cmd == "prune":
            cmd_prune(a)
        elif a.cmd == "verify":
            if not a.url and not a.shot:
                sys.exit("verify needs --url or --shot")
            cmd_verify(a)
        elif a.cmd == "bench":
            cmd_bench(a)
        elif a.cmd == "api":
            cmd_api(a)
        elif a.cmd == "verify-api":
            cmd_verify_api(a)
        elif a.cmd == "run":
            cmd_run(a)
    except (render.RenderError, llm.LLMError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
