---
name: create-ui
description: >-
  Use when given a PSD design (or design assets) and asked to build a new UI feature, screen or event site in this
  React project. Runs the psd2ui pipeline: exact Photoshop asset export, PSD layer/text spec, REQUIREMENT.md ↔ design
  mapping, generated and pre-checked pages installed in one step, then one worker per feature that builds and verifies
  it against the PSD render. Popups reuse the project's Modal (normal / `modal-large`) and sweetalert alert, themed
  from the design. Hardcoded text, no API yet.
---

# create-ui

## Overview

PSD → UI is automated by the `psd2ui` CLI (`~/Desktop/DEF`, see its README). It exports every asset with Photoshop's
own renderer, reads exact coordinates and text styles from the PSD layer tree, prefills the requirement mapping,
**generates every page already matching the PSD** (exact boxes, text placed with the real font metrics — checked
before you see it) and installs it as React + SCSS (px2res). Agents only do what needs judgement: the mapping, the
real components and interactions, and fixing what the verify report lists. **You are the model**: no API key; never
pass `--model` unless the user asks for an unattended API run.

Never eyeball measurements from a screenshot or a PNG export: every number comes from the generated pages /
`manifest.json`, and "done" means the verify report is clean. Always hardcoded text, no API calls.

Run the CLI from the project root:

```bash
P2U="uv run --project $HOME/Desktop/DEF psd2ui"
```

## Time budget — target ~20 min for a full event

```mermaid
flowchart LR
  A["0-1. requirement ∥ extract+assets ~4'"] --> B["2. map worker + one re-cut ~4'"]
  B --> C["3. psd2ui build ~1'"]
  C --> D["4. main: routes + header ~2'"]
  D --> E["5. feature workers in parallel: build → verify → fix ~8'"]
  E --> F["6. verify --unit all + report ~2'"]
```

What keeps it there (measured on three runs of the same event: 81–91 min before these rules):
- **The main agent orchestrates, workers do the slices**, each starting with a fresh, small context. The main agent
  reads only REQUIREMENT.md, the reference images it needs for decisions, tool logs, worker reports and
  `verify/summary.md` — never `spec.md`, `MAPPING_TASK.md`, manifests, `FIX.md`, verify reports or page code.
- **Every worker is the `ui-worker` agent** when the harness has it (omp: `~/.omp/agent/agents/ui-worker.md`,
  Sonnet). Never the default/`task` (Opus) worker for these slices; re-dispatch a slice to it only after a `ui-worker`
  failed it twice, and say so. (5 feature workers on Opus cost $25 of a $36.65 run.)
- **No barrier between build and verify**: a feature worker verifies its own units as soon as they build. There is
  no separate layout-refine step (the generated pages are already correct) and no separate verify-worker wave.
- **One re-cut**: all `split` / `title_` decisions are made in Step 2, then `assets` runs once.
- **Questions once**: every open question (requirement gaps, mapping doubts, fonts, plan) goes to the user in **one**
  message at the end of Step 2. Proceed with the stated defaults if the user says so; never stop again until the
  final report.
- Long commands run in the background; wait for their result instead of polling or restarting them.
- Popups are themed, not built from scratch (Step 3): two modal sizes + one alert.

## Step 0 — Requirement

If `REQUIREMENT.md` (create-requirement skill) exists in the project root, read it. If not, run create-requirement
**in parallel with Step 1** (it does not need the cut). Extract:
- **Site architecture** — a new standalone event replacing the previous one is mounted at `/` in `src/App.tsx` and the
  obsolete event pages/routes are removed — never an arbitrary subroute (e.g. NOT `/sinh-nhat`).
- **Screens & states** — every screen/tab, its purpose, all UI states (normal, active, locked, claimed, empty, loading).
- **UX & interaction mechanics** — follow the specified model strictly:
  - *Instagram / Facebook Story slideshow*: segment progress bar on top, tap left zone (prev) / right zone (next),
    auto-advance timer. **Do NOT invent pagination buttons** ("Trước", "Tiếp", "Tổng kết").
  - *Continuous timeline / milestone ribbon*: segments (`G1`, `G2`, `G3`) joined by track lines (`l1`, `l2`, `l3`) are
    **one continuous horizontal strip ("1 dải UI dài")** with drag-to-scroll, mouse wheel and arrow navigation.
  - *Minigames / spins*: implement the interaction as specified.
- **Business rules** — conditions to claim, streaks, open dates, disabled states.

## Step 1 — Extract and export

```bash
$P2U extract <design.psd> --out design/<event>
$P2U assets  <design.psd> --out design/<event> --prefix <event>_ --project .
```

`--project .` installs the cut images into `public/images` and runs the project's `generate-css` right away, so
`Base.module.scss` is fresh before mapping and build. Use it for the first cut and for the one re-cut after Step 2.

```bash
```

- Photoshop must be installed; the CLI drives it itself and never modifies the user's open document. "Photoshop is
  not responding" = a dialog is open in Photoshop or another script is running.
- Each `design/<event>/<unit>/manifest.json` is one component: the screen, plus every large hidden group (popups, other
  tabs/pages, states) as its own unit with its own `reference.png`.
- While it runs, check fonts: every font the PSD uses must be in `public/fonts` + `_fonts.scss` **before Step 3**
  (the generated pages place text with the font's metrics; a font added later means rebuilding).

## Step 2 — Map (one worker) and the one re-cut

```bash
$P2U map design/<event>            # MAPPING_TASK.md + a prefilled mapping.json (first run only)
```

The prefill guesses component names, roles, the header per page unit, lists, dynamic-looking texts, `split`
candidates (item icons, badges, data texts baked into bigger images — each with a `note`), `"background": "cover"`
and `"popups": "frame"`. **One mapping worker** reads MAPPING_TASK.md, opens the unit reference images and corrects
the file **in place** (never rewrites the JSON), then deletes `_prefilled` and runs `map --check`:
- `units`: component names (from the requirement), route, `role`:
  - `screen` / `tab` / `page` → a page;
  - `modal` (+ `"size": "large" | "normal"`) / `alert` (+ `alert_type`; always the normal frame). The design has two
    modal frame sizes: the big one is usually rules / history (`large` → `wrapperClassName="modal-large"`), the
    small one the rest; alerts look like the normal modal. Check the prefilled sizes and the prefilled
    `popup_close` / `popup_button` splits (the X and the button cut out of each frame image, so the frame panel is
    cut alone) before the one re-cut;
  - `trigger`: the page element that opens a popup/tab.
- `elements` (data fields), `lists` (repeated items), `animations`, `header`, `background` (`cover`, or `fit` only if
  the design says the background must stay inside 1920×1080).
- `split`: keep the prefilled candidates that are really dynamic/interactive, remove decoration, add what is missing
  (the task lists the inner layer ids of every merged image). Known weak spots of the prefill: static texts with
  numbers ("+10", "1 triệu trận") flagged as `elements`; every hidden in-page state guessed as `tab`; perspective
  carousels not seen as `lists`.
- The worker returns its open questions instead of asking.

Then the main agent: if `split` changed, re-run `assets` once (cached: only new cuts render) and `map --check`; send
**all** questions (requirement gaps, mapping doubts, the route plan, fonts) to the user in one message.

## Step 3 — Build everything in one command

```bash
$P2U build design/<event> --project .
```

Drafts every page unit (exact boxes, PSD groups as containers, evenly spaced rows/columns as flex, text with real
font metrics, `data-field` / `data-list` / motion from the mapping), checks each one (FIX.md per unit), converts them
to React pages (`src/pages/<Component>/`, CSS modules with px2res), cuts the shared header out of the pages
(`design/<event>/react/layout/Header.tsx`, `z-index: 500`), puts the event background on `#main-body` (+ `body` with
`cover`; pages sharing it get a transparent `.stage`), installs pages and images (updating images it installed
earlier, never the project's own) and runs `generate-css`. About 20 s for 16 units. It ends with the routes to wire
and lists units that are not clean (usually a missing font).

**Popups** (`"popups": "frame"`): `build` does not write new popup CSS. It edits the **existing** rules of
`src/styles/base/_modal.scss` in place — `.ReactModal__Content` (normal frame), its `&.modal-large` (only what
differs) and `.swal2-popup` (alert), with their existing children (`.modal-description`, `.modal-content`,
`.modal-button button`, `.close`, `.swal2-title`, `.swal2-html-container`, `.swal2-actions`, `.swal2-close`): frame
size and image, `padding` = the content area, title style, close and button art. No appended block, no new selector
chains like `.ReactModal__Content .modal-description .modal-title`, no per-popup global blocks; a re-run is a no-op
when nothing changed. Each popup's own content is generated like a page, in plain CSS-module classes (no
`:global(...)`), texts as `<div>` so the base tag rules (`p`, `span`, `h2`) never reach them:
modals → `src/components/Modal/Modal<Name>.tsx` + `Modal<Name>.module.scss` on the existing `<Modal>`
(`wrapperClassName="modal-large"`, `title`, `confirmText`, `haveScroll` for large); alerts →
`src/components/Alert/<Name>.ts` + `<Name>.module.scss` exporting `<name>Html()` built from module classes, with the
exact `showSuccess/showError/showConfirm('', {…})` call in its doc comment. `design/<event>/popups.md` lists popups
that do not fit the two frames (their own title/tabs above the content area): the feature worker adapts those inside
the popup's module — never by adding rules to `_modal.scss`. Never hand-edit the declarations psd2ui owns in
`_modal.scss` (re-run `build`). `install` keeps existing Modal/Alert files unless `--force`.

## Step 4 — Main agent: shared wiring (~2 min)

1. **Header**: merge `design/<event>/react/layout/Header.tsx` + `Header.module.scss` into the project's
   `src/layouts/Header.tsx` (keep its logic: user name, event dates, existing store flags); tabs become `NavLink`s with
   a route-driven active class. `z-index: 500`.
2. **Routes** in `src/App.tsx` under `MainLayout` (event at `/`, obsolete event pages removed). State units (slides,
   tabs, segments, game states) are not routes: they become parts of their page's feature.
3. **Popups**: add each generated modal's `modal<Name>Status?: boolean` flag to `src/store/index.ts` and render
   `<Modal<Name> />` once (e.g. in `MainLayout`), **replacing** any existing modal on the same purpose (e.g. the old
   `RulesModal` → `ModalRules`; if both stay, verify measures the wrong one). `build` prints the flags and alert calls.
4. Start the dev server once, in the background.

## Step 5 — One feature worker per route (parallel, `ui-worker`): build → verify → fix

Give each worker: its route, its units (the page unit plus every state unit of that page from the mapping), the
generated pages it starts from (`src/pages/<Component>/` for each unit), the files it owns
(`src/components/feature/<Feature>/`, its page dir, its `mapping.json` `units[...].open` entries), the requirement
section, the rules below, and this loop:

1. **Build** under `src/components/feature/<Feature>/` (one component per file) from the generated pages, keeping
   their class names, SCSS and numbers: semantic BEM names, flex/grid for real rows/columns/lists, `<button>`/`<a>` for
   interactive things; each `data-list` block → hardcoded array + `.map()`; each `field` TODO → a value from that data
   (keep `// TODO: replace with API`). Continuous ribbons as one strip; Story slideshows with progress bars + tap zones.
   Delete the generated page dirs it folds in. Rotated/skewed text keeps its CSS `transform` and `transform-origin`.
2. **Open steps**: give controls stable `data-testid`s; for every state unit its trigger cannot open by itself (story
   slides, scroll positions, in-game states) add `units[<unit>].open` to mapping.json, e.g.
   `{"route": "/", "steps": [{"click": "[data-testid=story-next]", "times": 3}]}` or
   `{"route": "/milestone", "steps": [{"js": "window.__debug.ribbonTo('g2')"}]}` (`js` steps should be idempotent:
   "go to state X").
3. **Popups of the feature**: buttons that open a modal set its store flag (`updateState('modal<Name>Status', true)`);
   actions that show an alert import `<name>Html()` from `src/components/Alert/<Name>.ts` and call
   `showSuccess/showError/showConfirm` exactly as its doc comment says; to show data, add parameters to the builder
   and keep its `style[...]` classes. Never write raw `class="..."` strings, `customClass`-scoped global CSS or
   `:global(...)`. Rules/history content: hardcoded or from the existing params, with a TODO. Add
   `units[<popup>].open` (`{"js": "…set the flag / call show…"}`) when its trigger cannot be clicked directly
   (date-gated, after a game). Do not restyle the modal frame: it comes from `_modal.scss`.
4. `npx tsc --noEmit`, then **verify its own units** as soon as they build:

```bash
$P2U verify design/<event> --unit <unit> --url http://localhost:5173 --project .
```

5. Fix what the report lists (edit the rule, never rewrite files) and re-verify until clean. Report: files changed,
   final verify numbers per unit, anything left (with the reason).

`--unit` derives the reference, manifest, route and opening steps from mapping.json. It checks every text (ink box,
size, colour, font) and every image (the element showing that file within 2px of its PSD box) at 1920×1080, repeated
texts/icons paired with the copy at their own place, texts mapped as data noted as dynamic. Pure-black areas of a
state's reference (drawn without a backdrop) are not counted. On tab/page units the header can differ only by the
active tab — explained once the route-driven active class matches. Other screen sizes are not verified: px2res
scales the whole stage, so every size **must** use `@include px2res(prop, N)` — never a raw `px`, `%`, `rem` or
`vw/vh` size in event SCSS (that is the one thing that would break on another screen).

## Step 6 — Final check and report (main agent)

```bash
$P2U verify design/<event> --unit all --url http://localhost:5173 --project .   # ~1 min
```

Read only `design/<event>/verify/summary.md`. Re-dispatch a worker for a route only if a row has unexplained
problems. Run `tsc` + build. The final report lists: routes and what works, popups and how they open, explained
differences, open questions, anything guessed.

## Rules

- **No API calls.** Hardcoded arrays; mark integration spots with `// TODO: replace with API`.
- **Numbers come from the pipeline.** Positions/sizes from the generated pages / `manifest.json`. Never estimate.
- **Preserve the site background.** Event background on the root; child page/tab `.stage` is transparent.
- **Header always on top.** Persistent header `z-index: 500+`; child screen backgrounds `z-index: 1`.
- **Continuous ribbons** are one horizontal scroll strip, not click-to-swap screens.
- **Strict interaction fidelity.** Follow REQUIREMENT.md; never invent controls that are not in the design.
- **Mount at `/` when replacing an event**, and retire the obsolete event code.
- **Popups use the project's components**, themed by psd2ui: `<Modal>` normal or `modal-large`, alerts through
  `src/lib/alert.ts`. Never a new modal library, never a popup turned into a page, never hand-edit the theme block.
- **CSS modules**, `@include px2res(prop, N)` for sizes, class selectors only, no inline layout styles.
- **One component per file**, under `src/components/feature/<Feature>/`.
- **Images come from the pipeline** (`public/images/`, installed by `build`), never exported by hand.

## Common mistakes

| Mistake | Fix |
|---|---|
| Exporting assets by hand / measuring with a PNG export | `assets` renders exactly; numbers come from the generated pages |
| Rewriting a generated page from scratch | Start from `src/pages/<Component>/`; change structure and names, keep the numbers |
| A refine-layout step or a separate verify-worker wave | Feature workers build and verify their own units; no waves |
| Several re-cuts ("split one layer → re-cut → check") | Decide every split in Step 2; run `assets` once |
| Asking the user at several points | One message with every question at the end of Step 2 |
| Adding a font after the pages were generated | Fonts in Step 1; otherwise re-run `build` |
| Passing `--model` inside Claude Code / Codex / omp | Agent mode, no API key |
| Workers on the default (Opus) agent | `ui-worker` for every slice |
| Main agent reading reports / fixing pages late in a long session | Dispatch the route's worker again; main reads only `verify/summary.md` |
| Names clashing with existing images | `--prefix <event>_` on `assets` |
| Building a popup from scratch / restyling its frame by hand | `"popups": "frame"`: `build` themes the frame; workers only wire flags/calls and data |
| Header copied into every page / `install --force` for the header | `build` writes one Header; merge it into `src/layouts/Header.tsx` by hand |
| Child `.stage` hiding the global background / covering the header | Transparent `.stage`; header `z-index: 500`, backdrops `z-index: 1` |
| Ribbon split into screens; pagination buttons invented | One strip; Story progress bars + tap zones |
| New event under a subroute like `/sinh-nhat` | Mount at `/`, remove the obsolete event code |
| Copying re-cut images into `public/images` by hand | `build` / `install` update the images they installed |
| Guessing `--click` / `--ref` for a state | `units[u].open` in mapping.json; `verify --unit <unit>` |
| Polling or restarting a long command | Run it in the background once and wait for its result |
