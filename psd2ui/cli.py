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
  psd2ui verify  --ref PNG --url URL           diff any page (e.g. the running React app) against a reference
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

from . import compare, extract, fonts, layout, llm, plan, popup, react, render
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
    return plan.run(psd_path, psd, spec, out, renderer, a.format, a.prefix, log)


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
    project = Path(a.project).expanduser() if getattr(a, "project", None) else None
    res = [layout.run_unit(out, u, mode, table, model=a.model, refine=a.refine, max_tokens=a.max_tokens,
                           requirement=req_text, with_motion=not a.no_motion,
                           record=getattr(a, "motion", False), project=project,
                           draft=not getattr(a, "no_draft", False), log=log)
           for u in units_in(out, a.unit)]
    if mode == "agent":
        log("next: for each unit write layout/llm/round_0.md from its TASK.md, then "
            f"`psd2ui layout {out} --check --unit <unit>`")
    return res


def cmd_react(a) -> list[Path]:
    """Screens/tabs/pages -> react/pages/<Component>/ (CSS module). Popups follow the project conventions:
    modal -> react/modals/Modal<Name>.tsx (<Modal>), alert -> react/alerts/<unit>.md (showSuccess/showError/
    showConfirm call); their styles -> react/modal_scss/<unit>.scss, merged into src/styles/base/_modal.scss."""
    out = Path(a.out)
    names = dict(n.split("=", 1) for n in (a.name or []))
    mp = M.load(out)
    rdir = out / "react"
    written = []
    shared_bg = event_background(out, mp)
    header_done = False
    for u in units_in(out, a.unit):
        ldir = out / u / "layout"
        if not (ldir / "layout.html").exists():
            log(f"[{u}] no layout yet, skipped (run `psd2ui layout`)")
            continue
        w, h = json.loads((out / u / "manifest.json").read_text(encoding="utf-8"))["size"]
        html = (ldir / "layout.html").read_text(encoding="utf-8")
        css = (ldir / "layout.css").read_text(encoding="utf-8")
        comp = component_name(u, names, mp)
        pop = popup.info(u, mp)
        try:
            if pop and pop[0] == "modal":
                comp = comp if comp.startswith("Modal") else f"Modal{comp}"
                tsx, block = react.convert_modal(html, css, comp, u, stage_w=w, stage_h=h)
                f = rdir / "modals" / f"{comp}.tsx"
            elif pop:
                call, block = react.convert_alert(html, css, u, pop[2], stage_w=w, stage_h=h)
                trigger = mp.get("units", {}).get(u, {}).get("trigger", "")
                tsx = (f"# {u} (alert, {pop[2]})\n\nCall where it is triggered" + (f" ({trigger})" if trigger else "")
                       + ":\n\n```ts\n" + call + "```\n")
                f = rdir / "alerts" / f"{u}.md"
            else:
                manifest = json.loads((out / u / "manifest.json").read_text(encoding="utf-8"))
                bg = next((n for n in manifest["tree"] if n["type"] == "background" and not n.get("error")), None)
                stage_bg = "transparent" if bg and shared_bg and same_image(out / bg["file"], out / shared_bg) else None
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
        s = rdir / "modal_scss" / f"{u}.scss"
        s.parent.mkdir(parents=True, exist_ok=True)
        s.write_text(block, encoding="utf-8")
        written.append(f)
        log(f"[{u}] {pop[0]} -> {f}, styles -> {s} (for src/styles/base/_modal.scss)")
    if shared_bg:
        blk = rdir / "base_scss" / "background.scss"
        blk.parent.mkdir(parents=True, exist_ok=True)
        url = f"/images/{Path(shared_bg).name}"
        # stage: exact (content is aligned to it); body: the same image covering the bands a non-16:9 screen
        # leaves around the stage. mapping "background": "fit" keeps it inside 1920x1080 (special backgrounds).
        cover = (f"body {{\n  background: url({url}) center / cover no-repeat;\n}}\n"
                 if mp.get("background", "cover") == "cover" else "")
        blk.write_text("// psd2ui:background begin — generated, re-run `psd2ui install` to update\n" + cover
                       + f"#main-body {{\n  background-image: url({url});\n  background-size: 100% 100%;\n}}\n"
                       "// psd2ui:background end\n", encoding="utf-8")
        log(f"event background {Path(shared_bg).name} -> {blk} (for src/styles/base/_base.scss)")
    return written


def event_background(out: Path, mp: dict) -> str | None:
    """Background file of the main screen (role screen, else the first page unit): the site background."""
    pages = [u for u in units_in(out, None) if not popup.info(u, mp)]
    roles = {u: mp.get("units", {}).get(u, {}).get("role") for u in pages}
    for u in sorted(pages, key=lambda u: roles[u] != "screen"):
        tree = json.loads((out / u / "manifest.json").read_text(encoding="utf-8"))["tree"]
        bg = next((n for n in tree if n["type"] == "background" and not n.get("error")), None)
        if bg:
            return bg["file"]
    return None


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


def cmd_install(a) -> None:
    out, project = Path(a.out), Path(a.project).expanduser()
    if not (project / "package.json").exists():
        sys.exit(f"{project} does not look like a project (no package.json)")
    rdir = out / "react"
    img_dir = project / "public" / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    skipped = []
    for f in sorted((out / "assets").glob("*")):
        dest = img_dir / f.name
        if dest.exists() and not a.force:
            skipped.append(f.name)
            continue
        shutil.copy2(f, dest)
    log(f"installed assets -> {img_dir}")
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
    for f in sorted((rdir / "modals").glob("*.tsx")) if (rdir / "modals").exists() else []:
        dest = project / "src" / "components" / "Modal" / f.name
        if dest.exists() and not a.force:
            skipped.append(f"src/components/Modal/{f.name}")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dest)
        log(f"installed modal {dest}  (add its `modal…Status` flag to src/store/index.ts and render it once, "
            "e.g. in MainLayout, like ModalRules)")
    modal_scss = project / "src" / "styles" / "base" / "_modal.scss"
    for f in sorted((rdir / "modal_scss").glob("*.scss")) if (rdir / "modal_scss").exists() else []:
        how = popup.install_block(modal_scss, f.read_text(encoding="utf-8"), f.stem)
        log(f"{how} psd2ui:{f.stem} block in {modal_scss}")
    for f in sorted((rdir / "alerts").glob("*.md")) if (rdir / "alerts").exists() else []:
        log(f"alert {f.stem}: paste the call from {f} where it is triggered")
    if skipped:
        log(f"kept existing (use --force to overwrite): {', '.join(skipped)}")
    log("next: add page routes in src/App.tsx, run `bun run generate-css`, then "
        "`psd2ui verify --ref <out>/<unit>/reference.png --url http://localhost:5173/<route> --spec <out>/spec.json`")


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
                cover=not a.background_fit, log=log)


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
    p = sub.add_parser("react", help="layout -> React TSX + SCSS module (px2res)")
    p.add_argument("out")
    p.add_argument("--unit", action="append")
    p.add_argument("--name", action="append", help="unit=ComponentName (default: mapping.json, else from the unit)")
    p = sub.add_parser("install", help="copy assets/components into a React project")
    p.add_argument("out")
    p.add_argument("--project", required=True)
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("verify", help="diff a page against a reference")
    p.add_argument("--ref", required=True)
    p.add_argument("--url")
    p.add_argument("--shot", help="existing screenshot instead of a browser capture")
    p.add_argument("--spec", help="spec.json: text/layer checks for a real page")
    p.add_argument("--manifest", help="unit manifest.json: text/element checks")
    p.add_argument("--project", help="with --manifest: compare font families as resolved from the project")
    p.add_argument("--selector", help="stage element (default #main-body, .stage, else viewport)")
    p.add_argument("--click", action="append", help="click selector before capture (repeatable)")
    p.add_argument("--wait", type=int, default=800)
    p.add_argument("--animations", choices=["freeze", "keep"], default="freeze")
    p.add_argument("--threshold", type=int, default=40)
    p.add_argument("--tol", type=float, default=4.0)
    p.add_argument("--viewports", help="also check these screen sizes: 'default' (1366x768, 2560x1080, 2340x1080, "
                   "1024x768) or a list like 1366x768,2560x1080 (needs --url)")
    p.add_argument("--background-fit", action="store_true",
                   help="the event background stays inside the stage: flat bands around it are not an issue")
    p.add_argument("--out")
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
        elif a.cmd == "install":
            cmd_install(a)
        elif a.cmd == "verify":
            if not a.url and not a.shot:
                sys.exit("verify needs --url or --shot")
            cmd_verify(a)
        elif a.cmd == "bench":
            cmd_bench(a)
        elif a.cmd == "run":
            cmd_run(a)
    except (render.RenderError, llm.LLMError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
