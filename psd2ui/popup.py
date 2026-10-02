"""Popups follow the project's own building blocks instead of becoming pages:

  role "modal" (content popup: rules, history, missions…)  -> src/components/Modal/Modal<Name>.tsx using the
      project's <Modal> (react-modal), opened through a store flag
  role "alert" (notification: success / error / confirm)   -> a call of showSuccess / showError / showConfirm
      from src/lib/alert.ts (sweetalert2), no component
  Both are styled in src/styles/base/_modal.scss (a managed `// psd2ui:<unit>` block written by `install`).

The layout stage reproduces the exact DOM those components render, so the preview (with the project's compiled
_modal.scss and sweetalert2.css loaded underneath) matches what the app will show.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

MODAL_SKELETON = """<div class="stage">
  <div class="ReactModal__Overlay">
    <div class="ReactModal__Content swing-in-top-fwd modal-{slug}">  <!-- swing-in-top-fwd: Modal's enter animation -->
      <div class="modal-description"><div class="modal-title" data-psd="…">TITLE</div></div>
      <div class="modal-content">            <!-- add data-scroll when the body scrolls -->
        … popup body (your markup, classes prefixed modal-{slug}__) …
      </div>
      <div class="modal-button">             <!-- only if the design has bottom buttons -->
        <button class="modal-button-confirm">…</button><button class="modal-button-cancel">…</button>
      </div>
      <a class="close"></a>                   <!-- only if the design has a close button -->
    </div>
  </div>
</div>"""

ALERT_SKELETON = """<div class="stage">
  <div class="swal2-container swal2-center swal2-backdrop-show">
    <div class="swal2-popup swal2-modal popup-alert popup-{alert_type} popup-{slug}">  <!-- base CSS shows it as flex -->
      <button class="swal2-close"></button>     <!-- only if the design has a close button -->
      <h2 class="swal2-title"><span data-psd="…">TITLE</span></h2>
      <div class="swal2-html-container">
        <div class="popup-alert__message" data-psd="…">MESSAGE</div>
        <div class="popup-alert__items popup-alert__items--N">      <!-- reward list, N = item count (1-4) -->
          <div class="popup-alert__item"><div class="popup-alert__item--icon"><img src="assets/…"></div>
            <div class="popup-alert__item--name">NAME</div></div>
        </div>
        … anything else the design shows goes here (becomes customHtml) …
      </div>
      <div class="swal2-actions"><button class="swal2-confirm swal2-styled">…</button>
        <button class="swal2-cancel swal2-styled">…</button></div>
    </div>
  </div>
</div>"""


def info(unit: str, mp: dict) -> tuple[str, str, str] | None:
    """(role, class slug, alert_type) for a popup unit of mapping.json, else None.
    ModalRules -> slug 'rules' -> wrapper class .modal-rules / alert class .popup-rules."""
    u = mp.get("units", {}).get(unit, {})
    role = u.get("role")
    if role not in ("modal", "alert"):
        return None
    comp = re.sub(r"^(Modal|Popup|Alert)(?=[A-Z])", "", u.get("component") or "") or unit.split("__")[-1]
    slug = re.sub(r"[^a-z0-9]+", "-", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", comp).lower()).strip("-")
    return role, slug, u.get("alert_type", "success")


def prompt_section(role: str, slug: str, alert_type: str | None, has_base: bool) -> str:
    base = ("The project's compiled _modal.scss (and sweetalert2.css) are loaded before your CSS, exactly as in the "
            "app: override what the design changes, do not restate what already matches."
            if has_base else
            "The project's base popup CSS is not loaded (no --project): style everything the design shows.")
    if role == "modal":
        skel = MODAL_SKELETON.format(slug=slug)
        what = (f"This unit is a CONTENT POPUP built with the project's <Modal> component (react-modal). Use exactly "
                f"this DOM skeleton (it is what <Modal> renders); only the body inside .modal-content is free:\n{skel}")
        scope = f".modal-{slug}"
    else:
        kind = alert_type or "success"
        skel = ALERT_SKELETON.format(slug=slug, alert_type=kind)
        what = (f"This unit is a NOTIFICATION POPUP shown with the project's show{kind.capitalize()}() (sweetalert2). "
                f"Use exactly this DOM skeleton (it is what showMessage renders):\n{skel}")
        scope = f".swal2-popup.popup-{slug}"
    return (f"\nPopup rules (override the general HTML/CSS rules above where they differ):\n{what}\n"
            f"- Plain global class names (they go to src/styles/base/_modal.scss, not a CSS module). Scope EVERY rule\n"
            f"  under `{scope}` (e.g. `{scope} .modal-title`), except rules on .stage / .ReactModal__Overlay /\n"
            f"  .swal2-container, which are preview-only and dropped.\n"
            f"- The popup frame is centred by the overlay as in the app; size it with width/height from the design.\n"
            f"- {base}\n"
            f"- Do not put the background page in this layout: the reference is the popup alone on black.\n"
            f"- A full-screen dim/backdrop image or fill among the elements is the overlay: do not build it, the\n"
            f"  project's overlay ({'.ReactModal__Overlay' if role == 'modal' else '.swal2-container'}) provides it.\n"
            f"- Motion: the popup's own enter animation comes from <Modal>/sweetalert; animate only its inner parts.\n")


def base_css(project: Path, dest: Path) -> list[str]:
    """Compile the project's _modal.scss (+ sweetalert2.css) for the preview. Returns the files written
    (a leading '!' marks a failure message)."""
    project = project.resolve()
    written = []
    swal = next((p for p in (project / "node_modules/sweetalert2/dist/sweetalert2.min.css",
                             project / "node_modules/sweetalert2/dist/sweetalert2.css") if p.exists()), None)
    if swal:
        (dest / "sweetalert2.css").write_text(swal.read_text(encoding="utf-8"), encoding="utf-8")
        written.append("sweetalert2.css")
    modal = project / "src/styles/base/_modal.scss"
    commons = next((p for p in (project / "src/styles/_commons.scss", project / "src/styles/commons.scss")
                    if p.exists()), None)
    sass = project / "node_modules/.bin/sass"
    if modal.exists() and commons and sass.exists():
        with tempfile.TemporaryDirectory() as td:
            entry = Path(td) / "entry.scss"
            entry.write_text(f'@import "{commons.as_posix()}";\n@import "{modal.as_posix()}";\n', encoding="utf-8")
            r = subprocess.run([str(sass), "--no-source-map", "--quiet", str(entry)], capture_output=True, text=True)
        if r.returncode == 0:
            public = (project / "public").resolve().as_uri()
            css = re.sub(r"url\((['\"]?)/(?!/)", lambda m: f"url({m.group(1)}{public}/", r.stdout)
            (dest / "modal-base.css").write_text(css, encoding="utf-8")
            written.append("modal-base.css")
        else:
            written.append(f"!modal-base.css: sass failed: {r.stderr.strip()[:300]}")
    return written


def install_block(scss: Path, block: str, unit: str) -> str:
    """Insert or replace the managed `// psd2ui:<unit>` block in an SCSS file. Returns 'added' | 'updated'."""
    modal_scss = scss
    text = modal_scss.read_text(encoding="utf-8") if modal_scss.exists() else ""
    pat = re.compile(rf"// psd2ui:{re.escape(unit)} begin.*?// psd2ui:{re.escape(unit)} end\n?", re.S)
    if pat.search(text):
        modal_scss.write_text(pat.sub(lambda _m: block, text), encoding="utf-8")
        return "updated"
    modal_scss.write_text(text.rstrip("\n") + "\n\n" + block, encoding="utf-8")
    return "added"
