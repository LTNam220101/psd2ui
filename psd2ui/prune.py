"""Remove the exported images the finished UI does not use.

`assets --project` installs every cut image; after the pages are built (and again after the API is wired) some are
left over: pieces that became CSS boxes, art merged into a bigger image, states nobody renders. Candidates are only
files this tool put there: the install ledger of a design dir (`--out`) and/or files of an event prefix
(`--prefix`, for Figma assets downloaded into public/images). A project's own image is never touched.

An image is used when its file name appears in src/, index.html or public/**/*.{css,html}; when a dynamic reference
(`/images/item_${id}.png`, `'/images/item_' + id`) can produce it; or, when some file imports Base.module.scss,
when its Base class (the name before `__` / `--`) is referenced.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif")
SRC_EXT = (".ts", ".tsx", ".js", ".jsx", ".scss", ".css", ".html", ".json", ".md")
BASE_EXT = (".png", ".jpg", ".jpeg", ".gif")
_EXT = r"(?:png|jpe?g|gif|webp|svg|avif)"


def _texts(project: Path) -> tuple[str, bool]:
    """-> (text of every file that may name an image, Base.module.scss excluded; whether a file imports Base)."""
    chunks, uses_base = [], False
    files = [p for p in (project / "src").rglob("*") if p.is_file() and p.suffix in SRC_EXT]
    files += [p for p in [project / "index.html"] if p.is_file()]
    files += [p for p in (project / "public").rglob("*") if p.is_file() and p.suffix in (".css", ".html")
              and "images" not in p.relative_to(project / "public").parts[:1]]
    for p in files:
        if p.name == "Base.module.scss":
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        uses_base = uses_base or "Base.module" in t
        chunks.append(t)
    return "\n".join(chunks), uses_base


def dynamic_patterns(text: str) -> list[re.Pattern]:
    """Name patterns of template / concatenated image paths: `item_${id}.png`, `'/images/item_' + id + '.png'`."""
    pats = []
    for m in re.finditer(r"[\w./-]*(?:\$\{[^}]*\}[\w.-]*)+", text):
        tok = m.group(0)
        if "images/" not in tok and not re.search(rf"\.{_EXT}$", tok):
            continue
        base = tok.rsplit("/", 1)[-1]
        rx = "".join(".*" if part.startswith("${") else re.escape(part)
                     for part in re.split(r"(\$\{[^}]*\})", base) if part)
        pats.append(re.compile(rf"^{rx}$"))
    for m in re.finditer(rf"""images/([\w.-]*)['"`]\s*\+""", text):
        pats.append(re.compile(rf"^{re.escape(m.group(1))}.*$"))
    return pats


def base_class(name: str) -> str:
    """The class tools/style generates for a file: the part before the first `__` / `--`, without the extension."""
    return re.sub(r"\.(png|jpe?g|gif)$", "", re.split(r"__|--", name)[0])


def _base_class_used(text: str, cls: str) -> bool:
    """`import X from '…/Base.module.scss'` then `X.cls` / `X['cls']`, or `composes: cls from '…Base.module.scss'`."""
    c = re.escape(cls)
    for local in re.findall(r"import\s+(\w+)\s+from\s+['\"][^'\"]*Base\.module(?:\.scss)?['\"]", text):
        if re.search(rf"""\b{local}(?:\.{c}(?![\w-])|\[['"`]{c}['"`]\])""", text):
            return True
    return bool(re.search(rf"composes:[^;\n]*\b{c}\b[^;\n]*Base\.module", text))


def find_unused(project: Path, candidates: list[str]) -> tuple[list[str], list[str]]:
    """-> (unused names, notes). `candidates` are file names in public/images."""
    text, uses_base = _texts(project)
    pats = dynamic_patterns(text)
    notes = [f"dynamic image reference keeps names matching {p.pattern}" for p in pats]
    unused = []
    for n in candidates:
        if re.search(rf"(?<![\w.-]){re.escape(n)}(?![\w-])", text) or any(p.match(n) for p in pats):
            continue
        if uses_base and n.lower().endswith(BASE_EXT) and _base_class_used(text, base_class(n)):
            continue
        unused.append(n)
    return unused, notes


def pruned_file(out: Path) -> Path:
    return out / ".cache" / "pruned.json"


def load_pruned(out: Path, project: Path) -> set[str]:
    f = pruned_file(out)
    return set(json.loads(f.read_text(encoding="utf-8")).get(str(project.resolve()), [])) if f.exists() else set()


def save_pruned(out: Path, project: Path, names: set[str]) -> None:
    f = pruned_file(out)
    all_ = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    if names:
        all_[str(project.resolve())] = sorted(names)
    else:
        all_.pop(str(project.resolve()), None)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(all_, indent=1), encoding="utf-8")


def candidates(project: Path, out: Path | None, prefix: str | None) -> list[str]:
    """Images this tool installed: ledger of `out` and/or public/images files starting with `prefix`."""
    img = project / "public" / "images"
    names: set[str] = set()
    if out is not None:
        lf = out / ".cache" / "installed.json"
        if lf.exists():
            names |= set(json.loads(lf.read_text(encoding="utf-8")).get(str(project.resolve()), {}))
    if prefix:
        names |= {p.name for p in img.glob(prefix + "*") if p.is_file() and p.suffix.lower() in IMG_EXT}
    return sorted(n for n in names if (img / n).is_file())
