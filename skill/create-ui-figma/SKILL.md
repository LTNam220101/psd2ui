---
name: create-ui-figma
description: >-
  Use when given a Figma design URL (figma.com/design/…, node-id) and asked to build a UI feature, screen, popup or
  event site in this React project. Reads the design through the Figma MCP (metadata, design context, variables,
  screenshots, assets), builds React + SCSS-module pages with auto-layout as flex, tokens as SCSS variables and Figma
  components as React components, and verifies each frame against its full-resolution Figma screenshot. Not for
  PSD files, and not for Figma files that are a PSD import (use create-ui with the PSD). Hardcoded text, no API yet.
---

# create-ui-figma

## Overview

Figma → UI through the **Figma MCP** (agent mode: you are the model, no API key, no token to paste). Steps 4–6 and all
Rules of the `create-ui` skill apply unchanged (read `skill://create-ui`): route wiring, one `ui-worker` per feature
that builds and verifies its own frames, Modal standard for popups, flow layout, `<img>` vs background, scroll
sections, CSS before images, `px2res` for every size. This skill replaces create-ui Steps 1–3 (PSD extract / assets /
map / build) with the Figma equivalents below.

Run `claude mcp list` once: `figma … ✔ Connected` is required (otherwise ask the user to `/mcp` → authenticate). In
Claude Code the tools are `mcp__claude_ai_Figma__<tool>` (`mcp__plugin_figma_figma__<tool>` for the plugin server);
the names below are the bare tool names.

## Is this the right skill? (30 s)

`get_metadata` on the page. **Stop and use `create-ui` with the PSD** when the file is a PSD import: root frames named
`*.psd`, layers like `Rectangle 3 copy 2`, `Group 7`, `deepix_image…`, no auto-layout, no components. Measured on such
a file: the Figma copy lost the logo, swapped the title font and moved texts ~15 px against the Photoshop render, and
every shape came out as an SVG/PNG with `absolute` coordinates. Figma wins only for **native** designs (auto-layout,
real fills / gradients / strokes, variables, components with variants).

## What the MCP gives (measured) and its limits

| Tool | Use | Limit |
|---|---|---|
| `get_metadata(fileKey, nodeId)` | tree: `id`, name, type (`frame` `instance` `symbol`=component variant `text` `vector` …), x y width height | no styles; a whole page can be >100k chars (saved to a file: parse it, never read it in chat) |
| `get_design_context(nodeId, clientFrameworks=react, clientLanguages=typescript,css)` | React + Tailwind of the node with `data-node-id`, asset URL constants, token list (`main colors`, text styles), component descriptions | over ~150k chars it returns only sparse metadata: call it again on the child ids (one frame / section at a time) |
| `get_variable_defs(nodeId)` | variables of the node (colours, radius, spacing, font sizes) | |
| `get_screenshot(nodeId, maxDimension)` | the reference image; **`maxDimension: 1920`** gives the frame at 1:1 (1920×1080 or 1080×1920) | default is 1024 px: never verify against it |
| `create_session` + `download_assets(nodeId, defaultFormat, defaultScale)` | export of a node and its raw images | returns short-lived URLs (+ curl), saves nothing: `curl` them at once |
| `use_figma(fileKey, sessionId, code, description)` | run Plugin-API code **read-only**: exact `rotation`, unrotated `width`/`height`, anything the other tools omit | needs `create_session` first; never create or modify nodes |
| `search_design_system`, `get_libraries` | library components | |

`get_design_context` returns several content blocks: the code, the **token list** (`main colors`, text styles), the
**component descriptions**, the asset-URL note. Keep every block, not only the long one. Large results are written to
a file by the harness (path in the error text): parse with a script, do not read them in chat.

## Step 0 — Inventory (main agent, ~2 min)

1. `get_metadata` on the page (`0:1` or the page id from the URL). Parse the tree with a script and list the top-level
   nodes with size and node count. Classify:
   - **desktop frames** (1920×1080) = pages / states; **mobile frames** (1080×1920 = the template's
     `$mobileWidth × $mobileHeight`); **modal frames** (named *Modal / Popup*); **components** (`symbol` /
     component sets: buttons, tabs, cards, popups, with variants); **assets sheets** (icons, BG image, decoration);
     **ignored** (`OLD`, scratch, empty).
   - Screenshot each page and modal frame at `maxDimension 1920` into `design/<event>/figma/<frame-slug>.png` (the
     verify references) and `curl` them immediately.
2. `REQUIREMENT.md` (create-requirement skill, it also reads Figma links) if it exists: routes, popups, interactions.
   **The Figma frames win over the requirement**: anything the requirement lists that the frames do not show (extra
   controls, filters, search, sections, copy) is dropped, not built; note the cut in the report and in `REQUIREMENT.md`.
3. **All questions to the user once**: which frames to build, how mobile is delivered (see Mobile), the route plan,
   fonts that are not in the project.

## Step 1 — Tokens and fonts (main agent, ~3 min)

`get_variable_defs` on the main frames + the token list of `get_design_context`:
- colours / radius / spacing → SCSS variables or CSS custom properties in the project's `src/styles/utils/_variables.scss`
  (Figma names kept: `color/brand/primary` → `$color-brand-primary`); text styles → SCSS mixins (`font-size`,
  `line-height`, `font-weight`, `letter-spacing` through `px2res`).
- fonts: the family names in the design context → project `@font-face`. Look in google/fonts first (`github.com/google/fonts`,
  `Chakra_Petch:Bold` → `Chakra Petch`, weight 700; `Regular` → 400), then ask for the files; never swap in a
  look-alike. Fonts used only by hidden placeholder text are skipped.

## Step 2 — Components (one worker, `ui-worker`)

Every `symbol` set with variants (Button Primary/Secondary/Disabled × Large/Small, Tab Active/Inactive, Card, Countdown
Box, Popup) → **one React component with props** (`variant`, `size`, `active`, `disabled`) in
`src/components/ui/<Name>/`, styled from the variant frames' design context. Instances in pages use the component, not
copied markup. Take an instance's size from its own className, not the component default: the className **replaces**
the default layout. Asset URLs → `public/images/<prefix><name>.png|svg` (see Step 3).

## Step 3 — Pages: one worker per frame group (parallel, `ui-worker`)

Per desktop frame / modal frame (mobile frames in Step 3b):
1. `get_design_context` for the frame (split by child ids when it is too large). The Tailwind code is **a source of
   numbers and structure, not the output**: convert to semantic markup + SCSS modules.
   - auto-layout (`flex flex-col gap-[..] px-[..] items-center`) → flex / `gap` / `padding` in `px2res(prop, N)`;
   - `absolute` stays absolute only for real overlaps (badge on a card, decoration over content); everything else is
     flow (create-ui Rules);
   - `bg-[var(--color/brand/primary,#f6cf3e)]` → the token variable; gradients / borders / radius / shadows stay CSS
     (never export an image for something CSS draws);
   - `<img>` for content images (`object-fit: contain`), CSS background for decoration; SVG assets stay `.svg`;
   - instances (`<Component mau="Thư" />` style props) → the Step 2 components;
   - **rotation is dropped** from instances: an instance whose width/height aspect differs from its image's aspect (or
     whose box is larger than the artwork) is rotated. Read the exact `rotation` (and unrotated size) of all such
     ids in one `use_figma` call (`figma.getNodeByIdAsync(id)` → `node.rotation`, `node.width`, `node.height`), then
     `transform: rotate(-<deg>deg)` (Figma rotation is counter-clockwise) around the node's centre, with the
     unrotated size; never fit angles from a screenshot;
   - **strokes sit inside the box in Figma, `border` adds to it in CSS**: draw the stroke as `box-sizing: border-box`
     border or an inset overlay (`::before { inset: 0 }`) so the size stays the Figma size;
   - fractional `inset-[3.29%_0.31%…]` → px from the parent's size; `bg-[100%_…]` crops → `background-size/position`
     in `px2res` numbers; `aspect-[w/h]` + `flex-[1_0_0]` → `aspect-ratio` + `flex: 1 0 0` + `min-height: 0`;
   - `px2res(prop, …)` takes numbers and quoted strings only: `px2res(box-shadow, 'inset', 1, 1, 0, 0, 'rgba(0,0,0,.25)')`,
     blur as `px2res(--blur, 2)` + `filter: blur(var(--blur))`, borders as width + style + colour declarations;
   - placeholder texts (a 7 px "Action details" label, hidden layers) are not in the screenshot: leave them out.
2. Assets: `get_design_context` already lists the URL of every image / SVG it uses (`const imgX = "…"`): `curl` those
   at once into `public/images/` with the event prefix (the extension in the URL can lie: a `.png` URL may be a JPEG —
   check with `file`, store the real extension; keep identical files once by hash). `create_session` +
   `download_assets` (`defaultScale 2` for artwork that must stay sharp) only for a node that has no URL constant.
3. Interactive things as `<button>` / `<a>`; lists → hardcoded array + `.map()` with `// TODO: replace with API`;
   scroll sections really scroll (look for a scrollbar component / frames taller than their parent in the metadata).
4. **Verify**: dev server running, then

```bash
psd2ui verify --ref design/<event>/figma/<frame>.png --url http://localhost:5173/<route> --out design/<event>/verify/<frame>
```

   No `DIR` and no `--route` (a positional DIR forces PSD unit mode: "needs --unit"); the route goes in `--url`.
   `--ref` alone gives pixel mismatch, `diff.png`, `compare.png` and per-region crops — no text / image checks, so check
   texts against the design context: content, size, colour, font. The page must fill exactly 1920×1080 at that
   viewport; the default stage selector is `#main-body` / `.stage` (hashed CSS-module names fall back to the
   viewport), otherwise pass `--selector '[class*=_stage_]'`. Nothing may sit above the page: mount the new route
   outside the old event's bootstrap / `MainLayout` (an old login alert made the first measurement 71 %). Fix and
   re-verify until the remainder is explained (anti-aliasing, fonts, animations). Popups: open them, `--selector` of the modal.

## Step 3b — Mobile frames (1080×1920)

The template defines `px2mb(prop, N)` (1080×1920 stage) next to `px2res` but no project uses it and it defines no
switch: **ask in Step 0**. Default if the user says "as you see fit": mobile rules in the same module under
`@media (max-width: 768px)` using `px2mb`, and mobile-only structure (different layout, e.g. bottom tab bar) as a
separate component chosen with that breakpoint. Mobile is a different layout, not a scaled desktop: build it from its
own `get_design_context`. Verify with a Playwright capture at viewport 1080×1920 passed as `--shot`
(`verify` has no viewport-size flag for the primary capture).

## Step 4–6 — As create-ui

Header/layout merge, routes, popup flags, feature workers loop (build → verify → fix), `verify` of every frame,
`tsc` + build, final report. The report adds: frames built, frames skipped and why, components created, tokens added,
what could not be matched.

**Before the final verify, prune the assets** the pages do not use (Figma assets were downloaded at once, including
ones that became CSS or were never placed): `psd2ui prune --project . --prefix <event prefix>` lists the
`public/images/<prefix>*` files nothing in `src/` references (dynamic paths and the `Base.module.scss` import are
respected); read the list, then add `--apply` (runs `generate-css`). Run it again after `implement-api`.

## Rules

- **Native designs only**; PSD-import files → create-ui with the PSD.
- **Numbers come from the MCP** (`get_design_context` / `get_variable_defs` / `get_metadata` / read-only `use_figma`),
  never from a screenshot; what no tool returns (rotation of instances) is read with `use_figma`.
- **References are full-res** (`maxDimension 1920`), fetched once and kept in `design/<event>/figma/`.
- **Tokens before values**: a colour / radius / text style that is a Figma variable is an SCSS variable, not a literal.
- **Components, not copies**: variants → one component with props.
- **Large MCP results are parsed by script**, never pasted into the context; split `get_design_context` by child ids.
- **Short-lived asset URLs**: download immediately; never store them in code.
- All create-ui Rules (flow layout, `<img>`/background, scroll, CSS before images, `px2res`, Modal standard).
- **Font size ≥ 20**: `@include px2res(font-size, N)` with N ≥ 20 only; a smaller Figma text size is raised to 20 and its
  box adapted (ellipsis / wrap / wider), because on mobile the scaled stage would drop it below the minimum displayable
  size (~8 px) and the browser falls back to the body size (24 px).
