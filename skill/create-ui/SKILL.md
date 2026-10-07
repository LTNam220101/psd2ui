---
name: create-ui
description: >-
  Use when given a PSD design (or design assets) and asked to build a new UI feature, screen or event site in this
  React project. Runs the psd2ui pipeline: exact Photoshop asset export, PSD layer/text spec, REQUIREMENT.md ↔ design
  mapping, a generated and pre-checked Flexbox/Grid layout that you refine, React + SCSS (px2res), verified against the
  PSD render. Popups (Modal / sweetalert) are out of scope: the team builds them by hand. Hardcoded text, no API yet.
---

# create-ui

## Overview

PSD → UI is automated by the `psd2ui` CLI (`~/Desktop/DEF`, see its README). It exports every asset with Photoshop's
own renderer, reads exact coordinates and text styles from the PSD layer tree, maps the design to REQUIREMENT.md,
**generates a first layout that already matches the PSD** (exact boxes, text placed with the real font metrics) and
diffs every layout against the PSD render. **You are the model**: the CLI writes task files (`MAPPING_TASK.md`,
`layout/TASK.md`, `layout/FIX.md`), you write the answers, `--check` verifies them. No API key is needed; never pass
`--model` unless the user asks for an unattended API run.

Never eyeball measurements from a screenshot or a PNG export: every number comes from `spec.json` /
`manifest.json` / the generated draft, and "done" means the verify report is clean. Always hardcoded text, no API calls.

Run the CLI from the project root:

```bash
P2U="uv run --project $HOME/Desktop/DEF psd2ui"
```

## Orchestration — keep the main agent small (time + cost)

An event build is 1–2 h of agent work; most of the cost is the main conversation re-reading its own context on every
turn (measured: a 600–700K-token main context cost ~$0.14 per turn and $17.5 of a $45 run in the verify loop alone).
So the main agent **orchestrates and delegates**; workers start with a fresh, small context:

- **Main agent reads only**: REQUIREMENT.md, reference images it needs for decisions, tool logs, and worker reports.
  It never reads `spec.md`, `MAPPING_TASK.md`, manifests, `TASK.md`, `FIX.md`, verify reports or round files itself.
- **Workers** (one per slice, in parallel). **Every worker — mapping, layout, feature, verify/fix — is dispatched as
  the `ui-worker` agent** when the harness has it (omp: `~/.omp/agent/agents/ui-worker.md`, Sonnet). Never pick the
  default/`task` (Opus) worker for these slices; only re-dispatch a slice to it after a `ui-worker` failed it twice,
  and say so in the plan. (Measured: 5 feature workers on Opus cost $25 of a $36.65 run.)
  - Step 2: one mapping worker (corrects the prefilled `mapping.json`, runs `map --check`).
  - Step 4: one layout worker per page unit (small screen states may share). No popup units: they are built by hand.
  - Step 6.4: one **build** worker per page/feature: builds it, runs `tsc`, adds `units[u].open` for its states
    (below), and stops — it does **not** run the verify loop.
  - Step 6.6: one **verify/fix** worker per page (or group of small states), dispatched fresh after the build workers finish,
    with only the `verify --unit` commands of its units and the files it may edit.
  - Give each worker the full slice: files it owns, the exact check command, the acceptance ("Clean" /
    verify table with no unexplained issue), the project rules below. Workers report numbers, not prose.
- **Batch re-cuts**: collect every `split` / `title_` change first, then run `assets` once; `install` then updates
  the changed images itself. Never loop "split one layer → re-cut → check".
- Long commands (assets, layout, verify all) run in the background; wait for their result instead of polling.

## Workflow

```dot
digraph create_ui {
  "Step 0: Read REQUIREMENT.md" -> "Step 1: extract + assets";
  "Step 1: extract + assets" -> "Step 2: map requirement";
  "Step 2: map requirement" -> "Step 1: extract + assets" [label="split layers"];
  "Step 2: map requirement" -> "Step 3: plan + review with user";
  "Step 3: plan + review with user" -> "Step 4: layout (draft -> refine, --check)";
  "Step 4: layout (draft -> refine, --check)" -> "Step 4: layout (draft -> refine, --check)" [label="FIX.md"];
  "Step 4: layout (draft -> refine, --check)" -> "Step 5: react + install + generate-css";
  "Step 5: react + install + generate-css" -> "Step 6: header first, then pages, verify";
  "Step 6: header first, then pages, verify" -> "Step 6: header first, then pages, verify" [label="fix until clean"];
}
```

## Step 0 — Read REQUIREMENT.md

If `REQUIREMENT.md` (create-requirement skill) exists in the project root, read it before anything else. If it does
not, ask whether there are requirement sources (Google Sheets / Figma) and run create-requirement first; otherwise
proceed and note the absence in the Step 3 plan. Extract:
- **Feature overview** — what the screen/event/feature does.
- **Site architecture** — is this a new standalone event replacing the previous one (e.g. Birthday replacing EPL)? Then
  it is mounted directly at `/` in `src/App.tsx` and the obsolete event pages/routes are cleaned up — never buried under
  an arbitrary subroute (e.g. NOT `/sinh-nhat`).
- **Screens & states** — every screen/tab, its purpose, all UI states (normal, active, locked, claimed, empty, loading).
- **UX & interaction mechanics** — follow the specified model strictly:
  - *Instagram / Facebook Story slideshow*: segment progress bar on top, tap left zone (prev) / right zone (next),
    auto-advance timer. **Do NOT invent pagination buttons** ("Trước", "Tiếp", "Tổng kết") that are not in the design.
  - *Continuous timeline / milestone ribbon*: segments (`G1`, `G2`, `G3`) joined by track lines (`l1`, `l2`, `l3`) are
    **one continuous horizontal strip ("1 dải UI dài")** with drag-to-scroll, mouse wheel and arrow navigation —
    **never separate clickable screens**.
  - *Minigames / spins*: implement the interaction as specified.
- **Functional requirements & business rules** — conditions to claim, streaks, open dates, disabled states.
- **Open questions** — flag them to the user before implementing.

## Step 1 — Extract and export

```bash
$P2U extract <design.psd> --out design/<event>
$P2U assets  <design.psd> --out design/<event> --prefix <event>_
```

- Photoshop must be installed; the CLI drives it itself (no plugin/MCP) and never modifies the user's open document.
  If it reports that Photoshop is not responding, a dialog is open in Photoshop or another script is running.
- The mapping worker (Step 2) reads `design/<event>/<screen>/spec.md` (layer tree, `#id`s, text styles); the main
  agent only looks at `reference.png` (+ `sections/` crops when needed).
- Each `design/<event>/<unit>/manifest.json` is one component: the screen, plus every large hidden group (popups, other
  tabs/pages) as its own unit with its own `reference.png`.
- `--prefix` keeps generic names (`bg`, `user`, `art`) from clashing with existing `public/images`. Re-running
  `assets` is cheap: only new/changed renders go to Photoshop.

## Step 2 — Map the requirement to the design

```bash
$P2U map design/<event>            # writes MAPPING_TASK.md + a prefilled mapping.json (first run only)
```

The first run prefills `design/<event>/mapping.json` with deterministic guesses, each with a `note` explaining it
(component names, roles, header per page unit, lists, dynamic-looking texts, `"background": "cover"`). **Delegate this
step to one mapping worker**: it reads MAPPING_TASK.md (the requirement is referenced by path, not pasted), opens
every unit's reference image, then **corrects and completes** that file with the requirement **by editing it in
place** (never rewrite the whole JSON)
(rename components, fix roles, remove static texts flagged as dynamic, add `requirement_screen`, triggers, split,
animations, questions) and delete the `_prefilled` key. It is never overwritten once it exists. Check the known weak
spots of the guesses first: static texts containing numbers ("+10", "1 triệu trận") flagged as `elements`, every hidden
in-page state guessed as `tab`, carousels drawn in perspective not detected as `lists`, alerts of baked art defaulting
to `success`. The fields:
- `units`: component names, route, `role`:
  - `screen` / `tab` / `page` → a page component;
  - `modal` (content popup: rules, history, missions, reward lists) / `alert` + `alert_type` success|error|confirm
    (claim success, error, login required, confirm): **only to mark them** — popups are built by hand by the team,
    and with `"popups": "manual"` (the default, keep it) layout, react and `verify --unit all` skip these units and
    every state drawn inside them;
  - `trigger` for popups/tabs (what opens them): the page element that opens a popup still gets built (Step 6.4).
- `elements` (`field`): content that comes from data (user name, counters, dates, rewards, progress, statuses).
- `lists`: instances of one repeated item (missions, rewards, ranking rows, story slides, milestone nodes).
- `split`: dynamic/interactive things merged into a bigger artwork (the task lists the inner layer ids), plus
  decorations that must move on their own. Use `{"id": <layer>, "name": "reward"}`.
- `animations`: the motion plan (presets + role defaults are listed in the task); requirement effects first.
- `header`: the persistent site header, one group id per page unit (`{"<unit>": "g426"}`). `react` turns it into one
  shared `Header` component and removes it from every page.
- `background`: `cover` (default: the event background also fills the screen around the 16:9 stage) or `fit` (only
  when the design/requirement says it must stay inside 1920×1080).

```bash
$P2U map design/<event> --check    # validates ids/presets/roles, prints questions
```

If `split` is not empty, re-run Step 1's `assets`, then `map --check` again and add the newly cut images
(e.g. `<event>_reward_2`) to `elements` / `lists` / `animations`.

## Step 3 — Plan and review with the user

Write a plan and get confirmation before Step 4:
1. **Routes & site structure** — does the event replace `/` (and which obsolete code goes), every route/tab
   (e.g. `/` Story, `/challenge`, `/milestone`, `/game`).
2. **Shared layout** — persistent header (logo, nav tabs, user info, rules/history buttons), the global event
   background (goes on the root: `#main-body` / `body` in `_base.scss`), and the list of popups (built by hand: only
   their opening buttons are in scope).
3. **Per page** — components under `src/components/feature/<Feature>/`, interaction mechanics (Story, continuous ribbon,
   drag-to-scroll, spins), dynamic fields and lists, motion plan.
4. **From the pipeline** — per unit: images / HTML texts / CSS boxes / SVGs, missing fonts, manifest warnings (blend
   modes), and the mapping `questions` (design ↔ requirement gaps). Stylised titles that must stay images → `title_`
   layer prefix + re-run `assets`.

Add any missing font files to `public/fonts` + `_fonts.scss` **before** Step 4: the draft places text with the font's
metrics, so a font added later means regenerating every draft (it happened three times in one run).

## Step 4 — Layout (generated draft → you refine)

```bash
$P2U layout design/<event> --project .
```

For every page unit (screen/tab/page) this writes `layout/TASK.md` **and a generated draft `layout/llm/round_0.md`,
already checked** (`layout/FIX.md`, `verify_r0/`): exact boxes, PSD groups as containers, evenly spaced rows/columns
as flex, text placed with the font's real metrics, `data-field` / `data-list` / motion from the mapping. It typically
has 0 text issues and a few % pixel mismatch (anti-aliasing). Your job is the structure, not the numbers:
- semantic BEM names and components; flex/grid for real rows, columns and lists (keep `data-list` items identical);
- `<button>` / `<a>` for interactive things; the continuous ribbon as one horizontal strip, Story slides as a list;
- keep measured positions (copy numbers from the draft, never re-estimate).

**One layout worker per unit** (parallel) writes the improved version to `layout/llm/round_1.md` and checks it:

```bash
$P2U layout design/<event> --project . --check --unit <unit>
```

Warped text is already cut as an image and rotated/skewed text carries its CSS `transform` from the draft: keep both.

`FIX.md` is short: counts, only the problems (text: data-psd + dx/dy; image: id, file, class, PSD box → page box),
then either **Clean** or the next step. To fix, copy `round_<n>.md` to `round_<n+1>.md` and edit only the listed rules
in place (do not rewrite the file), then `--check` again until it says Clean. Look at `verify_r<n>/compare.png`,
`regions/*.png` when a problem is unclear. Do not add `--motion` to the loop: motion problems are checked every round;
`--motion` also records a GIF (+12 s per check, 4.6 s → 16 s) — use it once at the end if the animation must be seen.
Popup units are skipped (built by hand). `--no-motion` only if the user wants a static page.

## Step 5 — React + install

```bash
$P2U react   design/<event>              # component names from mapping.json
$P2U install design/<event> --project .
npm run generate-css                      # or: bun run generate-css / node tools/style
```

- Pages → `src/pages/<Component>/` (`index.tsx` + `Style.module.scss`, px2res). Assets → `public/images/` (existing
  files are kept unless `--force`).
- Header (mapping `header`) → `src/layouts/Header.tsx` + `Header.module.scss`: `<header>` at its stage position,
  `z-index: 500`, removed from the pages. The project's existing `Header.tsx` is kept unless `--force`.
- Event background (the main screen's) → a `// psd2ui:background` block in `_base.scss`: exact on `#main-body`, and
  by default (`"background": "cover"` in mapping.json) the same image covers the whole screen on `body`, so non-16:9
  screens show no grey bands. `"background": "fit"` keeps it inside 1920×1080 (special backgrounds; the user handles
  those). Pages with the same background get `.stage { background: transparent }`, pages with their own backdrop
  keep it.
- Popups are not generated (`"popups": "manual"`); nothing is written to `src/components/Modal/` or `_modal.scss`.
- Mapped `field` / `list` elements carry `{/* TODO: replace with API: … */}`.
- `generate-css` refreshes `Base.module.scss` with the new images.

## Step 6 — Wire into the app: header first, then pages, then verify

1. **Header first** (every page depends on it): `react` wrote one `design/<event>/react/layout/Header.tsx` +
   `Header.module.scss`. The project already has `src/layouts/Header.tsx`, so `install` keeps it (it only overwrites
   with `--force`, which also overwrites pages and images): merge by hand — replace the old header's markup/styles with
   the generated ones, keep its logic (user name, event dates, existing store flags that open popups), and
   delete the old header styles it no longer uses. Turn the tabs into `NavLink`s: the header is taken from the first
   page unit, so the active-tab look of the other units (their own menu art) becomes the route-driven active class.
   Never API calls. Confirm it renders above every page and switches tabs.
2. **Global background**: the `react` log says `(background on #main-body)` for every page that shares the event
   background (their `.stage` is transparent) and `(own backdrop on .stage)` for pages with their own; the
   `// psd2ui:background` block in `_base.scss` covers `#main-body` and, with `cover`, the whole `body`. Child backdrops
   (e.g. a spin field) stay at `z-index: 1`, below the header.
3. **Routes**: add them in `src/App.tsx` under `MainLayout`; a replacing event is mounted at `/` and the obsolete event
   pages/routes are removed.
4. **Pages, one build worker each** (parallel, `ui-worker`): split into components under
   `src/components/feature/<Feature>/` (one component per file, keeping the generated class names and SCSS); turn
   each `data-list` block into a hardcoded array + `.map()` and each `field` TODO into a value from that array (keep
   the `// TODO: replace with API` markers). Build continuous ribbons as one strip (`overflow-x: auto`, drag, wheel,
   arrows) and Story slideshows with progress bars + tap zones. Give controls a stable `data-testid` and, for every
   unit of the feature that its mapping `trigger` cannot open by itself (story slides, scroll positions, in-game
   states), add `units[<unit>].open` to `mapping.json`, e.g.
   `{"route": "/", "steps": [{"click": "[data-testid=story-next]", "times": 3}]}` or
   `{"route": "/milestone", "steps": [{"js": "window.__debug.ribbonTo('g2')"}]}` (`steps`: selector,
   `{"click", "times"}`, `{"js"}` — idempotent, re-run after each viewport resize —, `{"wait"}`).
   The build worker stops after `tsc` passes; it does not verify. The main agent owns shared
   files (`App.tsx`, store, `Header.tsx`) and wires them before dispatching.
5. **Popups: not built.** Every element that opens a popup (mapping `trigger`) is a `<button>` with a stable
   `data-testid` and an `onClick` that does nothing yet except a marker for the team:
   `onClick={() => { /* TODO: open popup <unit> (<Component>, <role>) */ }}` — or calls the existing store flag if the
   project already has that popup (e.g. `updateState('modalRulesStatus', true)`). Do not create Modal components,
   `show…()` calls, `_modal.scss` rules or `units[u].open` steps for popups. List the popups and their triggers in the
   final report.
6. **Verify the running app — one verify/fix worker per page or group of small states** (parallel), each looping
   verify → fix → verify until clean. Start the dev server once (main agent), then:

```bash
$P2U verify design/<event> --unit all --url http://localhost:5173 --project . --viewports default  # summary table
$P2U verify design/<event> --unit <unit> --url http://localhost:5173 --project . --viewports default
```

`--unit` derives everything from mapping.json + the manifests: the unit's reference and manifest, its route (or its
parent screen's, or the page its trigger names: "… on /spin") and the clicks that open it, resolved from the mapping
`trigger` (by the image it shows, its class, or its text). `units[u].open` replaces that
resolution with exact steps. If a unit cannot be opened it prints the exact `--click` to add — then add `open` to
mapping.json rather than passing flags each run. Texts mapped as data (`elements`, `lists`) that show other content
in the app are noted as dynamic, not reported. `--unit all` writes `design/<event>/verify/summary.md`; the main agent
reads only that table and dispatches one verify/fix worker per page with problems. Popup units are not in the table
(`--unit <popup>` still verifies one by hand-built popup, for the team, if asked).

The report checks every text (ink box, size, colour, font) and every image (the element showing that file must
have the PSD box within 2px); repeated texts/icons are paired with the copy at their own place. `--viewports default`
repeats the checks at 1366×768, 2560×1080, 2340×1080 and 1024×768 in stage px: a row that is fine at 1920×1080 but
off there is a value that does not scale (raw `px` instead of `px2res`); it also flags texts that wrap differently,
page scrolling, a cut-off stage and flat bands around the stage (background not covering the screen; add
`--background-fit` when the mapping says `fit`). Done = no text, image or viewport issue and no layer with
unexplained mismatch (dynamic data and animation are explained). On tab/page units the header can differ from the
PSD only by the active-tab state: that is explained once the route-driven active class matches the unit's design.

## Rules

- **No API calls.** Hardcoded arrays; mark integration spots with `// TODO: replace with API`.
- **Numbers come from the pipeline.** Positions/sizes from the draft / `manifest.json`, text styles from its `css`.
  Never estimate from a screenshot.
- **Preserve the site background.** Global background on the root layout/body; every child page/tab `.stage` is
  `background: transparent` (never a solid colour).
- **Header always on top.** Persistent header `z-index: 500+`; child screen backgrounds `z-index: 1`.
- **Continuous ribbons.** Multi-segment milestone/timeline tracks are one continuous horizontal scroll strip, not
  click-to-swap screens.
- **Strict interaction fidelity.** Follow REQUIREMENT.md interaction models; never invent controls that are not in
  the design.
- **Mount at `/` when replacing an event**, and retire the obsolete event code.
- **Popups are out of scope.** Do not build Modal components, sweetalert calls or popup styles; build only the
  buttons that open them (TODO marker or an existing store flag). Never turn a popup into a page.
- **CSS via modules for pages**, `@include px2res(prop, N)` for sizes (the react stage already does this); no inline
  layout styles. Class selectors only — tag selectors in a CSS module leak to the whole app.
- **One component per file**, under `src/components/feature/<Feature>/`.
- **Image assets must exist** in `public/images/` — installed by the pipeline, not exported by hand.

## Common mistakes

| Mistake | Fix |
|---|---|
| Exporting assets by hand / measuring with a PNG export | `psd2ui assets` renders exactly; numbers come from `spec.json` / the draft |
| Rewriting the layout from scratch instead of refining the draft | Start from `round_0.md`; change structure and names, keep the numbers |
| Keeping dynamic items inside a merged artwork | `split` in mapping.json (Step 2) + re-run `assets` |
| Passing `--model` inside Claude Code / Codex / omp | Agent mode: write the TASK.md answers yourself, no API key |
| Missing fonts in the report | `--project .` resolves fonts from `_fonts.scss`; add missing font files to `public/fonts` |
| Names clashing with existing images | `--prefix <event>_` on `assets` |
| A popup built as a page / its own module | `role: modal` or `role: alert` in mapping.json; leave it to the team |
| Spending a worker on popup layout or Modal/sweetalert code | `"popups": "manual"`: skipped by layout/react/verify; only the trigger buttons are built |
| Header copied into every page | Set `header` in mapping.json; `react` makes one `src/layouts/Header.tsx` (`z-index: 500`) |
| Child page `.stage` hiding the global background | Remove its background; `background: transparent` |
| Child screen background covering the header | Header `z-index: 500`, child backdrops `z-index: 1` |
| Splitting a continuous ribbon into separate screens | One horizontal strip with scroll/drag and arrows |
| Inventing pagination buttons ("Trước", "Tiếp") | Follow REQUIREMENT.md UX (Story progress bars + tap zones) |
| New event under a subroute like `/sinh-nhat` | Mount at `/` and remove the obsolete event code |
| Implementing all pages before the header works | Header first, confirm render and tab switching, then pages |
| `install --force` to get the new header into an existing project | It also overwrites pages and images: merge `react/layout/Header.tsx` into `src/layouts/Header.tsx` by hand |
| Main agent running the verify/fix loop itself late in a long session | Dispatch one verify/fix worker per page; main reads only `verify/summary.md` |
| Split one layer → re-cut → check → split the next | Collect all split/title changes, run `assets` once, `install` updates the images |
| Copying re-cut images into `public/images` by hand | `install` updates the images it installed earlier and removes ones no longer cut (if unreferenced) |
| Guessing `--selector` / `--click` / `--ref` for a state | `verify design/<event> --unit <unit>` derives them from mapping.json |
