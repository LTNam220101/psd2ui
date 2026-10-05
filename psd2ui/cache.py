"""Content-addressed cache for render jobs.

A job's key covers everything that decides its pixels: the PSD file (size + mtime), the job itself (visibility
changes, crop, artboard, transparency, composed locally or by the renderer), the renderer and the renderer script.
Re-running `assets` after a `split` or a rule change only sends the new/changed jobs to Photoshop.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent


def psd_fingerprint(psd_path: Path) -> str:
    st = psd_path.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def _script_version() -> str:
    return hashlib.sha1((HERE / "render.jsx").read_bytes() + (HERE / "render.py").read_bytes()).hexdigest()[:12]


class RenderCache:
    def __init__(self, root: Path, psd_path: Path, renderer: str):
        self.dir = root / ".cache" / "render"
        self.base = f"{psd_fingerprint(psd_path)}|{renderer}|{_script_version()}"
        self.hits = 0

    def key(self, job: dict) -> str:
        spec = {k: job.get(k) for k in ("hide", "show", "transparent", "crop", "screen", "local")}
        raw = self.base + "|" + json.dumps(spec, sort_keys=True)
        return hashlib.sha1(raw.encode()).hexdigest()

    def get(self, job: dict) -> Image.Image | None:
        f = self.dir / f"{self.key(job)}.png"
        if not f.exists():
            return None
        im = Image.open(f)
        im.load()
        self.hits += 1
        return im.convert("RGBA")

    def put(self, job: dict, im: Image.Image) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / f".{self.key(job)}.tmp.png"
        im.save(tmp, compress_level=1)
        tmp.replace(self.dir / f"{self.key(job)}.png")


def cached_render(render_fn, cache: RenderCache, jobs: list[dict]):
    """Yields (index, image | error) like render.render, serving cached jobs first and rendering only the rest."""
    todo = []
    for i, j in enumerate(jobs):
        im = cache.get(j)
        if im is None:
            todo.append(i)
        else:
            yield i, im
    if not todo:
        return
    for k, im in render_fn([jobs[i] for i in todo]):
        i = todo[k]
        if not isinstance(im, str):
            cache.put(jobs[i], im)
        yield i, im
