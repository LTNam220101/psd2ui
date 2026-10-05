"""Rendering backends + image/SVG writers.

Backends take visibility jobs ({"hide": [ids], "show": [ids], "transparent": bool, "crop": rect}) and yield the
RGBA render of each job's crop rect (whole canvas without crop), one at a time:
- photoshop: drives the installed Photoshop via osascript + render.jsx. Pixel-exact (layer effects,
  adjustment layers, smart objects, blend modes are rendered by Photoshop itself).
- psd-tools: headless fallback. Approximate: psd-tools does not render every effect (e.g. drop
  shadows) or adjustment exactly; results carry a warning.
- local: jobs marked "local" by `mark_local` show only plain raster layers (normal blend, no effects, clipping,
  adjustments, blend-if, smart filters...). Their pixels are stored in the PSD as-is, so composing them here gives
  Photoshop's render without a Photoshop round trip.
"""

from __future__ import annotations

import glob
import json
import os
import platform
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import numpy as np
from PIL import Image
from psd_tools.constants import BlendMode, Tag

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
             "or a previous script is still running. PSD2UI_PS_STALL (seconds without progress, default 300) "
             "raises the limit.")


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


def _photoshop(psd_path: Path, jobs: list[dict], log) -> Iterator[tuple[int, Image.Image | str]]:
    """Yields (job index, RGBA image of the job's crop rect | error). One Photoshop script for all jobs; progress is
    the PNGs appearing in the temp dir, and a run with no new PNG for PSD2UI_PS_STALL seconds counts as hung."""
    ping_photoshop()
    stall = float(os.environ.get("PSD2UI_PS_STALL", 300))
    # grouped by artboard (one cropped sub-document each; whole-canvas jobs last), transparent jobs last per group
    order = sorted(range(len(jobs)), key=lambda i: (jobs[i].get("screen") is None, jobs[i].get("screen") or 0,
                                                    bool(jobs[i].get("transparent"))))
    tmp = Path(tempfile.mkdtemp(prefix="psd2ui_"))
    config = {"psd": str(psd_path), "tmpDir": str(tmp),
              "jobs": [{"hide": jobs[i].get("hide", []), "show": jobs[i].get("show", []),
                        "transparent": bool(jobs[i].get("transparent")), "screen": jobs[i].get("screen"),
                        "crop": jobs[i].get("crop")} for i in order]}
    jsx = "var CONFIG = " + json.dumps(config, ensure_ascii=True) + ";\n" + (HERE / "render.jsx").read_text()
    jsx_path = tmp / "run.jsx"
    jsx_path.write_text(jsx, encoding="utf-8")
    script = ('with timeout of 86400 seconds\n'
              f'tell application id "com.adobe.Photoshop" to do javascript file (POSIX file "{jsx_path}")\n'
              'end timeout')
    try:
        proc = subprocess.Popen(["osascript", "-e", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        done, last, t0, step = 0, time.time(), time.time(), 0
        while proc.poll() is None:
            time.sleep(2)
            n = sum(1 for _ in tmp.glob("j*.png"))
            if n != done:
                done, last = n, time.time()
                if len(jobs) > 20 and done * 10 // len(jobs) > step:  # one line per 10 %
                    step = done * 10 // len(jobs)
                    log(f"  photoshop: {done}/{len(jobs)} rendered ({time.time() - t0:.0f}s)")
            elif time.time() - last > stall:
                proc.kill()
                raise RenderError(f"Photoshop made no progress for {stall:.0f}s ({done}/{len(jobs)} jobs done). "
                                  f"{HANG_HINT} Photoshop may still be running the script: wait or restart it.")
        stdout, stderr = proc.communicate()
        if proc.returncode != 0:
            raise RenderError(f"osascript failed: {stderr.strip()}\nIs this terminal allowed to control "
                              "Photoshop (System Settings > Privacy & Security > Automation)?")
        status: dict[int, str | None] = {}
        for line in stdout.strip().splitlines():
            parts = line.split(" ", 2)
            if parts[0] == "fatal":
                raise RenderError(f"Photoshop: {line}")
            if parts[0] in ("ok", "fail") and len(parts) > 1:
                status[int(parts[1])] = None if parts[0] == "ok" else (parts[2] if len(parts) > 2 else "failed")
        for pos, i in enumerate(order):  # read one file at a time: memory stays at one image
            err = status.get(pos, "no result from Photoshop")
            if err is not None:
                yield i, err
                continue
            im = Image.open(tmp / f"j{pos:04d}.png")
            im.load()
            yield i, im.convert("RGBA")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _psdtools(psd, jobs: list[dict]) -> Iterator[tuple[int, Image.Image | str]]:
    for i, job in enumerate(jobs):
        hide, show = set(job.get("hide", [])), set(job.get("show", []))

        def visible(layer, hide=hide, show=show):
            return (layer.visible or layer.layer_id in show) and layer.layer_id not in hide

        try:
            vp = tuple(job["crop"]) if job.get("crop") else None
            im = psd.composite(viewport=vp, force=True, layer_filter=visible)
            yield i, (im.convert("RGBA") if im is not None else "empty render")
        except Exception as e:  # psd-tools raises on some exotic layers
            yield i, f"psd-tools composite failed: {e}"


LOCAL_KINDS = {"pixel", "smartobject", "shape"}


def _plain(l) -> bool:
    """Nothing on the layer changes how its stored pixels reach the canvas, other than opacity, fill and a pixel
    mask (applied by `_local`). Hidden dependencies (blend-if ranges, knockout, channel restrictions, vector masks,
    smart filters, linked smart objects) all disqualify, even when Photoshop would render them as a no-op. Shape
    layers store their rendered fill + stroke, so their own vector mask is already in the pixels; but a live-shape
    stroke ignores Fill opacity (measured: alpha 238 vs 215 at fill 230), so they need fill 100%."""
    if l.clipping or l.has_effects() or (l.has_vector_mask() and l.kind != "shape"):
        return False
    br = l._record.blending_ranges  # blend-if sliders; default (0, 65535) = black 0-0, white 255-255
    ranges = [*br.composite_ranges, *(r for c in br.channel_ranges for r in c)] if br is not None else []
    if any(r != (0, 65535) for r in ranges):
        return False
    tb = l.tagged_blocks
    if tb.get_data(Tag.KNOCKOUT_SETTING) or tb.get_data(Tag.CHANNEL_BLENDING_RESTRICTIONS_SETTING):
        return False
    if l.has_mask() and not l.mask.disabled and (l.mask.parameters or l.mask.has_real()):
        return False  # density / feather / combined vector mask
    if l.is_group():
        return (l.blend_mode in (BlendMode.PASS_THROUGH, BlendMode.NORMAL) and l.opacity == 255
                and not (l.has_mask() and not l.mask.disabled))
    if l.kind not in LOCAL_KINDS or l.blend_mode != BlendMode.NORMAL:
        return False
    if l.kind == "smartobject":
        so = l.smart_object
        return so.kind == "data" and b"filterFX" not in so._config.data
    return l.kind != "shape" or l.fill_opacity == 255


def local_layers(psd, job: dict) -> list | None:
    """The layers a job renders, bottom -> top, when all of them can be composed exactly without Photoshop; else
    None. Walks the document with the job's visibility (show, then hide, like render.jsx), so whatever the job keeps
    (clipped layers, adjustments above, ancestors' blending) is checked, not assumed."""
    if not job.get("transparent") or psd.color_mode != 3 or psd.depth != 8:
        return None  # opaque jobs show the artboard colour; other modes are converted by Photoshop
    hide, show = set(job.get("hide", [])), set(job.get("show", []))
    out: list = []

    def walk(container) -> bool:
        for l in container:
            if not ((l.visible or l.layer_id in show) and l.layer_id not in hide):
                continue
            if not _plain(l) or (l.is_group() and not walk(l)):
                return False
            if not l.is_group():
                out.append(l)
        return True
    return out if walk(psd) else None


def _local(psd, job: dict) -> Image.Image | str:
    """Compose the job's plain layers over transparency: stored pixels (no ICC conversion, like Photoshop's PNG),
    alpha x pixel mask x opacity x fill, normal blend."""
    layers = local_layers(psd, job)
    if layers is None:
        return "job is not composable locally"
    x0, y0, x1, y1 = job["crop"] or (0, 0, psd.width, psd.height)
    canvas = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
    for l in layers:
        im = l.topil(apply_icc=False) if l.has_pixels() else None
        if im is None or l.left >= x1 or l.top >= y1 or l.right <= x0 or l.bottom <= y0:
            continue
        a = np.asarray(im.convert("RGBA")).copy()
        k = np.full(a.shape[:2], l.opacity * l.fill_opacity / 255 ** 2)
        if l.has_mask() and not l.mask.disabled:
            m = l.mask.topil(real=False, layer_sized=True, apply_icc=False)
            k = k * (np.asarray(m, dtype=np.float64) / 255 if m is not None else l.mask.background_color / 255)
        a[..., 3] = np.rint(a[..., 3] * k).astype(np.uint8)
        src = Image.fromarray(a, "RGBA")
        # clip to the canvas: alpha_composite takes no negative destinations
        cx, cy = max(x0, l.left), max(y0, l.top)
        src = src.crop((cx - l.left, cy - l.top, min(x1, l.right) - l.left, min(y1, l.bottom) - l.top))
        canvas.alpha_composite(src, (cx - x0, cy - y0))
    return canvas


def mark_local(renderer: str, psd, jobs: list[dict]) -> int:
    """Flag Photoshop jobs that `_local` reproduces exactly (job["local"] = True, part of the cache key); returns how
    many. PSD2UI_NO_BYPASS=1 sends every job to Photoshop."""
    if renderer != "photoshop" or os.environ.get("PSD2UI_NO_BYPASS"):
        return 0
    for j in jobs:
        if local_layers(psd, j) is not None:
            j["local"] = True
    return sum(1 for j in jobs if j.get("local"))


def render(renderer: str, psd_path: Path, psd, jobs: list[dict], log=lambda m: None
           ) -> Iterator[tuple[int, Image.Image | str]]:
    """Render visibility jobs; yields (job index, image | error message), not necessarily in job order.
    job = {"hide": [ids], "show": [ids], "transparent": bool, "crop": [x0, y0, x1, y1] | None, "local": bool}; the
    image covers the crop rect (whole canvas without crop). "local" jobs are composed here, the rest by the backend."""
    rest = []
    for i, j in enumerate(jobs):
        if j.get("local"):
            yield i, _local(psd, j)
        else:
            rest.append(i)
    if not rest:
        return
    sub = [jobs[i] for i in rest]
    backend = _photoshop(psd_path, sub, log) if renderer == "photoshop" else _psdtools(psd, sub)
    for k, im in backend:
        yield rest[k], im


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
        width = float(stroke.line_width)
        attrs.append(f'stroke="{col}" stroke-width="{width:g}"')
        # Photoshop dash lengths and offset are multiples of the stroke width.
        dash = [float(v) * width for v in (stroke.line_dash_set or [])]
        if dash:
            attrs.append(f'stroke-dasharray="{" ".join(f"{v:g}" for v in dash)}"')
            if stroke.line_dash_offset:
                attrs.append(f'stroke-dashoffset="{float(stroke.line_dash_offset) * width:g}"')
        if stroke.line_cap_type in ("round", "square"):
            attrs.append(f'stroke-linecap="{stroke.line_cap_type}"')
    if layer.opacity < 255:
        attrs.append(f'opacity="{layer.opacity / 255:.3f}"')
    w, h = x1 - x0, y1 - y0
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            f'overflow="visible"><path fill-rule="nonzero" {" ".join(attrs)} d="{" ".join(d)}"/></svg>\n')
