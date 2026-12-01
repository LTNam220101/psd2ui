"""Benchmark + regression harness for the PSD -> assets stages (no LLM, no browser).

For every PSD: extract + assets with timings, then a *reconstruction check* of the cut: the exported
images are pasted back at their manifest boxes in z order and compared with the Photoshop reference.
Text and SVGs are masked (they are rebuilt in HTML), so the number measures how faithful the cut itself is:
missing/misplaced/wrongly-blended assets show up as mismatch. CSS boxes / CSS backgrounds paste the render they were
checked against at cut time (`ref`, Chromium drew the CSS like it); an unchecked box is masked.

  psd2ui bench A.psd B.psd … [--out bench/out] [--save-baseline bench/baseline.json]
  psd2ui bench … --baseline bench/baseline.json     # exits 1 on regression
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import numpy as np
from PIL import Image

from . import extract, plan, render
from . import psd as P

THRESHOLD = 40          # per-pixel max channel diff counted as mismatch
RECON_TOLERANCE = 0.5   # percentage points of extra mismatch tolerated vs baseline
SLOWDOWN_WARN = 1.5


def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n.get("children", []))


def reconstruct(manifest: dict, out: Path) -> dict:
    """Paste assets back and diff against the reference. Returns mismatch % over unmasked pixels + coverage."""
    w, h = manifest["size"]
    ref = Image.open(manifest["reference"]).convert("RGB")
    if ref.size != (w, h):
        ref = ref.resize((w, h))
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 255))
    nodes = list(_walk(manifest["tree"]))
    mask = np.zeros((h, w), bool)
    for n in nodes:
        if (n["type"] in ("text", "svg") or (n["type"] == "box" and not n.get("ref"))) and n.get("box"):
            x, y, bw, bh = (int(round(v)) for v in n["box"])
            pad = 12
            if n["type"] == "text":
                pad = int(12 + float(n["css"]["font-size"].rstrip("px")) * 0.2)
            mask[max(0, y - pad):min(h, y + bh + pad), max(0, x - pad):min(w, x + bw + pad)] = True
    missing = 0
    for n in sorted((n for n in nodes if n["type"] in ("image", "background", "box")), key=lambda n: n["z"]):
        if n.get("error") or not n.get("box") or (n["type"] == "box" and not n.get("ref")):
            continue
        f = out / (n["ref"] if n.get("ref") else n["file"])
        if not f.exists():
            missing += 1
            continue
        im = Image.open(f).convert("RGBA")
        x, y = (n["ref_box"] if n.get("ref") else n["box"])[:2]
        canvas.alpha_composite(im, (max(0, x), max(0, y)), (max(0, -x), max(0, -y)))
    diff = np.abs(np.asarray(canvas.convert("RGB"), np.int16) - np.asarray(ref, np.int16)).max(axis=2) > THRESHOLD
    keep = ~mask
    return {"mismatch_pct": round(float(diff[keep].mean() * 100), 2) if keep.any() else 0.0,
            "masked_pct": round(float(mask.mean() * 100), 1), "missing_files": missing}


def unit_stats(out: Path, units: list[dict]) -> dict:
    s = {"units": len(units), "images": 0, "svgs": 0, "boxes": 0, "texts": 0, "errors": 0, "warnings": 0,
         "hidden_skipped": 0, "states": 0, "fonts": set()}
    recon = []
    for u in units:
        s["states"] += 1 if u["kind"] == "state" else 0
        s["hidden_skipped"] += len(u.get("hidden_skipped", []))
        for n in _walk(u["tree"]):
            t = n["type"]
            s["images"] += t in ("image", "background")
            s["svgs"] += t == "svg"
            s["boxes"] += t == "box"
            s["texts"] += t == "text"
            s["errors"] += bool(n.get("error"))
            s["warnings"] += len(n.get("warnings", []))
            if t == "text":
                s["fonts"].add(n["font_postscript"])
        try:
            r = reconstruct(u, out)
        except Exception as e:  # keep benchmarking the other units
            r = {"mismatch_pct": None, "error": str(e)}
        r["unit"] = u["unit"]
        recon.append(r)
    vals = [r["mismatch_pct"] for r in recon if r["mismatch_pct"] is not None]
    s["fonts"] = sorted(s["fonts"])
    s["recon"] = recon
    s["recon_mean"] = round(sum(vals) / len(vals), 2) if vals else None
    s["recon_max"] = max(vals) if vals else None
    return s


def _progress(msg: str) -> None:
    """Bench output stays one line per PSD, except long Photoshop runs, which report progress."""
    if msg.lstrip().startswith("photoshop:"):
        print("   " + msg.strip(), flush=True)


def run_one(psd_path: Path, out_root: Path, renderer: str, fmt: str = "png", warm: bool = False) -> dict:
    out = out_root / P.slugify(psd_path.stem)
    if not warm:  # cold run: timings must not come from the render cache
        shutil.rmtree(out / ".cache", ignore_errors=True)
    row: dict = {"psd": psd_path.name, "size_mb": round(psd_path.stat().st_size / 1e6), "renderer": renderer}
    t = time.time()
    try:
        psd = P.open_psd(psd_path)
        row["canvas"] = [psd.width, psd.height]
        row["layers"] = sum(1 for _ in psd.descendants())
        row["t_open"] = round(time.time() - t, 1)
        t = time.time()
        spec = extract.run(psd_path, psd, out, renderer, None, _progress)
        row["t_extract"] = round(time.time() - t, 1)
        t = time.time()
        units = plan.run(psd_path, psd, spec, out, renderer, fmt, "", _progress)
        row["t_assets"] = round(time.time() - t, 1)
        row["render_jobs"] = sum(u.get("jobs_count", 0) for u in units)
        row.update(unit_stats(out, units))
    except (render.RenderError, Exception) as e:  # one bad PSD must not stop the batch
        row["failed"] = f"{type(e).__name__}: {e}"
    row["t_total"] = round(sum(row.get(k, 0) for k in ("t_open", "t_extract", "t_assets")), 1)
    return row


def run(psds: list[Path], out_root: Path, renderer: str, log=print, warm: bool = False) -> list[dict]:
    """Benchmark every PSD; rewrites <out>/bench.json after each one so a crash or hang keeps earlier results."""
    rows: list[dict] = []
    for i, p in enumerate(psds, 1):
        log(f"[{i}/{len(psds)}] {p.name} ({p.stat().st_size / 1e6:.0f} MB)")
        r = run_one(p, out_root, renderer, warm=warm)
        rows.append(r)
        save(rows, out_root / "bench.json")
        if "failed" in r:
            log(f"    FAILED: {r['failed']}")
        else:
            log(f"    {r['t_total']}s  units {r['units']}  img {r['images']} txt {r['texts']}  "
                f"err {r['errors']}  recon {r['recon_mean']}% (max {r['recon_max']}%)")
    return rows


def table(rows: list[dict]) -> str:
    lines = ["| PSD | MB | layers | units | img | svg | box | text | err | warn | jobs | open | extract | assets | recon mean/max % |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if "failed" in r:
            lines.append(f"| {r['psd']} | {r['size_mb']} | FAILED: {r['failed'][:80]} |" + " |" * 12)
            continue
        lines.append(f"| {r['psd']} | {r['size_mb']} | {r['layers']} | {r['units']} | {r['images']} | {r['svgs']} | "
                     f"{r['boxes']} | {r['texts']} | {r['errors']} | {r['warnings']} | {r['render_jobs']} | "
                     f"{r['t_open']}s | {r['t_extract']}s | {r['t_assets']}s | {r['recon_mean']} / {r['recon_max']} |")
    return "\n".join(lines)


def compare(rows: list[dict], baseline: list[dict]) -> tuple[list[str], list[str]]:
    """-> (regressions, notes). Keyed by PSD file name."""
    base = {b["psd"]: b for b in baseline}
    bad, notes = [], []
    for r in rows:
        b = base.get(r["psd"])
        if b is None:
            notes.append(f"{r['psd']}: not in baseline")
            continue
        if "failed" in r:
            if "failed" not in b:
                bad.append(f"{r['psd']}: now fails: {r['failed']}")
            continue
        if "failed" in b:
            notes.append(f"{r['psd']}: was failing in baseline, now ok")
            continue
        if r["errors"] > b["errors"]:
            bad.append(f"{r['psd']}: render errors {b['errors']} -> {r['errors']}")
        if r["recon_mean"] is not None and b["recon_mean"] is not None and r["recon_mean"] > b["recon_mean"] + RECON_TOLERANCE:
            bad.append(f"{r['psd']}: reconstruction mismatch {b['recon_mean']}% -> {r['recon_mean']}%")
        if r["renderer"] != b["renderer"]:
            notes.append(f"{r['psd']}: renderer {b['renderer']} -> {r['renderer']} (numbers not comparable)")
        for k in ("units", "images", "texts"):
            if r[k] != b[k]:
                notes.append(f"{r['psd']}: {k} {b[k]} -> {r[k]}")
        if b["t_total"] > 5 and r["t_total"] > b["t_total"] * SLOWDOWN_WARN:
            notes.append(f"{r['psd']}: slower {b['t_total']}s -> {r['t_total']}s")
    return bad, notes


def save(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
