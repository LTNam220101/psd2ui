---
name: implement-api
description: >-
  Use after create-ui, when asked to wire real API calls into an event site built with hardcoded data — i.e. to
  resolve the `// TODO: replace with API` markers ("implement API", "nối API", "thay hardcode bằng API thật").
  Combines REQUIREMENT.md, the built UI and the OpenAPI schema (request AND response of every endpoint), reconciles
  caches after every action (setQueryData when the response has the data, invalidateQueries otherwise), and checks
  the result against the real dev server.
---

# implement-api

## Overview

The deterministic part is done by the `psd2ui` CLI (`~/Desktop/DEF`, README "API"): it reads the schema (request
and response of every endpoint), the project's client stack, the queries already issued app-wide, every TODO marker,
and computes for each action which cached queries its response updates and which must be refetched. It writes one
`API_PLAN.md` organised per route. Agents only make the judgement calls (which TODO is which field, what the
requirement says an action changes) and write the code. **Never invent an endpoint or a field**: if the schema has
nothing for a TODO, it stays a TODO and goes in the report.

```bash
P2U="uv run --project $HOME/Desktop/DEF psd2ui"
```

Inputs (ask once, at the start, for whatever is missing): `REQUIREMENT.md`, the UI built by create-ui, the dev host
and a **session cookie** of a test account (export it as `PSD2UI_COOKIE` for this session — never write it to a file,
the repo, a mock or a report). The runtime check calls the real dev server and runs each action once on that account.

Same orchestration as create-ui: the main agent reads only the requirement, `API_PLAN.md` overview, worker reports and
`verify-api` summaries; **every worker is the `ui-worker` agent** (Sonnet), one per route; all open questions go to the
user in one message.

## Step 1 — Types and plan (main agent, ~2 min)

1. Regenerate the client types from the schema with the project's own script (`pnpm generate-openapi`, or
   `openapi-ts` for hey-api projects). `npx tsc --noEmit` → keep the list of pre-existing errors.
2. Plan:

```bash
PSD2UI_COOKIE='…' $P2U api . --design design/<event> --probe
```

`design/api/API_PLAN.md` (+ `api.json`, `samples/`), ~2 s: per route, the TODOs with their best endpoint fields,
the actions with request (params/body and where each value comes from), response, and the cache effects with the
exact code for the stack; app-wide getters to add; probe results (real GET samples, mismatches vs schema — e.g. a
field the schema says is required but the server returns null: handle it). **Fix every "Open points" item first**
(committed types missing schema paths → regenerate; the client `baseUrl` env unset or missing the schema base path,
e.g. `VITE_APP_API_URL=/api/app` — otherwise no request is even sent).

3. Decide what the plan cannot: for each TODO pick among the top-3 candidates using the requirement (scores are only
   hints; design-only names like `rewind.daysTogether` score low) or "no endpoint"; for each action read the
   requirement and confirm what it changes (e.g. a spin consumes a spin: `/me/state.spins`), so the cache rule is right:
   - the response contains the changed data → `queryClient.setQueryData(key, old => …)` (merge the returned fields,
     upsert the returned item by id — exactly what the plan says);
   - the action changes data the response does not return → `queryClient.invalidateQueries({ queryKey: key })`;
   - both can apply to one action (merge what came back, invalidate the rest);
   - "check" lines in the plan are questions to settle with the requirement; config endpoints are never invalidated.
4. Ask the user once: unresolved TODOs, actions whose effect the requirement does not state, schema gaps.

## Step 2 — App-wide data (main agent or one worker)

Data used by several routes (`/me`, `/me/state`, `/config`, params) is queried once at the app root and read
everywhere through `src/models/<Domain>.ts` getters on the cache (create-config rules: types derived from the schema,
`readCache` key identical to the query key, plural getter + singular finder, one flat file per domain, no network call
in models). Add the prefetches the plan suggests to `App.tsx` (or the existing auth hook) and the getters. Pages never
re-query app-wide data.

## Step 3 — One worker per route + one for the app layout (parallel, `ui-worker`)

Dispatch them together with the Step 2 worker (give them the getter names as a contract): one per route section of
the plan, and one for the "App layout" section (header data, modals: history with cursor pagination, missions, reward
list, rules) — otherwise nobody owns the shared modals.

Give each worker its route's section of `API_PLAN.md`, the files it owns (its feature dir and page), the getters from
Step 2, the requirement section, your decisions from Step 1, the rules below, and this loop:

1. **Reads**: replace each hardcoded value / array marked `TODO: replace with API` with the getter (app-wide data) or
   the page query from the plan (`$api.useQuery('get', path, init)` / hey-api `useQuery(xxxOptions(...))`), mapping
   the response fields onto the existing UI data shape. Paginated lists (cursor) use the plan's params. Remove the
   hardcoded data and the TODO comment once it is backed by real data.
2. **Actions**: wire each button/handler to the mutation from the plan with the request body/params it lists (values
   from the UI state, ids from the config items). On success apply the plan's cache effects (setQueryData /
   invalidateQueries) and show the result with the project's alert/popup (e.g. the generated alert call with the
   returned reward). Disable the control while pending (`isPending`) and when the requirement says it cannot be used
   (no spins, already claimed, locked by date). Errors go through the project's existing handling (fetch middleware
   toast / `showError` with `config.errors[code]`) — do not add a second one.
3. **Edge cases from the requirement and the probe**: empty arrays, null images/names, dates in the future/past,
   limits (claim once, daily caps), user not logged in.
4. **Actions file** for the check: `design/api/actions/<route>.json` (`root.json` for `/`; a step list), e.g.
   `[{"click": "[data-testid=spin-btn]"}, {"expect": "POST /spin"}, {"expect_refetch": "GET /me/state"},
   {"expect_text": {"selector": "[data-testid=spin-count]", "equals_field": "GET /me/state spins"}}]` (`changes`,
   `equals`, `contains`, `attr`; `{"js": …}` / `{"wait": ms}` to reach a state). Each file starts from a fresh load.
   Actions that cannot be repeated on the account (claims, one-time rewards) go in `design/api/actions/once/<route>.json`:
   run them once in your own check (`--actions design/api/actions/once`), then keep only their load/read checks in the
   main file — the final check would fail on an already-claimed item. Never include actions the user marked as not to
   run.
5. `npx tsc --noEmit` (no new errors), then:

```bash
PSD2UI_COOKIE='…' $P2U verify-api . --url http://localhost:5173 --routes <route> --actions design/api/actions
```

   Fix every failing row (4xx/5xx, request/response not matching the schema, unknown endpoints, calls outside the base
   path, GETs expected on load but not sent, a mutation whose invalidated query is not refetched, a double fetch,
   page errors, TODOs left) and re-run until clean. Report: TODOs
   wired / left (with reason), actions and their cache effects, verify-api numbers.

## Step 4 — Final check (main agent)

`PSD2UI_COOKIE='…' $P2U verify-api . --url http://localhost:5173 --actions design/api/actions` (every route, 4 at a
time; `design/api/verify/report.md`) and `tsc` + build. The report lists, per route: what is
live, each action with its request, response and cache effect, TODOs left with the reason, schema/server mismatches
found by the probe, open questions.

**Then prune the images the API data replaced** (hardcoded rewards, avatars, icons that are now `item.image`):
`$P2U prune --project . --out design/<event>` (PSD) or `--prefix <event prefix>` (Figma) lists the installed images
nothing references any more; read it, then `--apply`, and re-run `verify` for the routes you touched.

## Rules

- **Never invent an endpoint or field.** Schema first; nothing there → TODO stays, reported.
- **Read both sides.** A request is built from the schema's params/body (required fields, types); a response is
  consumed field by field as the schema and the probe show it (nullable, empty).
- **Every action reconciles the cache**: setQueryData for what the response returns, invalidateQueries for what it
  changes but does not return. Never leave a query stale after a write; never refetch what the response already gave.
- **No double fetch.** App-wide data through model getters; one query per endpoint+params.
- **Query keys are exact**: the same key the query was issued with (`['get', path, init]` for openapi-react-query, the
  generated `xxxQueryKey()` for hey-api).
- **Data sourcing only.** Keep the create-ui markup, classes and layout; change data, handlers and disabled/loading
  states. API rows render with `.map()` inside the existing list wrapper (flow + `gap`, never absolute copies); a list
  that can grow stays inside its scroll container (fixed size + `overflow: auto`, or the modal's `haveScroll`); API
  images go in the `<img>` (`src={item.image}`, `object-fit: contain`), never in a CSS background.
- **The cookie is a secret**: environment only, never in files, commits, mocks or reports.

## Common mistakes

| Mistake | Fix |
|---|---|
| Re-querying `/me/state` inside a page | Getter from `src/models`, prefetched once at the root |
| Merging a mutation response into a query whose shape it does not match | Follow the plan's effect (replace / upsert by id / merge fields) |
| Spin succeeds but the spin counter does not change | The response lacks `spins` → invalidate `/me/state` (or merge if it is returned) |
| Guessing a body field name | Request body from the schema (plan lists it); ids from the config item |
| Treating a nullable field as always present | Handle null/empty as the probe shows |
| Query key `['get','/me/state']` vs `['get','/me/state',{}]` | Copy the key the plan gives |
| Running actions on a real user account | Only the test account cookie; ask before actions that cannot be repeated |
| Writing the cookie into `.env`, mocks or the report | `PSD2UI_COOKIE` in the shell only |
