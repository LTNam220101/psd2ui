"""`psd2ui verify-api PROJECT --url http://localhost:5173`: load every route of the running app in Chrome with the
session cookie (requests go through the dev server's proxy to the real API) and check what the wired code really
sends and receives against the OpenAPI schema:

- every request under the schema base path: method, path, query, body, status, response; params / bodies / responses
  validated; 4xx/5xx, unknown endpoints, API calls that miss the base path (wrong client baseUrl), identical GETs
  sent twice in one load (double fetch), console and page errors;
- optional actions per route (written by the wiring agent): click / js / wait steps and expectations — a mutation
  sent with a schema-valid body and answered 2xx, a GET refetched after it (invalidateQueries worked), a DOM text that
  changed;
- `TODO: replace with API` markers still in the route's files.

Writes report.md (summary table per route) + report.json. Routes run in parallel (one browser each)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from . import api
from . import apischema as S
from . import compare

STEP_TIMEOUT = 5000


def parse_cookie(cookie: str | None) -> list[tuple[str, str]]:
    return [(k.strip(), v.strip()) for k, _, v in (p.partition("=") for p in (cookie or "").split(";")) if k.strip()]


def parse_expect(spec: str) -> tuple[str, str]:
    m = re.match(r"\s*([A-Za-z]+)\s+(\S+)\s*$", spec or "")
    if not m:
        raise ValueError(f"expectation {spec!r}: use 'METHOD /path' (e.g. 'POST /spin', 'GET /me/state')")
    return m.group(1).upper(), m.group(2)


def call_matches(call: dict, method: str, path: str) -> bool:
    """A recorded call matches 'METHOD /path' by its schema template ('/streak/{id}') or its concrete path."""
    return call["method"] == method and (call.get("endpoint") == f"{method} {path}" or call["path"] == path
                                         or bool(S.path_regex(path).match(call["path"])))


def check_call(call: dict, eps: list[dict]) -> None:
    """Endpoint + problems of one recorded call (in place)."""
    ep, pp = S.match(eps, call["method"], call["path"])
    probs: list[tuple[str, str, str]] = []
    if not ep:
        call["endpoint"] = None
        probs.append(("error", "", f"unknown endpoint {call['method']} {call['path']} (not in the schema)"))
    else:
        call["endpoint"] = ep["id"]
        probs += [(k, p, m) for k, p, m in S.check_params(ep, pp, call["query"])]
        body = call.get("body")
        if ep.get("_body") is not None and (ep["body"] or {}).get("content_type") == "application/json":
            if body in (None, ""):
                if ep["body"]["required"]:
                    probs.append(("error", "body", "required JSON body missing"))
            else:
                try:
                    probs += [(k, f"body.{p}" if p != "(root)" else "body", m)
                              for k, p, m in S.validate(json.loads(body), ep["_body"])]
                except ValueError:
                    probs.append(("error", "body", "body is not JSON"))
        if call.get("status") and 200 <= call["status"] < 300 and ep.get("_response") is not None \
                and call.get("response") is not None:
            probs += [(k, f"response.{p}" if p != "(root)" else "response", m)
                      for k, p, m in S.validate(call["response"], ep["_response"]) if k != "empty"]
    if call.get("status") and call["status"] >= 400:
        probs.append(("error", "status", f"HTTP {call['status']}: {json.dumps(call.get('response'), ensure_ascii=False)[:160]}"))
    if call.get("failure"):
        probs.append(("error", "network", call["failure"]))
    call["problems"] = [{"kind": k, "path": p, "message": m} for k, p, m in probs]


def double_fetches(calls: list[dict]) -> list[dict]:
    """Identical GETs (path + query) sent more than once during one page load."""
    seen: dict[tuple, int] = {}
    for c in calls:
        if c["method"] == "GET":
            k = (c["path"], json.dumps(c["query"], sort_keys=True))
            seen[k] = seen.get(k, 0) + 1
    return [{"path": p, "query": json.loads(q), "times": n} for (p, q), n in seen.items() if n > 1]


def _record(page, base: str, schema_paths: list[re.Pattern], calls: list, outside: list, lock) -> None:
    def under(path: str) -> bool:
        return path == base or path.startswith(base + "/") if base else True

    def on_response(resp):
        req = resp.request
        u = urlsplit(req.url)
        if req.resource_type not in ("fetch", "xhr"):
            return
        if not under(u.path):
            if any(r.search(u.path) for r in schema_paths):
                outside.append({"method": req.method, "url": req.url, "status": resp.status})
            return
        with lock:
            calls.append({"t": time.time(), "method": req.method, "path": u.path[len(base):] or "/",
                          "query": dict(parse_qsl(u.query)), "body": req.post_data, "status": resp.status,
                          "_resp": resp})

    def on_failed(req):
        u = urlsplit(req.url)
        if req.resource_type not in ("fetch", "xhr"):
            return
        if under(u.path) and u.scheme in ("http", "https"):
            with lock:
                calls.append({"t": time.time(), "method": req.method, "path": u.path[len(base):] or "/",
                              "query": dict(parse_qsl(u.query)), "body": req.post_data, "status": None,
                              "failure": req.failure or "failed"})
        elif any(r.search(u.path) for r in schema_paths):
            outside.append({"method": req.method, "url": req.url, "status": None, "failure": req.failure})

    page.on("response", on_response)
    page.on("requestfailed", on_failed)


def _text(page, sel: str, attr: str | None = None) -> str | None:
    try:
        return page.get_attribute(sel, attr, timeout=2000) if attr else page.inner_text(sel, timeout=2000)
    except Exception:
        return None


def field_value(calls: list, spec: str):
    """'GET /me/state spins' -> `spins` of the latest recorded response of that endpoint (dotted path)."""
    method, path, field = (spec.split(None, 2) + ["", ""])[:3]
    for c in reversed(calls):
        if call_matches(c, method.upper(), path):
            _body(c)
            v = c.get("response")
            for k in [k for k in field.split(".") if k]:
                v = v[int(k)] if isinstance(v, list) and k.isdigit() else (v or {}).get(k) if isinstance(v, dict) else None
            return v
    return None


def run_steps(page, steps: list, calls: list, eps: list[dict], lock, load_end: int) -> list[dict]:
    """Action steps in order. Expectations before any click/js see the load requests; after one, only the calls
    recorded since; `expect_refetch` only calls after the last expected mutation."""
    out = []
    texts = {}
    for st in steps:
        if isinstance(st, dict) and isinstance(st.get("expect_text"), dict):
            sel = st["expect_text"]["selector"]
            texts[sel] = _text(page, sel, st["expect_text"].get("attr"))
    cursor, last_mut = 0, None
    for idx, st in enumerate(steps):
        st = {"click": st} if isinstance(st, str) else st
        res = {"step": st, "ok": True, "detail": ""}
        try:
            if "click" in st:
                cursor = len(calls)
                for _ in range(int(st.get("times", 1))):
                    page.click(st["click"], timeout=STEP_TIMEOUT)
                    page.wait_for_timeout(int(st.get("pause", 300)))
            elif "js" in st:
                cursor = len(calls)
                page.evaluate(f"async () => {{ {st['js']} }}")
                page.wait_for_timeout(300)
            elif "wait" in st:
                page.wait_for_timeout(int(st["wait"]))
            elif "reload" in st:  # each action file starts from a fresh load (modals closed, state reset)
                compare._load(page, page.url)
                page.wait_for_timeout(int(st.get("wait", 1000)))
                cursor = len(calls)
                for later in steps[idx + 1:]:  # `changes` compares with the state after this load
                    if isinstance(later, dict) and isinstance(later.get("expect_text"), dict):
                        spec = later["expect_text"]
                        texts[spec["selector"]] = _text(page, spec["selector"], spec.get("attr"))
            elif "expect" in st or "expect_refetch" in st:
                method, path = parse_expect(st.get("expect") or st.get("expect_refetch"))
                start = cursor if "expect" in st else (last_mut + 1 if last_mut is not None else cursor)
                deadline = time.time() + int(st.get("timeout", STEP_TIMEOUT)) / 1000
                hit = None
                while hit is None and time.time() < deadline:
                    with lock:
                        hit = next((i for i in range(start, len(calls)) if call_matches(calls[i], method, path)), None)
                    if hit is None:
                        page.wait_for_timeout(100)
                if hit is None:
                    res.update(ok=False, detail=f"no {method} {path} sent" + (" after the mutation" if
                                                                               "expect_refetch" in st else ""))
                else:
                    c = calls[hit]
                    _body(c)
                    check_call(c, eps)
                    errs = [p for p in c["problems"] if p["kind"] == "error"]
                    res.update(ok=not errs, detail=f"{c['method']} {c['path']} -> {c.get('status')}"
                               + (f"; {_probs(errs[:4])}" if errs else ""))
                    if "expect" in st and method != "GET":
                        last_mut = hit
                    cursor = hit + 1
            elif "expect_text" in st:
                spec = st["expect_text"]
                sel = spec["selector"]
                deadline = time.time() + int(spec.get("timeout", STEP_TIMEOUT)) / 1000
                while True:
                    now = _text(page, sel, spec.get("attr"))
                    want = str(field_value(calls, spec["equals_field"])) if "equals_field" in spec else None
                    ok = (now != texts.get(sel) if spec.get("changes") else True) and \
                         (now == spec["equals"] if "equals" in spec else True) and \
                         (now is not None and now.strip() == want if want is not None else True) and \
                         (spec["contains"] in (now or "") if "contains" in spec else True)
                    if ok or time.time() > deadline:
                        break
                    page.wait_for_timeout(100)
                res.update(ok=ok and now is not None, detail=f"{sel}{'@' + spec['attr'] if spec.get('attr') else ''}: "
                           f"{texts.get(sel)!r} -> {now!r}" + (f" (API {spec['equals_field']} = {want!r})"
                                                               if want is not None else ""))
            else:
                res.update(ok=False, detail="unknown step (click / js / wait / expect / expect_refetch / expect_text)")
        except Exception as e:  # a missing selector fails this step, the route report still gets written
            res.update(ok=False, detail=str(e).splitlines()[0][:200])
        out.append(res)
    return out


def _body(call: dict) -> None:
    """Response JSON of a recorded call (read once, after the fact: event handlers must not block)."""
    if "_resp" not in call or "response" in call:
        return
    try:
        call["response"] = json.loads(call["_resp"].body().decode("utf-8"))
    except Exception:
        call["response"] = None


def _probs(probs: list[dict]) -> str:
    return "; ".join(f"{p['path']}: {p['message']}" for p in probs)


def expected_gets(project: Path, route: str, eps: list[dict], stack: dict, groups: dict) -> list[dict]:
    """GETs the code says this route issues on load: queries in the route's files, and hooks with a query called
    from them or from App / layouts (modals mount their queries only when opened: not expected)."""
    files = [f for f, g in groups.items() if route in g or g == ["app"] and (f.name in ("App.tsx", "main.tsx")
                                                                            or "layouts" in f.parts)]
    scope = set(files)
    qs, _ = api.query_sites(project, eps, stack, api.src_files(project))
    out = []
    for q in qs:
        if not q["endpoint"].startswith("GET "):
            continue
        if q["fn"] and q["fn"].startswith("use"):
            via = api.calls_of(project, q["fn"], files)
            if via:
                out.append({**q, "via": via})
        elif (project / q["file"]).resolve() in scope:
            out.append(q)
    return out


def check_route(url: str, route: str, cookie: str | None, base: str, eps: list[dict], steps: list, wait: int,
                log=print, expected: list[dict] = ()) -> dict:
    import threading

    from playwright.sync_api import sync_playwright

    page_url = compare.page_url(url, route)
    schema_paths = [re.compile(S.path_regex(e["path"]).pattern.lstrip("^")) for e in eps if e["path"] != "/"]
    calls, outside, console, page_errors = [], [], [], []
    lock = threading.Lock()
    rep = {"route": route, "url": page_url}
    with sync_playwright() as p:
        browser = compare._launch(p)
        try:
            ctx = browser.new_context(viewport={"width": 1920, "height": 1080})
            origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
            if cookie:
                ctx.add_cookies([{"name": k, "value": v, "url": origin} for k, v in parse_cookie(cookie)])
            page = ctx.new_page()
            page.on("console", lambda m: console.append(m.text[:300]) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)[:300]))
            _record(page, base, schema_paths, calls, outside, lock)
            compare._load(page, page_url)
            page.wait_for_timeout(wait)
            load_end = len(calls)
            rep["steps"] = run_steps(page, steps, calls, eps, lock, load_end) if steps else []
            page.wait_for_timeout(300)
            for c in calls:
                _body(c)
        finally:
            browser.close()
    for i, c in enumerate(calls):
        c.pop("_resp", None)
        c["phase"] = "load" if i < load_end else "actions"
        check_call(c, eps)
        c["response"] = api.trim(c.get("response"))
    rep.update(calls=[{k: v for k, v in c.items() if k != "t"} for c in calls], outside=outside,
               console_errors=console, page_errors=page_errors,
               double_fetch=double_fetches([c for c in calls if c["phase"] == "load"]),
               missing=[e for e in expected if not any(c.get("endpoint") == e["endpoint"] and c["phase"] == "load"
                                                       for c in calls)])
    log(f"[{route}] {len(calls)} API call(s), {sum(1 for c in calls if any(p['kind'] == 'error' for p in c['problems']))} "
        f"with errors, steps {sum(s['ok'] for s in rep['steps'])}/{len(rep['steps'])}")
    return rep


def summarize(rep: dict, todos: list[dict]) -> dict:
    calls = rep.get("calls", [])
    errs = [c for c in calls if any(p["kind"] == "error" for p in c["problems"])]
    row = {"route": rep["route"], "gets": len([c for c in calls if c["method"] == "GET"]),
           "mutations": len([c for c in calls if c["method"] != "GET"]),
           "http_errors": len([c for c in calls if (c.get("status") or 0) >= 400 or c.get("failure")]),
           "schema_errors": len([c for c in errs if any(p["path"] not in ("status", "network") for p in c["problems"]
                                                        if p["kind"] == "error")]),
           "unknown": len([c for c in calls if not c.get("endpoint")]), "outside": len(rep.get("outside", [])),
           "double_fetch": len(rep.get("double_fetch", [])), "console_errors": len(rep.get("console_errors", [])),
           "page_errors": len(rep.get("page_errors", [])),
           "steps": f"{sum(s['ok'] for s in rep.get('steps', []))}/{len(rep.get('steps', []))}",
           "todos": sum(len(t["lines"]) for t in todos if rep["route"] in t["groups"]),
           "missing": len(rep.get("missing", []))}
    row["ok"] = not (errs or row["outside"] or row["page_errors"] or row["missing"] or rep.get("failed")
                     or any(not s["ok"] for s in rep.get("steps", [])))
    return row


def render(reports: list[dict], rows: list[dict], todos: list[dict], app_todos: int) -> str:
    L = ["# verify-api", "", "| route | ok | GET | mutations | 4xx/5xx/failed | schema errors | unknown | outside base "
         "| expected GET not sent | double fetch | console errors | page errors | steps | TODOs left |",
         "|" + "---|" * 14]
    for r in rows:
        L.append(f"| {r['route']} | {'yes' if r['ok'] else '**no**'} | {r['gets']} | {r['mutations']} | {r['http_errors']}"
                 f" | {r['schema_errors']} | {r['unknown']} | {r['outside']} | {r['missing']} | {r['double_fetch']} | "
                 f"{r['console_errors']} | {r['page_errors']} | {r['steps']} | {r['todos']} |")
    L += ["", f"TODO markers in files shared by every route (layout, modals): {app_todos}", ""]
    for rep in reports:
        L += [f"## {rep['route']} ({rep['url']})", ""]
        if rep.get("failed"):
            L += [f"- failed: {rep['failed']}", ""]
            continue
        for c in rep["calls"]:
            q = ("?" + "&".join(f"{k}={v}" for k, v in c["query"].items())) if c["query"] else ""
            probs = [p for p in c["problems"] if p["kind"] == "error"]
            extra = [p["path"] for p in c["problems"] if p["kind"] == "extra"]
            L.append(f"- [{c['phase']}] {c['method']} {c['path']}{q} → {c.get('status') or c.get('failure')}"
                     + (f" body {c['body'][:120]}" if c.get("body") else "")
                     + (f" — {_probs(probs[:5])}" if probs else " — ok")
                     + (f" (extra: {', '.join(extra[:6])})" if extra else ""))
        if not rep["calls"]:
            L.append("- no API call under the schema base path")
        for o in rep["outside"]:
            L.append(f"- API call outside the base path: {o['method']} {o['url']} → {o.get('status') or o.get('failure')} "
                     "(client baseUrl misses the schema base path)")
        for e in rep.get("missing", []):
            L.append(f"- expected but not sent: {e['endpoint']} ({e['file']}:{e['line']}"
                     + (f", `{e['fn']}` called from {', '.join(e['via'])}" if e.get("via") else "") + ")")
        for d in rep["double_fetch"]:
            L.append(f"- double fetch: GET {d['path']} {d['query'] or ''} ×{d['times']} in one load")
        for s in rep["steps"]:
            L.append(f"- step {json.dumps(s['step'], ensure_ascii=False)}: {'ok' if s['ok'] else 'FAILED'} {s['detail']}")
        for e in rep["page_errors"]:
            L.append(f"- page error: {e}")
        for e in dict.fromkeys(rep["console_errors"]):
            L.append(f"- console error: {e}")
        left = [t for t in todos if rep["route"] in t["groups"]]
        if left:
            L.append(f"- TODO markers left ({sum(len(t['lines']) for t in left)}): "
                     + "; ".join(f"{t['file'].split('/')[-1]}:{t['lines'][0]} {t['text'][:50]}" for t in left[:12])
                     + (" …" if len(left) > 12 else ""))
        L.append("")
    return "\n".join(L)

def load_actions(path: Path) -> dict[str, list]:
    """`{route: [steps]}` from a file, or from a directory of files written by parallel route workers (each file is
    `{route: [steps]}`, or a bare step list for the route named by the file: `spin.json` -> `/spin`, `root.json` /
    `index.json` -> `/`)."""
    files = sorted(path.glob("*.json")) if path.is_dir() else [path]
    acts: dict[str, list] = {}
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(data, list):
            data = {"/" if f.stem in ("root", "index") else "/" + f.stem.replace("_", "/"): data}
        for r, steps in data.items():
            if acts.get(r):
                acts[r].append({"reload": True})
            acts.setdefault(r, []).extend(steps)
    return acts



def run(project: Path, url: str, out: Path, routes: list[str] | None = None, cookie: str | None = None,
        actions: Path | None = None, schema: str | None = None, wait: int = 1500, jobs: int = 4, log=print) -> bool:
    doc, _, _ = api.load_project_schema(project, schema, log)
    base, eps = S.base_path(doc), S.endpoints(doc)
    groups, rs = api.file_groups(project)
    stack = api.detect_stack(project)
    todos = api.scan_todos(project, groups)
    acts = load_actions(actions) if actions else {}
    rts = routes or [r["route"] for r in rs] or ["/"]
    for r in acts:
        if r not in rts:
            log(f"actions for {r}: route not checked (add it to --routes)")
    if not cookie:
        log("verify-api: no --cookie / PSD2UI_COOKIE: endpoints behind login will answer 401")

    def one(route: str) -> dict:
        try:
            return check_route(url, route, cookie, base, eps, acts.get(route, []), wait, log,
                               expected_gets(project, route, eps, stack, groups))
        except Exception as e:  # one broken route (dev server down, timeout) must not stop the others
            log(f"[{route}] failed: {e}")
            return {"route": route, "url": compare.page_url(url, route), "failed": str(e).splitlines()[0][:300],
                    "calls": [], "outside": [], "steps": [], "console_errors": [], "page_errors": [], "double_fetch": [],
                    "missing": []}

    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(rts)))) as ex:
        reports = list(ex.map(one, rts))
    rows = [summarize(r, todos) for r in reports]
    app_todos = sum(len(t["lines"]) for t in todos if t["groups"] == ["app"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps({"url": url, "base_path": base, "routes": reports, "summary": rows},
                                                ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    md = render(reports, rows, todos, app_todos)
    (out / "report.md").write_text(md, encoding="utf-8")
    log("\n" + md.split("\n\n## ")[0] + f"\n-> {out / 'report.md'} ({time.time() - t0:.0f} s)")
    return all(r["ok"] for r in rows)
