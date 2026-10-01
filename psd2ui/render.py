"""Rendering backends + image/SVG writers.

Backends take visibility jobs ({"hide": [ids], "show": [ids], "transparent": bool}) and return the
full-canvas RGBA render of each job:
- photoshop: drives the installed Photoshop via osascript + render.jsx. Pixel-exact (layer effects,
  adjustment layers, smart objects, blend modes are rendered by Photoshop itself).
- psd-tools: headless fallback. Approximate: psd-tools does not render every effect (e.g. drop
  shadows) or adjustment exactly; results carry a warning.
"""

from __future__ import annotations

import glob
import json
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from . import psd as P

HERE = Path(__file__).resolve().parent


class RenderError(RuntimeError):
    pass


def photoshop_available() -> bool:
    return (platform.system() == "Darwin" and shutil.which("osascript") is not None
            and bool(glob.glob("/Applications/Adobe Photoshop*/Adobe Photoshop*.app")))


def pick_renderer(name: str) -> str:
    if name == "auto":
        return "photoshop" if photoshop_available() else "psd-tools"
    if name == "photoshop" and not photoshop_available():
        raise RenderError("--renderer photoshop: no Adobe Photoshop found in /Applications (macOS only)")
    return name


HANG_HINT = ("Photoshop is not responding. A dialog may be open in Photoshop (bring it to the front and answer it) "
             "or a previous script is still running. The PSD2UI_PS_TIMEOUT env var raises the limit (seconds).")


def _osascript(script: str, timeout: float) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RenderError(f"no answer from Photoshop within {timeout:.0f}s. {HANG_HINT}") from None


def ping_photoshop(timeout: float = 30) -> None:
    """Fail fast (instead of hanging for hours) when Photoshop is stuck on a dialog or busy."""
    r = _osascript('with timeout of 20 seconds\ntell application id "com.adobe.Photoshop" to do javascript "1"\nend timeout',
                   timeout)
    if r.returncode != 0:
        if "-1712" in r.stderr:
            raise RenderError(f"Photoshop did not answer a ping. {HANG_HINT}")
        raise RenderError(f"osascript failed: {r.stderr.strip()}\nIs this terminal allowed to control "
                          "Photoshop (System Settings > Privacy & Security > Automation)?")


def _photoshop(psd_path: Path, jobs: list[dict]) -> list[Image.Image | str]:
    ping_photoshop()
    limit = float(os.environ.get("PSD2UI_PS_TIMEOUT", 300 + 15 * len(jobs)))
    order = sorted(range(len(jobs)), key=lambda i: bool(jobs[i].get("transparent")))
    tmp = Path(tempfile.mkdtemp(prefix="psd2ui_"))
    config = {"psd": str(psd_path), "tmpDir": str(tmp),
              "jobs": [{"hide": jobs[i].get("hide", []), "show": jobs[i].get("show", []),
                        "transparent": bool(jobs[i].get("transparent"))} for i in order]}
    jsx = "var CONFIG = " + json.dumps(config, ensure_ascii=True) + ";\n" + (HERE / "render.jsx").read_text()
    jsx_path = tmp / "run.jsx"
    jsx_path.write_text(jsx, encoding="utf-8")
    script = (f'with timeout of {int(limit) + 30} seconds\n'
              f'tell application id "com.adobe.Photoshop" to do javascript file (POSIX file "{jsx_path}")\n'
              'end timeout')
    try:
        r = _osascript(script, limit)
        if r.returncode != 0:
            raise RenderError(f"osascript failed: {r.stderr.strip()}\nIs this terminal allowed to control "
                              "Photoshop (System Settings > Privacy & Security > Automation)?")
        out: list[Image.Image | str] = ["no result from Photoshop"] * len(jobs)
        for line in r.stdout.strip().splitlines():
            parts = line.split(" ", 2)
            if parts[0] == "fatal":
                raise RenderError(f"Photoshop: {line}")
            if parts[0] in ("ok", "fail") and len(parts) > 1:
                pos = int(parts[1])
                if parts[0] == "ok":
                    im = Image.open(tmp / f"j{pos:03d}.png")
                    im.load()
                    out[order[pos]] = im.convert("RGBA")
                else:
                    out[order[pos]] = parts[2] if len(parts) > 2 else "failed"
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _psdtools(psd, jobs: list[dict]) -> list[Image.Image | str]:
    out: list[Image.Image | str] = []
    for job in jobs:
        hide, show = set(job.get("hide", [])), set(job.get("show", []))

        def visible(layer, hide=hide, show=show):
            return (layer.visible or layer.layer_id in show) and layer.layer_id not in hide

        try:
            im = psd.composite(force=True, layer_filter=visible)
            out.append(im.convert("RGBA") if im is not None else "empty render")
        except Exception as e:  # psd-tools raises on some exotic layers
            out.append(f"psd-tools composite failed: {e}")
    return out


def render(renderer: str, psd_path: Path, psd, jobs: list[dict]) -> list[Image.Image | str]:
    if not jobs:
        return []
    return _photoshop(psd_path, jobs) if renderer == "photoshop" else _psdtools(psd, jobs)


def save_image(im: Image.Image, dest: Path, webp_quality: int = 90) -> list[str]:
    """Write RGBA image by extension (.png / .webp / .jpg). Returns warnings."""
    warnings = []
    dest.parent.mkdir(parents=True, exist_ok=True)
    ext = dest.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        if np.asarray(im.getchannel("A")).min() < 255:
            warnings.append("has transparent pixels, flattened onto black for JPEG")
        flat = Image.new("RGB", im.size, (0, 0, 0))
        flat.paste(im, mask=im.getchannel("A"))
        flat.save(dest, quality=92, optimize=True, progressive=True)
    elif ext == ".webp":
        im.save(dest, quality=webp_quality, method=6)
    else:
        im.save(dest, optimize=True)
    return warnings


def _pt(knot_xy, w, h, ox, oy):
    y, x = knot_xy
    return f"{x * w - ox:.2f} {y * h - oy:.2f}"


def shape_svg(layer, canvas_w: int, canvas_h: int) -> str | None:
    """SVG for a plain vector shape layer (solid fill and/or solid stroke, no layer effects)."""
    if layer.kind != "shape" or layer.has_effects() or layer.vector_mask is None:
        return None
    vm = layer.vector_mask
    paths = list(vm.paths)
    if not paths or any(getattr(sp, "operation", 1) not in (1, -1) for sp in paths):
        return None  # subtract/intersect path ops: leave to the raster export
    from psd_tools.constants import Tag
    fill = None
    stroke = getattr(layer, "stroke", None)
    fill_on = stroke.fill_enabled if stroke is not None else True
    if fill_on:
        soco = layer.tagged_blocks.get_data(Tag.SOLID_COLOR_SHEET_SETTING)
        if soco is None:
            return None  # gradient/pattern fill
        fill = P.rgb_hex(soco.get(b"Clr "))
    x0, y0, x1, y1 = layer.bbox
    d = []
    for sp in paths:
        knots = list(sp)
        if not knots:
            continue
        d.append("M " + _pt(knots[0].anchor, canvas_w, canvas_h, x0, y0))
        seq = knots[1:] + ([knots[0]] if sp.is_closed() else [])
        prev = knots[0]
        for k in seq:
            d.append("C " + ", ".join(_pt(p, canvas_w, canvas_h, x0, y0) for p in (prev.leaving, k.preceding, k.anchor)))
            prev = k
        if sp.is_closed():
            d.append("Z")
    attrs = [f'fill="{fill}"' if fill else 'fill="none"']
    if stroke is not None and stroke.enabled:
        content = stroke.content
        col = P.rgb_hex(content.get(b"Clr ")) if hasattr(content, "get") else None
        if col is None:
            return None
        attrs.append(f'stroke="{col}" stroke-width="{float(stroke.line_width):g}"')
    if layer.opacity < 255:
        attrs.append(f'opacity="{layer.opacity / 255:.3f}"')
    w, h = x1 - x0, y1 - y0
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            f'overflow="visible"><path fill-rule="nonzero" {" ".join(attrs)} d="{" ".join(d)}"/></svg>\n')
