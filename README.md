# psd2ui

PSD → exact assets + layer spec → requirement mapping → Flexbox/Grid layout → React TSX + SCSS (`px2res`), checked against Photoshop's own render at every step.

```mermaid
flowchart LR
  PSD --> E[extract<br/>spec.json · spec.md · reference.png]
  E --> A[assets<br/>auto cut plan · Photoshop render<br/>assets/ · manifest.json per unit]
  REQ[REQUIREMENT.md] --> MP[map<br/>units ↔ screens · dynamic fields<br/>lists · split layers]
  A --> MP
  MP -- split --> A
  MP --> L[layout<br/>elements + reference + requirement<br/>→ HTML/CSS flex/grid]
  L --> V[verify<br/>Chrome screenshot · pixel diff · text + image box check]
  V -- FIX.md / diff --> L
  V --> R[react<br/>pages · Modal&lt;Name&gt;.tsx · Alert/&lt;Name&gt;.ts · API TODOs]
  R --> I[install<br/>public/images · src/pages · components/Modal, Alert · _modal.scss rules edited]
```

The two judgement steps (**map**, **layout**) are done by whoever runs the CLI:

- **Agent mode (default, no API key):** Claude Code / Codex / omp runs the CLI and *is* the model. The CLI
  writes `MAPPING_TASK.md` / `layout/TASK.md`; the agent writes the answer; `--check` validates/renders it and
  writes `layout/FIX.md` for the next round.
- **API mode:** add `--model provider:model-id` for unattended runs (CI, batch of PSDs).

## Setup

New machine (CLI + skills + agent): see [INSTALL.md](INSTALL.md).

macOS, [uv](https://docs.astral.sh/uv/), Google Chrome, Adobe Photoshop (for pixel-exact renders).

```bash
uv tool install --editable .    # once, from the clone: `psd2ui` on PATH
psd2ui --help                   # from any directory
uv sync                         # only to develop / run the tests
```

On the first Photoshop render macOS asks whether the terminal may control Photoshop: allow it
(System Settings › Privacy & Security › Automation). No plugin or MCP is needed: the PSD is
driven through `osascript` + ExtendScript, opened (or duplicated if you already have it open) and
closed without saving.

API mode only — model chosen with `--model provider:model-id`:

| provider | key | notes |
|---|---|---|
| `anthropic:<id>` | `ANTHROPIC_API_KEY` | `ANTHROPIC_BASE_URL` optional |
| `gemini:<id>` | `GEMINI_API_KEY` / `GOOGLE_API_KEY` | |
| `openai:<id>` | `OPENAI_API_KEY` | `OPENAI_BASE_URL` for any OpenAI-compatible gateway |

## Usage

Agent mode (from the React project root, `REQUIREMENT.md` from the create-requirement skill picked up automatically):

```bash
psd2ui extract DESIGN.psd --out design/event
psd2ui assets  DESIGN.psd --out design/event --prefix event_ [--format webp] [--project .]
psd2ui map     design/event                 # -> MAPPING_TASK.md; agent writes design/event/mapping.json
psd2ui map     design/event --check         # validate; if it lists split layers:
psd2ui assets  DESIGN.psd --out design/event --prefix event_ --project .  # re-cut + images + generate-css
psd2ui build  design/event --project .      # drafts (checked) + react + install + generate-css, ~20 s
# the same, step by step:
psd2ui layout  design/event --project .     # -> TASK.md + generated draft round_0.md, already checked -> FIX.md
psd2ui layout  design/event --project . --check [--unit NAME]  # re-check an edited round
psd2ui react   design/event                 # component names from mapping.json (or --name unit=Name)
psd2ui install design/event --project . [--force]   # re-run after a re-cut: updates the images it installed
psd2ui verify  design/event --unit all --url http://localhost:5173 --project . [--viewports default]
```

`psd2ui run DESIGN.psd --out design/event --project .` does extract + assets and stops at the first task file.

API mode, everything in one go:

```bash
psd2ui run DESIGN.psd --out design/event --model gemini:<id> --project . --prefix event_ [--refine 2] [--install]
```

## Requirement mapping (`mapping.json`)

| key | effect |
|---|---|
| `units.<unit>.component` / `route` / `role` / `trigger` | React component name, route, popup/tab trigger; `role` `modal` (+ `size` `large`/`normal`) / `alert` (+ `alert_type`) → see Popups |
| `elements.<unit>.<id>.field` | dynamic text/image → `data-field` in the layout, `{/* TODO: replace with API: field */}` in TSX |
| `lists.<unit>[].elements` | instances of one repeated item → identical items in a `data-list` container, TODO in TSX |
| `split` (`{"id": layer, "name": "reward"}`) | a layer merged into bigger art becomes its own image on the next `assets` (`popup_close` / `popup_button`: a popup frame's close / action button) |
| `scroll.<unit>[]` (`{"id", "axis": "y"\|"x", "note"}`) | a container that scrolls (history table, rules text, long list, ribbon): the draft keeps its PSD-visible size with `overflow-*: auto`, lays its content out in flow and leaves drawn scrollbar art out. A list item id = that list's own wrapper scrolls; the unit name (popups) = the popup content. In a `large` modal (frame mode) the content area already scrolls (`haveScroll`): no second scroll box |
| `images.<unit>.<id>` (`"content"\|"decor"`) | overrides the draft's image class: content → `<img alt>` + `object-fit: contain`, decor → CSS background |
| `popups` | `frame` (default): popups built on the themed project popups; `manual`: left to the team |
| `questions` | design ↔ requirement gaps (and doubtful scroll candidates), printed by `map --check` |

## Output (`--out`)

```
spec.json                      every screen's layer tree (ids, bounds, text styles, effects → CSS)
assets/                        exported images (.png/.webp, background .jpg), .svg shapes
<unit>/reference.png           target image (screen: Photoshop render; state: the group alone on black)
<unit>/spec.md                 readable layer outline (screens only) + sections/ zoom crops
<unit>/manifest.json           cut plan: background / image / svg / box / text / group tree, exact boxes
mapping.json / MAPPING_TASK.md requirement ↔ design mapping (agent task + answer)
<unit>/layout/TASK.md, FIX.md  agent mode: what to write next
<unit>/layout/index.html       runnable preview (layout.html/.css = canonical, input.json = model input)
<unit>/layout/verify_r<n>/     report.md, compare.png, diff.png, regions/ per refinement round
react/pages/<Component>/       index.tsx + Style.module.scss (screens, tabs, pages)
react/modals/Modal<Name>.tsx   content popups on the project's <Modal> (+ Modal<Name>.module.scss: their content)
react/alerts/<Name>.ts         notification popups: customHtml builder (+ <Name>.module.scss), the show…() call in its doc
react/modal_theme.json         the popup frames as edits of the project's base popup rules (applied by `install`)
popups.json / popups.md        popup frames chosen per class, what each popup uses (title, close, button, content area)
```

A unit is one screen (artboard or canvas) or one hidden group covering ≥ 5% of the screen (popup,
other tab/page), built on its own.

## Popups

Popups never become pages; they use the project's own building blocks, restyled from the design:

| `role` | built with | styles |
|---|---|---|
| `modal` (rules, history, missions, reward lists…) | `Modal<Name>.tsx` wrapping `<Modal>` (react-modal), opened by a `modal<Name>Status` store flag, installed next to the project's `Modal.tsx` | frame: the project's `.ReactModal__Content` rules; content: `Modal<Name>.module.scss` |
| `alert` (claim success, error, login required, confirm…) | `showSuccess` / `showError` / `showConfirm` from `src/lib/alert.ts` (sweetalert2) with `customHtml: <name>Html()` from `src/components/Alert/<Name>.ts` | frame: the project's `.swal2-popup` rules; content: `<Name>.module.scss` |

`"popups": "frame"` (default). A design has two modal frames — `size` `large` (`.ReactModal__Content.modal-large`,
usually rules / history, `haveScroll`) and `normal` (`.ReactModal__Content`) — and one alert frame (`.swal2-popup`)
drawn like the normal modal. `layout` / `build` extract, per class, from the most representative popup (frame size
shared by the most popups, then close + button + title, then the least content): the frame panel image (a full-stage
dim layer is the overlay, left out; a panel drawn with CSS — cut rule 6 — themes the frame with its CSS: background,
radius, shadows, its border as an inset shadow, no image; a CSS button shape likewise), the title (topmost text in the top band: band position + text style), the close
button, the action button (its label baked in the art, or the HTML text drawn over it → `confirmText`) and the
content area (union of the content of the class's popups, inside the frame).

The theme **edits the project's existing popup rules in place** (`psd2ui/scss.py`, a block-path editor that keeps
comments, `&` selectors, mixins and `#{}`): in `.ReactModal__Content { … }`, its `.modal-description`,
`.modal-content`, `.modal-button button`, `.close`, and the `.swal2-popup` block wherever the project nests it
(`.swal2-container.swal2-center { .swal2-popup { .swal2-title … } }`), a declaration is replaced where it exists
(`@include px2res(width, …)` included, keeping the base's `!important`), added where missing, deleted where it
conflicts (old gradient `background-image`, `border`, `border-radius`, `min-height`, the base's absolute title).
The base's flex column stays: frame size + image, `padding` = the content area's insets, the title as the first flow
element (`margin-bottom` = gap to the content area), close and button at their PSD boxes. `&.modal-large` gets only
what differs. A nested rule is created only when the base has none for that element (e.g.
`.swal2-actions .swal2-confirm`). No selector chain is appended; `install` removes the `psd2ui:modal-theme` and
per-popup blocks of earlier versions; a re-run changes nothing. Each popup then gets only its content: everything but
frame / title / close / button, laid out by the page draft relative to the content area (popups with another frame
size keep their place relative to the frame centre), plain CSS-module classes, texts as `<div>` so the base tag rules
(`.ReactModal__Content p, li`, `.modal-content span`, `h2`) never reach them. A title is the component's `title` when
it has the theme title's style and place, else it stays content. A popup whose content goes beyond the class content
area is not overridden: `<out>/popups.md` lists it for the team (with what was chosen and why).

- The prefill proposes the splits that cut the frame panel alone (`popup_close`, `popup_button` inside the frame
  image) and the `size` of every modal (frames grouped by size; the bigger of the two most used = large; a rules /
  history name or title = large; one frame size = all normal).
- The preview of a popup round is the DOM `<Modal>` / `showMessage` render on `theme.css` (the base popup layout + the
  theme edits, in px); only `.popup-body` is the popup's own. Rounds for an older popup skeleton get a new draft.
- `"popups": "manual"`: the team builds popups by hand; `layout`, `react` and `verify --unit all` skip popup units and
  the states drawn inside them (naming one with `--unit` still builds it on the theme).
- Hidden states drawn inside a popup (a tab of a popup) are not built in frame mode.

World Cup 2026 event (9 popups, `build` 57 s for 13 units): `_modal.scss` went from 1375 lines (898 base + a 353-line
appended theme block + 3 alert blocks) to 965 (127 lines added / 60 removed, all inside the existing popup rules,
5 nested rules created); modal content modules have no `:global` (was 130); alerts are 3 TS helpers + modules (133
lines) instead of 144 global lines. In the app: Thể lệ 0.08 %, Dự đoán đầu bảng 0.53 %, Dự đoán nhà vô địch 1.23 %,
Quà dự đoán 0.12 %, Nhập mã 0.47 %, the three alerts 0.22–0.43 %, every text and image on its PSD box; Lịch sử
3.45 % (its own title + tab bar sit above the content area, clipped by the scroll area: listed in popups.md).

## Cut rules (`assets`)

1. Bottom visible layers covering ≥ 50% of the screen → one background.
2. Designer prefixes force one image: `bg_ btn_ icon_ img_ art_ item_ title_ decor_ logo_`
   (text hidden; `title_` keeps it baked in).
3. Group without visible text → one image.
4. Group with text → text becomes HTML; other children are clustered: overlapping siblings merge into one
   image unless an HTML text lies between them in the stacking order.
5. Text with effects CSS cannot reproduce (bevel, satin, inner glow/shadow, pattern) → baked image. Warp Text (arc,
   flag…) → its own image `text_<slug>` (manifest keeps `content` and `warp`). Rotated / skewed text (≥ 0.5°) stays
   HTML: the manifest gives the PSD `transform` (CSS `matrix()`, unrotated ink box, pivot); the draft lays it out
   unrotated and turns it around the ink centre; the text check measures it in its own frame and reports a missing or
   wrong transform or pivot. Smaller transforms stay plain text. spec.md shows `warp=…` / `rotate=… skew=…`.
6. What CSS can draw is CSS, not an image (`box` nodes, `css_from` `shape` | `fill` | `pixels`):
   - **shape**: a Rectangle / RoundedRectangle / Ellipse shape (or a plain rectangular path) read from its data:
     solid or gradient fill (linear / radial with the PSD angle, colour + opacity stops, midpoints, scale, reverse,
     offset), fill opacity, vector stroke inside / center / outside (`border`; the box grows by half / all the
     width), layer opacity, Stroke → `border`, Color / Gradient Overlay → background layers, Drop Shadow / Outer
     Glow → `box-shadow`, Inner Shadow / Inner Glow (edge) → `inset box-shadow`. Normal blending only (a multiply
     shadow in black, a screen glow in white draw the same); contours, noise, bevel, satin, patterns → image.
   - **fill**: a Solid Color / Gradient fill layer without mask → the stage background (`background` node with
     `css` instead of `file`) when it is the unit's background alone.
   - **pixels**: any image whose render is a flat colour or a linear gradient (fitted along x, y or the layer's own
     gradient angle; stops where the profile bends by > 1 level) inside a rectangle / rounded rectangle (radius
     fitted per corner) / ellipse, optionally with a flat border ring or only a ring (designer-rasterized panels,
     bars, 1–2 px dividers, outlines). Textures, glyphs, soft art and holes leave at once.
   - a cluster whose bottom layer is such a shape (a panel under an icon) → the panel as a CSS box + one image of
     the rest, when the panel's render under the rest's render composes like the whole cluster (one more render).
   Every candidate is drawn by Chromium (`box-sizing: border-box`, like the draft) and compared with the layer's
   Photoshop render: mean channel difference ≤ 2 levels inside the shape (over black and over white, so alpha
   counts), no 3×3 block off by > 24, no 1 px line of 16 px off (a missed border, a bar drawn elsewhere; an edge
   Photoshop anti-aliased at a fractional position is not), same alpha centroid (≤ 0.35 px) and mass. Otherwise
   the layer stays an image (a plain vector shape: SVG). The render the box was checked against stays as
   `<unit>/css/<id>.png` (`ref`, `ref_box`; `bench` pastes it, the app never uses it). Layers named `img_ item_
   icon_ logo_ art_`, `split` layers and baked / warped text are never CSS. `assets` logs `N layer(s) drawn with
   CSS (shape a, fill b, pixels c), M image(s) saved`; `PSD2UI_CSS_DEBUG=1` logs every rejected candidate.
7. Clipping masks go with their base; adjustment layers above an asset are kept so colours match.
8. `mapping.json` `split` layers → their own image, even inside a text-less group (dynamic items in artwork). A
   clipped layer cannot be cut alone: `{"id": …, "hide_from_base": true}` leaves it out of its base's image instead
   (e.g. a player portrait over a card, replaced in the app by an API image).
9. The same artwork cut from several places (a flag in every match row, the close button of every popup) is saved
   once: identical pixels, or at most 4 channel levels apart (render rounding), same size and format → one file with
   the shortest name (`wc_flag` over `wc_flag_10`), every node points to it; identical SVGs likewise.
   World Cup PSD: 232 → 115 files (117 duplicates merged into 33). The merge is recorded in
   `<out>/duplicates.json`; the cut rewrites the merged file names in earlier drafts / react output / popups.json, and
   `install` (or `assets --project`) moves the project's references (`/images/wc_bg_6.png` → `/images/wc_bg_4.png`,
   whole file names only, `Base.module.scss` is regenerated) and deletes the merged files from `public/images`.
   On the World Cup project: 6 src files updated, 233 → 116 images, `tsc` unchanged, every popup/page renders the same.

## Animation

The PSD is static, so motion comes from a fixed preset set (`psd2ui/motion.py`):

| kind | presets |
|---|---|
| idle (loop) | `float` `bob` `sway` `pulse` `heartbeat` `twinkle` `spin` `glow` `shine` |
| enter (once) | `fade-in` `fade-up` `zoom-in` `slide-left` `slide-right` `pop` |
| hover/press | `hover-lift` `hover-scale` `hover-bright` `press` |

- Plan: `mapping.json` `animations` (`{"<id>": {"preset", "trigger", "delay"}}`; group ids are `g<psd id>`).
  Requirement-named effects first, otherwise role defaults (CTA pulse/heartbeat + shine, decor float/twinkle,
  enter fade-up/pop with stagger, buttons hover/press). Things baked into a merged image need a `split` to move.
- Layout: animated elements carry `data-anim`; keyframes are copied unchanged, use no px, and stay local to
  the SCSS module in React (hashed by CSS modules).
- Verify-safe: loops start at the designed pose, entrances end at it, so `verify` (loops at t=0, entrances
  finished) still diffs against the PSD. `layout --check` reports animated elements whose animation is
  missing; `--check --motion` records `verify_r<n>/motion.gif` + a 6-frame `motion.png`.
- `--no-motion` on `layout` produces a static layout.

Text styles are exact from the PSD engine data (size × transform, leading, tracking, caps, colour
including group Color Overlays; drop shadow / stroke / glow / gradient overlay → CSS). With `--project`,
font families/weights come from the project's `@font-face` rules and preview uses the same font files.

## Shared header and background

- `mapping.json` `"header": {"<unit>": "<group id>"}` marks the persistent header in each page unit. The layout keeps
  it as one `data-header` wrapper; `react` cuts it out of every page and writes one `react/layout/Header.tsx` +
  `Header.module.scss` (`<header>`, stage coordinates, `z-index: 500`); `install` copies it to `src/layouts/`.
- The main screen's background is the event background: `react` writes a `// psd2ui:background` block for
  `#main-body` (installed into `src/styles/base/_base.scss`), and every page whose background has the same pixels gets
  `.stage { background: transparent }`. Pages with their own backdrop keep it.
- By default (`"background": "cover"`) the block also puts the image on `body` with `cover`, so screens that are not
  16:9 show the event background around the stage instead of grey bands (the stage keeps its exact copy, so content
  stays aligned; at the stage edge the two copies meet at different scales). `"background": "fit"` leaves `body` alone.

## Screen sizes

`psd2ui verify … --viewports default` (or `1366x768,2560x1080`) reloads the app at each size and repeats the text and
image checks in stage px (px2res scales the whole stage; DOM boxes are divided by the scale). Per size: scale, pixel
mismatch vs the PSD, texts/images off (a row fine at 1920×1080 but off here = a value that does not scale), texts that
wrap differently, page scrolling, stage cut off, flat bands around the stage (`--background-fit` turns that into a
note). Output: a table in `report.md`, `viewports/<WxH>/compare.png` and `screen.png`. ≈5 s per size.

## Draft layout

`layout` (agent mode) writes `layout/llm/round_0.md` itself and checks it, so the agent starts from a page that
already matches the PSD instead of copying numbers by hand (`--no-draft` to skip):

- flow layout: each container (stage, PSD group, popup content, scroll box) splits its children into flow and
  overlay. Children that overlap a sibling beyond a few px (a badge over a card, a decoration over content, a label
  over its button art; of two, the lower rank goes: decor image < box/svg < group/content image < text) and the
  shared header are `position: absolute` relative to that container. The rest is laid out by recursive XY-cut:
  a flex column when they separate along y, else a flex row, else rows of rows (wrapper divs); equal gaps → `gap`,
  else margins (negative for overlapping glows); cross-axis offsets → margins, or `align-items` / `align-self` when
  centred; the container's `padding` = the insets of its flow content. Every element keeps its PSD size (texts their
  line-box height), so the flow reproduces the design exactly. A decor image or a CSS box that is exactly its group's
  box and lies under everything else becomes the group's background (a box's border as an inset spread shadow, so
  it takes no room); a CSS stage background goes on `.stage` (`#main-body` when shared: `react` / `install`); a
  list among other things gets its own `data-list` wrapper.
  Overlays under flow content come first in the DOM and the content they cover gets `position: relative`.
- images: content → `<img src alt>` + `object-fit: contain` (mapped `elements` / `lists`, items of a detected list,
  `split` cuts, small images with an item-like name: badge, icon, avatar, reward, item, gift, rank, coin, gem,
  ticket, player, flag, item ids); decor → `background: url() no-repeat; background-size: 100% 100%` (frames,
  panels, ornaments, large artwork, art under a centred text label, anything with `shine`). `images` overrides; the
  draft notes the counts and the ambiguous ones.
- scroll (`scroll` in the mapping): the container keeps the size the PSD shows (a masked group: its mask box),
  `overflow-y: auto` / `overflow-x: auto`, content in flow (`flex-shrink: 0` when longer than the box); scrollbar art
  (thin layers named scroll / scrollbar / thanh cuộn, or a thumb inside a track) is left out of the draft and the
  checks. A large modal's content area already scrolls (`haveScroll`): nothing is added there.
- text line boxes computed back from the PSD ink box with the font's real metrics (fontTools: ascent/descent,
  glyph bounds of the actual characters, mixed-size runs as spans). Needs the font files (`--project`).
- mapping `data-field` / `data-list` / motion presets applied

Measured on 3 PSDs (10 units, 89 texts, fonts from FCM.challenge): 0 text issues, pixel mismatch 0–4.2 %, 12–27 s
per PSD, no tokens. Popup units get a draft of their content on the popup theme (see Popups).
Flow layout vs the earlier absolute draft on birthday (24 units), FIX 1308, FX SVD, 1stFCM phase 3 and LM26 (19
units): `position: absolute` 1895 → 277 declarations, text / image issues unchanged in every unit, pixel mismatch
within +0.08 pt per unit. In the LM26 app, the history modal's rows are one flow list: 20 rows scroll (scrollHeight
1888 > 756) where the absolute draft stacked them on top of each other.

## Verify by unit

`psd2ui verify design/event --unit <unit>|all --url <app root> [--project .]` derives everything from mapping.json and
the manifests: reference + manifest, route (own or the parent screen's), and for popups the overlay
(`.ReactModal__Overlay` / `.swal2-container`, page behind hidden — the reference is the popup on black) and the clicks
that open it, resolved from the mapping `trigger` by the image it shows, its CSS-module class or its text, nearest to
the PSD box. Unresolvable triggers print the exact `--click` to add; explicit flags win. `--unit all` prints and writes
`verify/summary.md` (unit, mismatch, texts off, images off, viewport problems).

- Popups are compared in the stage they are drawn in: a centred px2res 1920×1080 frame of the screen (at 21:9 / 4:3
  too), with the page behind hidden — so the band/background and "stage cut off" checks apply to pages only.
- A popup that sits in a PSD folder of popups opens on its own (the folder is not an app state); a trigger that says
  "… on /spin" (or whose element is drawn in a routed unit) sets the page to open first.
- `units[u].open` = exact steps when no trigger can be resolved: `{"route": "/", "steps": ["sel",
  {"click": "sel", "times": 7}, {"js": "window.__debug.openGift()"}, {"wait": 500}]}` (story slides, scroll
  positions, date-gated popups). `map --check` validates it.
- Pages behind a login: set `PSD2UI_COOKIE="name=value; ..."` in the environment; every capture sets it on the app's
  origin before loading (never put the cookie in a file).
- Texts mapped as data (`elements` / `lists`) that show other content in the app are noted `dynamic (field)`, not
  reported as NOT FOUND.
- Popups (frame mode): the popup's own frame / close / button images are checked as the theme's files at the popup's
  PSD boxes (popups.json), its full-stage dim layer is the overlay. verify captures the first `.ReactModal__Overlay`:
  a generated modal must replace the project's own one on the same store flag (e.g. `RulesModal` → `ModalRules`).

On the birthday event (24 units): every popup with a resolvable trigger opens without flags (the_le, lịch sử,
danh sách quà — via "on /spin" + its asset name, nhiệm vụ, download via `open`), and Thể lệ goes from 3/4 viewports
with false "background does not cover" problems to 0/4. `--unit all` without viewports: 94 s.

## Prune unused assets

`psd2ui prune --project . --out design/<event> [--prefix P] [--apply]` — once the UI is built (and again after the
API is wired) it lists, or with `--apply` deletes, the installed images nothing uses. Candidates: the install ledger
and/or `public/images/<prefix>*` (Figma assets); never the project's own images. Used = file name in `src/`,
`index.html` or `public/**/*.css|html`; a dynamic path (`/images/item_${id}.png`, `'/images/x_' + i`) that can produce
it; or a `Base.module.scss` class read through that import (`Base.module.scss` itself and unrelated `.class` names in
SCSS do not count). `--apply` runs `generate-css`, and the names are remembered in `<out>/.cache/pruned.json` so a
re-cut / `assets --project` does not reinstall them (`install --force` does). Dry run on lm26: 133 of 250 `lm26_*`
images unused (partly built); on toty: a `${…}.png` reference keeps every image (reported, nothing deleted).

## Install updates

`install` keeps a ledger (`<out>/.cache/installed.json`) of the images it wrote. After a re-cut it updates those in
place, never touches images the project already had or that were edited since (unless `--force`), and removes images
it installed that the cut no longer produces — unless something in `src/` still references them (then it says so).

## Build in one step

`psd2ui build DIR --project .` runs, for every unit (popups on the popup theme, skipped with `"popups": "manual"`): the
draft + check (4 units at a time, `--jobs`), React conversion (pages, modals, alert helpers, shared header, event
background, popup theme), install (pages, modals, alert helpers, images — updating the ones it installed — header
styles, background block, popup rules edited in place) and the project's `generate-css` with its package manager.
`assets --project` already installs the images and runs `generate-css` right after the cut, so `Base.module.scss` is
fresh before mapping and build. Units that already have a round are re-checked, not re-drafted. It ends with the
routes and popups (store flags, alert helpers) to wire and the units that are not clean. Birthday event, 16 page
units: 21 s.

## Prefilled mapping

The prefill also proposes `split` candidates: layers inside a merged image that look dynamic — data-like texts and
pieces named like an item/badge/icon/player or by an item id (e.g. `925000021`), at most a quarter of their image —
and, in popup frames, the close (`popup_close`) and action button (`popup_button`) layers.
On the birthday PSD: 20 proposals, 19 of them chosen by the mapping agent in a real run (it chose 65 in total).

`psd2ui map DIR` (agent mode) writes `mapping.json` prefilled with deterministic guesses when it does not exist yet
(never overwritten): component names, roles (main screen `/`; hidden groups → `modal` / `alert` when they are one
centred panel, else `tab`), the header per page unit, lists (≥3 identical evenly spaced siblings, fade-up stagger),
dynamic-looking texts (numbers, x10, dates, %, `Label: value`, user name), modal `size`s and `"background": "cover"`. Each guess has
a `note`; the top-level `_prefilled` key marks it unreviewed and `map --check` keeps reminding until it is removed.
FIX 1308: 5 units with the right roles, both headers (g426, g293), 3 lists, 22 fields. Known misses: static texts with
numbers flagged as dynamic, perspective carousels not seen as lists, every hidden in-page state becomes `tab`.

Scroll containers (`scroll`): confident → entries, doubtful → `questions` ("Is <id> (<what>) in <unit> scrollable
(y/x)? …"). Entries: a group with a layer mask whose content goes past the mask; the content beside a scrollbar
(thin track + shorter thumb, or a layer named scroll / thanh cuộn) → its deepest common group (in a popup: the unit,
i.e. the popup content); a list that goes past its popup's panel, or a vertical list of ≥ 4 in a history / ranking
popup (its last item id: the list scrolls); a long text (≥ 6 lines, ≥ 150 characters) in a popup or on a panel.
Questions: other long lists of rows in popups, horizontal ribbons of ≥ 6 items over 60 % of the stage, masked groups
baked into an image. Scrollbar art baked into a bigger image is proposed as a `split` named `scrollbar` so the next
cut makes it its own image and the draft leaves it out. Birthday: danh sách quà (masked reward grid g3724), lịch sử
nhận quà (table beside its scrollbar), milestone ribbon asked; LM26: lịch sử rows (g2510), thể lệ text (t2440).

## API wiring (`api`, `verify-api`)

After `build`, the site shows hardcoded data with `// TODO: replace with API: <field>` markers. Two commands give the
wiring agent everything deterministic, so it never reads the whole OpenAPI schema itself:

```bash
psd2ui api . --design design/event [--probe]        # -> design/api/API_PLAN.md, api.json, samples/
psd2ui verify-api . --url http://localhost:5173 [--actions design/api/actions.json]  # -> design/api/verify/report.md
```

`api PROJECT`:

- **Schema**: `--schema URL|FILE`, else the URL of the project's openapi script (`openapi-typescript <url>`,
  `openapi-ts -i <src>`) or `openapi-ts.config.ts` `input` (`env.VITE_…` resolved from `.env*`), else
  `src/@types/schema.yaml`; the first that loads wins (failures become open points). `$ref`s are inlined (name kept),
  3.1 null unions become nullable, the base path comes from `servers[0].url`.
- **Stack** and exact code per endpoint: openapi-react-query (`$api.useQuery('get', '/me/state', {})`, key
  `['get', '/me/state', {}]`, `$api.useMutation('post', '/spin')`, type `components['schemas']['def-4']`), @hey-api
  (`getStateOptions()` / `getStateQueryKey()` / `spinMutation()` / `GetStateResponse`, looked up in the generated
  `sdk.gen.ts` + `@tanstack/react-query.gen.ts`; names it has to compute are marked *derived*), plain openapi-fetch.
  Open points: committed types missing schema paths, a client `baseUrl` env var that is unset or misses the base path,
  a generated hey-api client out of sync with the schema.
- **App-wide data**: queries in App / hooks / layouts / models (and where they are mounted) and the `readCache`
  getters → "read it with `getUserInfo()`, never re-query"; GETs without params used by ≥ 2 routes → prefetch + getter.
- **Cache effects** for every mutation × GET: *replace* (same root schema), *upsert by id* (response or its list =
  items of a GET list with an id key), *merge* (root fields with the same name and type; the GET fields left are listed
  as "not returned"), *append* (response `phase1MilestoneId` → GET `claimedPhase1MilestoneIds`) → `setQueryData` code;
  fields named after the action (`/spin` → `spins`), id lists filled from the request (`/streak/{id}` →
  `claimedStreakIds`) and list items whose enum names the action (history `sourceType: 'spin'`, when the response
  names a reward) → `invalidateQueries` code. Same tag / path prefix / the list a request id comes from → "check";
  config endpoints (`/config`, `/params`) are never invalidated. The agent confirms each with the requirement.
- **TODOs** per route (`<Route>` + static imports; layout / modals = "app"), identical markers merged, 2 lines of
  context, top 3 endpoint fields by token overlap (identifiers like `config_Streak` weigh more, mapping.json notes
  less); action TODOs (`POST spin …`, `claim …`) matched to mutations. Each route section lists its actions (TODO
  match, request id read on the route, or path named like the route) with request (where each value comes from),
  response and cache code, then the endpoints it uses — an agent wires a route reading only its section.
- `--probe` (GET only): every endpoint whose required params have a default, through `--host` (default: the schema
  host) with `--cookie` / `$PSD2UI_COOKIE` (never written anywhere); trimmed samples in `samples/<path>.json` and
  mismatches vs the schema (null where not nullable, missing required, extra fields, empty lists).

`verify-api PROJECT --url URL` loads every route (or `--routes`) in Chrome with the cookie on the app origin (calls go
through the dev proxy) and records every request under the base path: params / body / response validated, 4xx/5xx,
unknown endpoints, API calls outside the base path, GETs the code issues on load that were not sent (wrong baseUrl,
dead hook), identical GETs twice in one load, console / page errors, TODOs left. `--actions` (written by the wiring
agent) runs steps per route: `{"click": sel}`, `{"js": code}`, `{"wait": ms}`, `{"expect": "POST /spin"}` (sent,
schema-valid, 2xx), `{"expect_refetch": "GET /me/state"}` (refetched after the last expected mutation),
`{"expect_text": {"selector": s, "changes": true | "equals": v | "contains": v | "equals_field": "GET /me/state spins",
"attr": "data-x"}}`. Routes run 4 at a time (`--jobs`); exit 1 when a route fails.

Birthday event (21 endpoints, 52 TODO groups, 11 mutations): `api --probe` 1.5 s, 9 GETs probed (1 skipped: needs
`uid`); `/spin` → `POST /spin` invalidates `/me/state` (spins) and `/history/reward`, `POST /streak/{id}` merges `spins`
and invalidates `/me/state` for `claimedStreakIds`, `POST /phase1-milestone/claim` appends the returned id. The unwired
site sends no API call (client baseUrl env unset: `GET /me` expected but not sent on every route); after setting it and
wiring the spin balance from `/me/state`, `verify-api` passes 4/4 routes, 4/4 action steps, ≈11 s.

`--actions` also takes a directory of per-route files written by parallel workers (`spin.json` → `/spin`,
`root.json` → `/`, or `{route: [steps]}`); each file starts from a fresh load (`{"reload": true}` is inserted).
Non-repeatable actions (claims) live in `actions/once/` and are run once by the wiring worker only.

Full trial on the birthday site (implement-api skill, 6 Sonnet workers: app-wide data, 4 routes, app modals):
≈ 10 min, workers $2.81; final `verify-api` 4/4 routes green (24 API calls, 3 mutations, 0 schema errors, 0 double
fetch), `tsc` and `vite build` clean; 9 TODOs left with reasons (numbers baked into images, no player image or
streak/cake reward data in the API, rewind image upload needs a capture library).

## Speed and regression

- Render cache `<out>/.cache/render`: re-running `assets` renders only new/changed jobs (1STFCM_WEBPHASE3: cold 27 s,
  re-run 1 s, after an 11-layer split 13/27 jobs rendered).
- Plain jobs skip Photoshop: when everything a job shows is plain pixel / embedded smart-object / shape layers
  (normal blend, no effects, clipping, adjustments, blend-if, smart filters; pass-through/normal groups at 100 %), the
  stored pixels are composed locally (`photoshop: N job(s), M composed locally`). Checked against Photoshop on 8 PSDs:
  max 1–2 levels, worst case 8 alpha levels on 7 edge pixels of a shape; assets stage 16–39 % faster
  (1STFCM_WEBPHASE3 cold 40 s → 17.5 s, FIX 1308 83 s → 65 s, FX SVD 86 s → 61.5 s). `PSD2UI_NO_BYPASS=1` disables it.
- `psd2ui bench A.psd … [--save-baseline F | --baseline F]`: per-stage timings and a reconstruction check (assets
  pasted back vs the Photoshop reference, text masked); exits 1 on regression. `bench/baseline.json` holds 8 PSDs.
- Long Photoshop runs print progress; no new render for `PSD2UI_PS_STALL` s (default 300) is reported as a hang.
- `uv run --group dev pytest` runs the unit tests.

## Accuracy notes

- `--renderer photoshop` (default when installed) is pixel-exact. `--renderer psd-tools` works without
  Photoshop but misrenders some effects/adjustments (≈11% of pixels differed on a real event PSD).
- The composite saved inside a PSD can be stale; `extract` uses Photoshop's live render and says when they differ.
- Blend-mode layers (screen, linear dodge…) exported over transparency cannot match; they are merged
  with what is under them when that is part of the same asset.
- Verification pixel mismatch includes anti-aliasing on text edges; the text table (size, colour, family, dx/dy vs
  the PSD ink box) and the image table (with `--manifest`: the element showing each asset file vs its PSD box, 2px)
  are the precise signals. Repeated texts/icons are paired one-to-one with the nearest copy of the same size.
- In agent mode `FIX.md` lists only counts and problems and points at the round file to copy and edit in place
  (≈1 KB instead of the whole layout pasted back, ≈20 KB on FIX 1308); a round with no problem is marked Clean.

## Figma (skill `create-ui-figma`, no CLI)

Native Figma designs go through the Figma MCP, not through `psd2ui`: `skill/create-ui-figma/SKILL.md` (tokens →
SCSS variables, components with variants → React components, `get_design_context` per frame → flow SCSS, full-res
`get_screenshot` as reference, `psd2ui verify --ref <png> --url <page url>` for the pixel check, read-only `use_figma`
for what the other tools omit: instance rotation). Measured on the `DF_Xmas-2026` desktop main page (native file): one
`ui-worker`, ~10 min, 0.81 % pixel mismatch (anti-aliasing only), 16 `absolute` rules (all real overlaps) vs 24 flex.
A Figma file that is a PSD import (root frames named `*.psd`) is worse than the PSD itself (logo lost, font swapped,
texts ~15 px off, everything absolute): use the PSD.
