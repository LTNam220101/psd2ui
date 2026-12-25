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

PSD → UI is automated by the `psd2ui` CLI (installed on PATH, see INSTALL.md of its repo). It exports every asset with Photoshop's
own renderer, reads exact coordinates and text styles from the PSD layer tree, prefills the requirement mapping,
**generates every page already matching the PSD** (exact boxes, text placed with the real font metrics — checked
before you see it) and installs it as React + SCSS (px2res). Agents only do what needs judgement: the mapping, the
real components and interactions, and fixing what the verify report lists. **You are the model**: no API key; never
pass `--model` unless the user asks for an unattended API run.

Never eyeball measurements from a screenshot or a PNG export: every number comes from the generated pages /
`manifest.json`, and "done" means the verify report is clean. Always hardcoded text, no API calls.

Run `psd2ui` from the project root. Command not found → install it first (INSTALL.md of the psd2ui repo).

## Time budget — target ~20 min for a full event

```mermaid
flowchart LR
  A["0-1. requirement ∥ extract+assets ~4'"] --> B["2. map worker + one re-cut ~4'"]
  B --> C["3. psd2ui build ~1'"]
  C --> D["4. main: routes + header ~2'"]
  D --> E["5. feature workers in parallel: build → verify → fix ~8'"]
  E --> F["6. prune unused assets, verify --unit all + report ~2'"]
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
- Popups follow the Modal standard (Step 3): themed once in `_modal.scss`, title / ✕ / buttons from the Modal props, a width modifier per popup, scrolling and tables done properly.

## Step 0 — Requirement

If `REQUIREMENT.md` (create-requirement skill) exists in the project root, read it. If not, run create-requirement
**in parallel with Step 1** (it does not need the cut). **Precedence: design file > REQUIREMENT.md** (see Rules,
"The design file wins"): the requirement tells you what the event does, the design tells you what is on screen. Extract:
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
psd2ui extract <design.psd> --out design/<event>
psd2ui assets  <design.psd> --out design/<event> --prefix <event>_ --project .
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
psd2ui map design/<event>            # MAPPING_TASK.md + a prefilled mapping.json (first run only)
```

The prefill guesses component names, roles, the header per page unit, lists, dynamic-looking texts, `split`
candidates (item icons, badges, data texts baked into bigger images — each with a `note`), `"background": "cover"`
and `"popups": "frame"`. **One mapping worker** reads MAPPING_TASK.md, opens the unit reference images and corrects
the file **in place** (never rewrites the JSON), then deletes `_prefilled` and runs `map --check`:
- `units`: component names (from the requirement), route, `role`:
  - `screen` / `tab` / `page` → a page;
  - `modal` (+ `"size": "large" | "normal"`) / `alert` (+ `alert_type`; only for a short message with ≤ 2 buttons —
    anything with a form, table, tabs or choice cards is a `modal`). A design often has MORE than two panel sizes:
    `large` = the widest (usually rules / history), `normal` = the most common width; every other size is a
    per-popup width modifier later (see "Modal standard"), so record the panel width/height in `note`. Check the
    prefilled `popup_close` / `popup_button` splits (a ✕ that is a live text layer needs no split; a button drawn as
    an image may be split for its art) before the one re-cut;
  - `trigger`: the page element that opens a popup/tab.
- `elements` (data fields), `lists` (repeated items), `animations`, `header`, `background` (`cover`, or `fit` only if
  the design says the background must stay inside 1920×1080).
- `scroll`: `{"<unit>": [{"id": "<group id>", "axis": "y" | "x", "note": "…"}]}` — every section whose content is
  longer than its visible area (history tables, rules text, long lists, a ribbon in a fixed window). The prefill
  proposes the clear cases (a clipped group whose content runs past the clip, a drawn scrollbar next to content, a
  list running past its panel) and puts the doubtful ones in `questions`. The worker checks every list / long text /
  table against the reference images and the requirement ("show N items", "lịch sử", "thể lệ"); **when it cannot
  tell whether a section scrolls, or on which axis, it asks** (in its questions) — never guesses. Ids: a group id; a
  long text's id; a list item id (the list wrapper scrolls); in a popup the unit name (its content area). Keep the
  prefilled `scrollbar` splits so the drawn scrollbar is cut out of the frame art.
- `images`: `{"<unit>": {"<image id>": "content" | "decor"}}` — only to correct the default: content (an `<img>`) =
  data/list/split images and items (rewards, icons, avatars, flags, badges); decor (a CSS background) = backgrounds,
  frames, panels, ornaments, button art under a label.
- `split`: keep the prefilled candidates that are really dynamic/interactive, remove decoration, add what is missing
  (the task lists the inner layer ids of every merged image). Known weak spots of the prefill: static texts with
  numbers ("+10", "1 triệu trận") flagged as `elements`; every hidden in-page state guessed as `tab`; perspective
  carousels not seen as `lists`.
- The worker returns its open questions instead of asking.

Then the main agent: if `split` changed, re-run `assets` once (cached: only new cuts render) and `map --check`; send
**all** questions (requirement gaps, mapping doubts, which sections scroll, the route plan, fonts) to the user in one
message.

## Step 3 — Build everything in one command

```bash
psd2ui build design/<event> --project .
```

Drafts every page unit in **flow layout** — flex columns / rows with `padding`, `margin` and `gap` from the PSD
distances; `position: absolute` only for elements that really overlap another (a badge on a card, a label on its
button art, a decoration over content) — with text placed by the real font metrics, content images as `<img>` with
`object-fit: contain` and decorative ones as CSS backgrounds, `scroll` containers with a fixed visible size and
`overflow-y/x: auto` (the drawn scrollbar art dropped), `data-field` / `data-list` / motion from the mapping. It
checks each one (FIX.md per unit), converts them to React pages (`src/pages/<Component>/`, CSS modules with px2res),
cuts the shared header out of the pages
(`design/<event>/react/layout/Header.tsx`, `z-index: 500`), puts the event background on `#main-body` (+ `body` with
`cover`; pages sharing it get a transparent `.stage`), installs pages and images (updating images it installed
earlier, never the project's own) and runs `generate-css`. About 20 s for 16 units. It ends with the routes to wire
and lists units that are not clean (usually a missing font).

**Popups — the Modal standard** (every popup, themed by psd2ui or not). The project's `<Modal>` renders four parts:
`.modal-description` (title), `.modal-content` (children), `.modal-button` (buttons) and `.close`. Use them, do not
redraw them:
- **Title** → the `title` prop (a string; a node styled by a module class only when the design needs a custom title).
  Never a text/`div` drawn inside the body. **Buttons** → `confirmText` / `cancelText` / `handleClickConfirm` /
  `handleClickCancel` (+ `hideCancelButton` / `hideConfirmButton`); in-body buttons (tabs, choice cards, row actions)
  are real `<button>`s. **✕** → Modal's own `.close` (`hideCloseButton` only when the design has none), never a text
  "X". **Body** → `children` = content only.
- **Theme once, in `_modal.scss`, edited in place**: panel fill / border / radius, title typography and divider,
  `.close` art, `.modal-button button` (primary + secondary), scrollbar. A flat panel is drawn with CSS (fill, radius,
  border read from the PSD), not with the cut frame image; use an image only when the panel is real artwork. No new
  selector chains, no per-popup blocks in `_modal.scss`.
- **Sizes**: base modal and `modal-large` get the two most common widths from the PSD. Every other size is a
  width / `min-height` modifier in the popup's own module, passed with `wrapperClassName` (doubled class
  `.wrapper.wrapper { … }` beats `.ReactModal__Content`; no `:global`). Height follows the content (PSD height =
  `min-height`) except scrolling popups (below). **Never** a full-stage transparent wrapper with absolutely
  positioned elements — the only exception is a popup that IS a full-screen scene with its own backdrop artwork
  (e.g. a scanner screen).
- **Layout inside**: flex / grid with `px2res` gaps and paddings, not absolute coordinates per element.
- **Scroll**: content that can grow (rules, histories, lists) uses `haveScroll` (react-scrollbars-custom) inside a
  `.modal-content` with a definite height (the modal's `height` / `max-height` from the PSD, `min-height: 0` on the
  flex child). Never `overflow: hidden` to crop text, never rely on page scroll. Theme the scrollbar in `_modal.scss`.
  A large modal's `haveScroll` is the scroll container: no second `overflow` box inside it.
- **Data**: a table is a real `<table>` (`thead` / `tbody`, rows from an array + `.map()`), a list is `<ul>` /
  `.map()`, tabs are buttons with `role="tab"` + `aria-selected`, form fields are `<label>` + `<input>` /
  `<textarea>`, radios / checkboxes are real inputs (CSS-drawn, `appearance: none`).
- **psd2ui frame theme**: `build` themes `.ReactModal__Content` from ONE representative frame and generates content
  with coordinates relative to it. When `popups.md` shows different frame sizes or "beyond the content area", do not
  apply that theme or its coordinates: theme the CSS panel by hand as above. Because `build` rewrites pages and
  popups, run it in a scratch copy of the project (`rsync` without `node_modules`, symlink `node_modules`,
  `--project <copy>`) and take only the generated texts, fonts, colours and sizes you need.
- **Verify**: a popup is checked on its panel box (±3 px), title / button text size and colour, and the size of its
  main blocks; differences caused by flex layout are acceptable when the report lists them. Never add absolute
  positions to chase pixel diffs.
Modals live in `src/components/Modal/Modal<Name>.tsx` + `Modal<Name>.module.scss` (plain CSS-module classes, texts as
`<div>` so base tag rules never reach them). Alerts (a short message, optionally with an image / reward art and ≤ 2
buttons) → `src/components/Alert/<Name>.ts` + `<Name>.module.scss` exporting `<name>Html()` and a
`show<Name>()` helper that calls `showSuccess/showError/showConfirm` (`title`, `customHtml` from module classes,
`confirmBtn` / `cancelBtn`, `customClass: style['wrapper']` for a width / min-height modifier written as
`.wrapper.wrapper.wrapper.wrapper { … }`). The `.swal2-popup` theme in `_modal.scss` is the SAME look as the Modal
(panel, title 54.5px, black ✕ from `.swal2-close`, cancel on the left, primary purple): never restyle an alert per
popup beyond that modifier. A popup built as an alert must not also exist as a `<Modal>` (remove its store flag and
MainLayout render). `design/<event>/popups.md` lists popups that do
not fit the themed frames: they follow the standard above. `install` keeps existing Modal/Alert files unless `--force`.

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
   - **Layout**: keep the flow (flex / grid + `padding` / `margin` / `gap`); never convert it back to absolute
     coordinates, and do not add `position: absolute` except for real overlaps. A list rendered with `.map()` lays
     its items out with the container's `gap`, never with per-item coordinates.
   - **Font size**: never below **20** — `@include px2res(font-size, 20)` is the smallest text size, every smaller
     text (PSD 13–19 px: card names, chips, captions, table notes) is raised to 20 and its box fixed instead (wider
     box, `text-overflow: ellipsis` / 2 lines, shorter label, bigger chip). On mobile webviews px2res scales the stage
     down; a text that computes below 8 px is not displayed at that size and falls back to the body size (24 px),
     which breaks the layout. Verify may then report these texts as `font-size` differences: that is explained.
   - **Images**: meaningful content (rewards, items, avatars, flags, icons that carry data) → `<img src alt>` with
     `object-fit: contain`; purely decorative visuals (backgrounds, frames, panels, ornaments) → CSS
     `background-image`. Data images from the API go in `<img>`.
   - **Scroll**: every `scroll` section of its units really scrolls: a definite height (or width for `x`) from the
     PSD, `overflow-y: auto` / `overflow-x: auto` (`min-height: 0` on a flex child; in popups the modal's
     `haveScroll`), content in flow inside, the scrollbar themed in CSS (not the drawn art). Check it in the browser:
     `scrollHeight > clientHeight` and scrolling moves the content (report it). A section that looks like it should
     scroll but is not in `scroll` → ask the main agent, do not guess.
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
   (date-gated, after a game). Popup bodies follow the Modal standard (Step 3): title via `title`, ✕ via `.close`,
   buttons via the Modal props, scrolling content in `haveScroll`, tables as `<table>`; a worker never redraws these
   parts and never edits `_modal.scss` outside the theme.
4. `npx tsc --noEmit`, then **verify its own units** as soon as they build:

```bash
psd2ui verify design/<event> --unit <unit> --url http://localhost:5173 --project .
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

**Minimum font size (check before the report):** no text may be smaller than 20 px2res. Both greps must print
nothing (the second one finds sizes written without the mixin):

```bash
grep -rnE "px2res\(\s*font-size\s*,\s*([0-9]|1[0-9])(\.[0-9]+)?\s*[,)]" src --include=*.scss
grep -rnE "font-size\s*:\s*[0-9.]+(px|rem|em|vw|vh)" src/pages src/components --include=*.scss
```

## Step 6 — Prune unused assets, final check and report (main agent)

`assets --project` installed every cut image; once the pages are built some are left over (pieces that became CSS
boxes, art merged into a bigger image, states nobody renders). Delete them:

```bash
psd2ui prune --project . --out design/<event>            # dry run: lists what nothing in src/ uses
psd2ui prune --project . --out design/<event> --apply    # deletes, drops their Base.module.scss classes (generate-css)
psd2ui verify design/<event> --unit all --url http://localhost:5173 --project .   # ~1 min, after the prune
```

Only images psd2ui installed (the install ledger) are candidates, never the project's own. Used = the file name appears in
`src/`, `index.html` or `public/**/*.css|html`, a dynamic path (`/images/item_${id}.png`) can produce it, or its Base
class is read through the `Base.module.scss` import. Read the dry-run list first: an image listed that a screen needs
means a missing reference — fix the page, never `--apply` over it. A pruned image is not brought back by a re-cut /
`assets --project`; `install --force` restores everything. Run it again after `implement-api` (images that API data
replaced become unused).

**Keep `design/` in the repo, but git-ignore what is regenerated**: `mapping.json`, `popups.json`, the manifests /
`reference.png` per unit and the install ledger (`.cache/`) are needed to re-cut or re-verify; `verify/` (reports,
diff images, ~24 MB on a 19-unit event) and each unit's `layout/` (drafts) are rebuilt by `verify` / `layout`. Add to
the project's `.gitignore` (once):

```
design/*/verify/
design/*/*/layout/
```

If those paths were already committed: `git rm -r --cached design/*/verify design/*/*/layout`.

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
- **The design file wins over REQUIREMENT.md.** The requirement is written before the design is final and usually
  lists more than the design shows. When a requirement item (control, filter, search, prev/next, section, copy, state)
  is absent from the design file (PSD / Figma frame), or drawn differently, build **what the design shows** and drop
  the extra item — do not add it back "because the requirement says so". The requirement still decides everything the
  design cannot show: routes, data sources, states, validations, error handling. After building, list the dropped /
  changed requirement items in the final report and update `REQUIREMENT.md` so it matches the design (mark as
  "design đã lược bỏ"). Code the user commented out of a built page is a deliberate cut from the design: delete it
  (with its dead state / helpers / styles), do not restore it.
- **Mount at `/` when replacing an event**, and retire the obsolete event code.
- **Popups use the project's `<Modal>` and follow the Modal standard** (Step 3): title = `title` prop, ✕ = `.close`,
  buttons = Modal props, long content = `haveScroll`, tables = `<table>`, layout = flex/grid. Alerts through
  `src/lib/alert.ts` only for short messages. Never a new modal library, never a popup turned into a page, never a
  full-stage absolute wrapper (except a full-screen scene popup).
- **CSS modules**, `@include px2res(prop, N)` for sizes, class selectors only, no inline layout styles.
- **Font size ≥ 20**: `@include px2res(font-size, N)` with N ≥ 20 only (never 19.99, never below). The PSD's smaller
  text is raised to 20 and the box is adapted (ellipsis / wrap / wider box), because on mobile the scaled stage
  would put a smaller size under the minimum displayable size (~8 px) and the browser falls back to the body size.
- **Flow layout**: padding / margin / flex / grid / gap; `position: absolute` only for elements that overlap another.
- **Images**: content → `<img>` with `object-fit: contain`; decoration → CSS `background-image`.
- **Scrollable sections scroll**: definite size + `overflow: auto` (or `haveScroll` in popups); unsure which sections
  scroll → ask the user, never guess.
- **CSS before images**: whatever CSS can draw exactly — solid-colour or gradient backgrounds, borders, rounded
  panels, dividers / bars, simple shadows / glows — is CSS (`background`, `linear-gradient`, `border`,
  `border-radius`, `box-shadow`), never a cut image. `assets` turns such layers into CSS boxes; a worker never
  replaces a CSS box with an image, and when a cut image is only a flat colour / gradient / border it rewrites it in
  CSS (colours and stops from `manifest.json` / the PSD, never guessed from a screenshot) and reports it.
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
| Building a popup from scratch / restyling its frame by hand | Theme `_modal.scss` once (CSS panel), per-popup width modifier in its module; workers wire flags/calls and data |
| Title, ✕ or buttons drawn as text/divs inside the popup body | `title` prop, Modal `.close`, `confirmText`/`cancelText` |
| `overflow: hidden` on long popup text / history as stacked divs | `haveScroll` + definite height; real `<table>` |
| Full-stage transparent wrapper + absolute coordinates for a normal popup | Flex/grid body + width modifier (`.wrapper.wrapper`) |
| Header copied into every page / `install --force` for the header | `build` writes one Header; merge it into `src/layouts/Header.tsx` by hand |
| Child `.stage` hiding the global background / covering the header | Transparent `.stage`; header `z-index: 500`, backdrops `z-index: 1` |
| Ribbon split into screens; pagination buttons invented | One strip; Story progress bars + tap zones |
| New event under a subroute like `/sinh-nhat` | Mount at `/`, remove the obsolete event code |
| Copying re-cut images into `public/images` by hand | `build` / `install` update the images they installed |
| Guessing `--click` / `--ref` for a state | `units[u].open` in mapping.json; `verify --unit <unit>` |
| Polling or restarting a long command | Run it in the background once and wait for its result |
| Every element `position: absolute` with left/top | Flow layout: flex + padding / margin / gap; absolute only for overlaps |
| Reward / avatar / flag as a CSS background, or a panel frame as `<img>` | Content → `<img>` + `object-fit: contain`; decoration → background |
| A history / rules / long list that does not scroll (cropped or overflowing) | `scroll` in mapping.json → fixed size + `overflow: auto`; ask when unsure |
| A flat-colour / gradient panel, bar or border shipped as a PNG | CSS (`background` / `linear-gradient` / `border` / `border-radius` / `box-shadow`) |
| Text smaller than 20 px2res (chips, card names, captions copied from the PSD) | `px2res(font-size, 20)` minimum; widen / ellipsize / wrap the box instead of shrinking the text |
