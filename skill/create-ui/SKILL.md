---
name: create-ui
description: >-
  Use when given a PSD design (or design assets) and asked to build a new UI feature or screen in this React project. Follows Claude's structured workflow: Read REQUIREMENT.md, generate CSS, analyze & plan, implement persistent header first, then implement pages one by one with modular feature components and px2res. Hardcoded text, no API integration yet.
---

# create-ui

## Overview

Build a new UI from design assets (or PSD) in a structured order: CSS first, then routes/components breakdown, then persistent header, then each page one by one. Always use hardcoded text — no API calls at this stage.

## Workflow

```dot
digraph create_ui {
  "Receive assets / PSD" -> "Step 0: Read REQUIREMENT.md";
  "Step 0: Read REQUIREMENT.md" -> "Step 1: Export Assets & generate-css";
  "Step 1: Export Assets & generate-css" -> "Step 2: Analyze & Plan";
  "Step 2: Analyze & Plan" -> "Step 3: Implement Header";
  "Step 3: Implement Header" -> "Step 4: Implement Pages (one by one)";
}
```

## Step 0 — Read REQUIREMENT.md

If `REQUIREMENT.md` exists in the project root, read it before doing anything else. Extract:
- **Feature overview** — what the screen/event/feature does.
- **Site architecture** — determine if this is a new standalone event replacing the previous event (e.g. Birthday replacing EPL). If so, it must be mounted directly at the root route `/` in `src/App.tsx`, and old obsolete pages/routes must be cleaned up rather than creating an arbitrary subroute (e.g. do NOT bury under `/sinh-nhat`).
- **Screens & states** — list of screens/tabs, their purpose, and all UI states (normal, active, locked, claimed, empty, loading).
- **UX & interaction mechanics** — strictly follow the interaction model specified:
  - *Instagram / Facebook Story slideshow*: segment progress bar at top, tap left zone (prev) / tap right zone (next), auto-advance timer. **Do NOT invent arbitrary pagination buttons** (like "Trước", "Tiếp", "Tổng kết") that do not exist in the design.
  - *Continuous timeline / milestone ribbon*: if a journey or milestone track spans multiple segments (`G1`, `G2`, `G3`) connected by track lines (`l1`, `l2`, `l3`), build it as **1 single continuous horizontal strip ("1 dải UI dài")** with smooth drag-to-scroll, mouse wheel, and navigation arrows. **Do NOT split into separate clickable screens**.
  - *Minigames / spins*: implement interaction canvas/actions as specified.
- **Functional requirements & business rules** — rules that affect UI behavior (conditions to claim, streak count, open dates).
- **Open questions** — flag these to the user before implementing.

Use this context throughout Steps 2–4 to ensure hardcoded text, layout, and component states match the actual business requirements — not just visual mockups.

**If REQUIREMENT.md does not exist**, proceed without it and note the absence in the Step 2 plan.

## Step 1 — Export Assets & Run generate-css

1. **Asset Export (if starting from a PSD)**:
   - If a PSD is provided, export layer assets to `public/images/` using `psd2ui` or Photoshop MCP:
     ```bash
     uv run --project $HOME/Desktop/DEF psd2ui extract <design.psd> --out design/<event>
     uv run --project $HOME/Desktop/DEF psd2ui assets  <design.psd> --out design/<event> --prefix <event>_
     ```
   - Copy exported images into `public/images/`.
   - Ensure the global event background (e.g. `bday_bg.jpg`) is identified and placed in `public/images/`.

2. **Run generate-css**:
   - Run the project script to scan all image assets and generate CSS utility classes in `src/styles/Base.module.scss`:
     ```bash
     npm run generate-css
     # or: bun run generate-css / node tools/style
     ```
   - Each image asset gets a utility class with the `px2res` mixin pattern:
     ```scss
     .bg-example {
       @include px2res(width, 1920);
       @include px2res(height, 1080);
       background: url(/images/example.png);
       background-size: 100% 100%;
     }
     ```
   - **Do not proceed to Step 2 until `Base.module.scss` is updated and saved.**

## Step 2 — Analyze & Plan

Study the reference images and PSD specifications carefully.

### Measuring with Photoshop MCP or PSD Spec
- **If Photoshop MCP is connected**, use tools for exact measurements:
  - `mcp__photoshop__list_layers` → map layer IDs to names
  - `mcp__photoshop__get_layer_properties` → get exact bounds (`left`, `top`, `width`, `height`)
  - `mcp__photoshop__measure_distance` → get gap/margin between layers
- **If PSD spec was extracted**, read exact coordinates, dimensions, font sizes, colors, and layer bounds from `design/<event>/spec.json` and `<unit>/manifest.json`. Never eyeball numbers from screenshots.

### Output a Written Plan Covering:
1. **Routes & Site Structure**:
   - State whether the new event replaces `/` in `src/App.tsx` or adds a subroute.
   - List every route/tab (e.g. `/` for Story, `/challenge`, `/milestone`, `/game`).
2. **Shared Components & Layout**:
   - Persistent Header: Logo, navigation tabs, user info, rules & history buttons.
   - Global Background: Identify root background (`bday_bg.jpg`) to be placed on `body` (`_base.scss`) and root stage (`Home/Style.module.scss`).
   - Modals: Content popups (`ModalRules`, `ModalHistory`, `ModalMission`) and alerts (`showSuccess`, `showError`).
3. **Page-Specific Components & Feature Breakdown**:
   - Break down each page into modular components under `src/components/feature/<FeatureName>/`.
   - Note specific interaction mechanics (e.g. Story progress, continuous ribbon strip, drag-to-scroll).
4. **Key Measurements & Spacing**:
   - Dimensions, padding, gaps, and z-index hierarchy.

Present the plan to the user and get confirmation before coding.

## Step 3 — Implement Header First

Implement the persistent header first since all pages and navigation depend on it.

- **Stacking Context & z-index**:
  - The header must remain visible and accessible on top of ALL tabs at all times.
  - Wrap in `<header className={style.header}>` with `z-index: 500; pointer-events: auto;` (or equivalent high z-index).
  - Child elements (Logo, Nav tabs, Buttons) must have high z-index (`z-index: 501`).
- **Asset Classes & Styling**:
  - Use classes from `Base.module.scss` for icons and backgrounds.
  - Active tab state using `NavLink` or active class toggle.
  - All text is hardcoded (Vietnamese or English as shown in reference).
- **Triggers**:
  - Open rules and history modals via store flags (e.g. `updateState('modalRulesStatus', true)`).
  - No onClick handlers that call APIs — use placeholders or modal open triggers.
- **Wire into layout**:
  - Wire into `src/layouts/Header.tsx` (or `src/layouts/MainLayout.tsx`).
- **Verify**: Confirm the header renders cleanly before starting page implementations.

## Step 4 — Implement Pages (one by one)

Implement each page in the order listed in the Step 2 plan. For each page:

1. **Create the page container**:
   - Under `src/pages/<PageName>/index.tsx` and `src/pages/<PageName>/Style.module.scss`.
   - **CRITICAL**: The `.stage` or root container of child pages/tabs MUST have `background: transparent;`.
   - Never set an opaque `background: #000000;` on child `.stage` elements, as it blacks out the global site background.
   - Child page backdrops (e.g. spin field backdrop) must have `z-index: 1`, keeping them strictly below the header (`z-index: 500`).
2. **Create modular feature subcomponents**:
   - Under `src/components/feature/<FeatureName>/` (one component per file).
   - Examples:
     - `src/components/feature/Rewind/RewindStory.tsx` + `RewindProgress.tsx` + slide components
     - `src/components/feature/Milestone/MilestoneTrack.tsx` + `MilestoneTrack.module.scss`
     - `src/components/feature/Challenge/DailySpin.tsx` + `StreakTrack.tsx`
3. **Add route in `src/App.tsx`**:
   - Mount under `MainLayout` or root router.
4. **Use hardcoded data arrays**:
   - Model lists, cards, milestone tracks with local hardcoded arrays + `.map()`.
   - Mark API integration spots with `// TODO: replace with API`.
5. **Verify and test**:
   - Confirm the page renders without errors and interactions work before proceeding to the next page.

## Measuring with Photoshop MCP

When Photoshop is connected (`mcp__photoshop__get_document_info` returns successfully), always prefer measured values over visual estimates.

| Need | Tool | Key fields |
|---|---|---|
| Layer list + IDs | `list_layers` | `id`, `name`, `bounds` |
| Position & size | `get_layer_properties` | `bounds.left/top/width/height` |
| Gap between two layers | `measure_distance` | `horizontal_gap`, `vertical_gap`, `margin` |

**Overlapping layers:** `measure_distance` returns negative gaps + a `margin` object — use `margin.left/top/right/bottom` for the inset distances.

Convert all measured px values to `px2res` calls in SCSS:
```scss
// measured: left=734, top=355, width=424, height=421
.giftbox {
  @include px2res(left, 734);
  @include px2res(top, 355);
  @include px2res(width, 424);
  @include px2res(height, 421);
}
```

## Rules

- **No API calls.** Hardcoded JSON/arrays; mark integration spots with `// TODO: replace with API`.
- **Preserve Site Background.** Global background belongs to root layout/body (`_base.scss` and `Home/.stage`). All subcomponents and child tabs must use `background: transparent;` on `.stage` (never solid `#000000`).
- **Header Always On Top.** Persistent header must have high z-index (`z-index: 500+`). Child screen backgrounds must stay at `z-index: 1`, preventing navigation from being obscured.
- **Continuous Ribbons.** Multi-segment milestone/timeline tracks (`G1`, `G2`, `G3` with `l1`, `l2`, `l3`) must be built as **1 continuous horizontal scroll strip** (`overflow-x: auto;`, drag-to-scroll, wheel scroll, arrow navigation), NOT fragmented click-to-swap screens.
- **Strict Interaction Fidelity.** Follow `REQUIREMENT.md` interaction models strictly (e.g. Story progress bars + tap zones). Never invent artificial controls (like "Trước", "Tiếp", "Tổng kết" buttons) that do not exist in the design.
- **Mount at Root `/` When Replacing Events.** When building an event site that replaces the previous event, mount at `/` in `src/App.tsx` and retire obsolete event code; never bury the new event under an arbitrary subroute.
- **CSS via modules.** Never use inline styles for layout; use `*.module.scss` with `@include px2res(prop, N)`.
- **One component per file.** Keep components modular under `src/components/feature/<FeatureName>/`.
- **Image assets must exist.** Never reference an image path that isn't in `public/images/`.

## Common Mistakes

| Mistake | Fix |
|---|---|
| Skipping `generate-css` and hardcoding image paths | Always run `npm run generate-css` first so classes exist in `Base.module.scss` |
| Subcomponents hiding global background | Remove `background: #000000;` on subcomponent `.stage`; use `background: transparent;` |
| Child screen background covering header | Wrap header in `<header>` with `z-index: 500;`, set child `.screen-bg` to `z-index: 1` |
| Splitting continuous ribbon into separate screens | Build as 1 continuous horizontal strip (~4000-5000px) with scroll/drag and arrow navigation |
| Inventing artificial pagination buttons ("Trước", "Tiếp") | Follow `REQUIREMENT.md` UX (Instagram Story top progress bars + tap left/right zones) |
| Putting a new event under an arbitrary subroute like `/sinh-nhat` | Mount directly at root `/` in `src/App.tsx` and clean up obsolete event code |
| Implementing all pages before testing header | Finish header, confirm render and tab switching, then start pages |
| Using API data before hardcoded version works | Hardcode first, mark `// TODO: replace with API` |
| Eyeballing spacing from screenshots | Use Photoshop MCP `measure_distance` or `spec.json` bounds |
| Using `horizontal_gap`/`vertical_gap` for overlapping layers | Use `margin.*` fields instead — gaps are negative when layers overlap |
