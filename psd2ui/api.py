"""`psd2ui api PROJECT`: everything deterministic an agent needs to replace the hardcoded data left by create-ui
(`// TODO: replace with API: <field>`) with real endpoints, so it never has to read the whole OpenAPI schema itself.

- the schema the project generates its client from (package.json script / openapi-ts.config input, .env resolved),
  `$ref`s inlined, every endpoint with params, request body and response as field rows;
- the client stack (openapi-react-query `$api`, @hey-api/openapi-ts generated `xxxOptions()` / `xxxQueryKey()` /
  `xxxMutation()`, plain openapi-fetch) and, per endpoint, the exact code to read / call / key / invalidate;
- data already fetched app-wide (App, hooks, layouts, models) and its getters: use the getter, never re-query;
- mutation cache effects: setQueryData for what the response returns (replace / upsert by id / field merge / id
  appended to a `claimed…Ids` list), invalidateQueries for what the action changes but the response does not return;
- the TODO markers grouped per route, each matched to the top 3 endpoint fields;
- `--probe`: real GET samples through the dev host with the session cookie, checked against the schema.

Output: `api.json` (machine) + `API_PLAN.md` (one section per route: an agent wires a feature reading only it)."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from . import apischema as S

TODO_RE = re.compile(r"TODO:\s*replace with API:?\s*(.*?)\s*(?:\*/.*)?$", re.I)
SRC_EXT = (".ts", ".tsx", ".js", ".jsx")
STOP = {"the", "a", "an", "of", "to", "and", "or", "with", "from", "api", "replace", "todo", "list", "hardcoded",
        "item", "below", "per", "value", "data", "is", "in", "on", "for", "by", "get", "set", "this", "that", "here",
        "use", "via", "be", "it", "its", "into", "baked", "image", "number", "text", "flag", "true", "false", "null"}
# path words that name the action, not the resource it changes ('/phase1-milestone/claim' changes phase1 milestones)
VERBS = {"claim", "all", "start", "end", "update", "create", "delete", "remove", "add", "buy", "exchange", "upload",
         "submit", "send", "set", "check", "me", "app", "api", "post", "do", "use", "redeem", "confirm"}
ID_LIST_WORDS = {"claimed", "id", "used", "owned", "done", "completed", "received", "collected", "unlocked"}
# an action TODO starts with what it does ('POST spin …', 'claim milestone reward'); 'user claim state' is a read
ACTION_RE = re.compile(r"^\s*(POST|PUT|PATCH|DELETE|claim|submit|start|end|buy|exchange|upload|send|redeem|confirm|"
                       r"update)\b", re.I)
VERB_RE = re.compile(r"\b(POST|PUT|PATCH|DELETE|claim|submit|start|end|buy|exchange|upload|send|redeem|confirm|"
                     r"update)\b", re.I)


# ------------------------------------------------------------------ words

def words(text: str) -> list[str]:
    """camelCase / snake / kebab / dotted -> lowercase words; digits stay on their word ('phase1Milestone' ->
    phase1, milestone)."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    return re.findall(r"[a-z]+\d*|\d+", s.lower())


def stem(w: str) -> str:
    """Plural -> singular, enough to pair 'spins'/'spin', 'claimedStreakIds'/'streakId', 'matches'/'match'."""
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ches", "shes", "sses", "xes", "zes")):
        return w[:-2]
    if len(w) >= 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def toks(text: str) -> set[str]:
    return {t for w in words(text) if (len(w) > 1 or w.isdigit()) and (t := stem(w)) not in STOP and w not in STOP}


def code_toks(text: str) -> set[str]:
    """Tokens written as identifiers (`config_Streak`, `rewind.maxOvr`, `canPlay`): they name data, prose does not."""
    return set().union(*[toks(m) for m in re.findall(r"[A-Za-z0-9]+(?:[._][A-Za-z0-9]+)+|[a-z]+[A-Z]\w*", text or "")] or [set()])


def pascal(text: str) -> str:
    return "".join(w[:1].upper() + w[1:] for w in words(text))


def camel(text: str) -> str:
    p = pascal(text)
    return p[:1].lower() + p[1:]


def segments(path: str) -> list[frozenset]:
    """Resource phrases of a mutation path: one token set per segment, verbs and params dropped."""
    out = []
    for seg in path.split("/"):
        if not seg or seg.startswith("{"):
            continue
        t = frozenset(toks(seg) - VERBS)
        if t:
            out.append(t)
    return out


def _props(n) -> dict:
    return (n or {}).get("properties") or {} if S.is_object(n) else {}


# ------------------------------------------------------------------ project files

def read_env(project: Path, files=(".env", ".env.local", ".env.development", ".env.development.local")) -> dict:
    """Variables as vite's loadEnv('development') sees them (later files win)."""
    env = {}
    for f in files:
        p = project / f
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                m = re.match(r"\s*(?:export\s+)?([A-Za-z_]\w*)\s*=\s*(.*?)\s*$", line)
                if m and not line.lstrip().startswith("#"):
                    env[m.group(1)] = re.sub(r"^(['\"])(.*)\1$", r"\2", m.group(2))
    return env


def package(project: Path) -> dict:
    p = project / "package.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _ts_config(project: Path) -> Path | None:
    return next((project / f"openapi-ts.config.{e}" for e in ("ts", "mts", "js", "mjs", "cjs")
                 if (project / f"openapi-ts.config.{e}").exists()), None)


def _expr(expr: str, env: dict) -> str | None:
    """Evaluate a config string expression: 'a' + env.X + `${env.Y}/b` (env / process.env / import.meta.env)."""
    expr = re.sub(r"\$\{\s*(?:import\.meta\.|process\.)?env\.(\w+)\s*\}", lambda m: env.get(m.group(1), "\0"), expr)
    parts = re.findall(r"(?:import\.meta\.|process\.)?env\.(\w+)|'([^']*)'|\"([^\"]*)\"|`([^`]*)`", expr)
    if not parts:
        return None
    out = "".join(env.get(v, "\0") if v else a or b or c for v, a, b, c in parts)
    return None if "\0" in out else out


def schema_candidates(project: Path) -> list[tuple[str, str]]:
    """Where the project's client is generated from, best first: URLs (package.json openapi scripts, openapi-ts
    config input with .env resolved), then local files, then src/@types/schema.yaml."""
    env, urls, files = read_env(project), [], []
    for name, cmd in (package(project).get("scripts") or {}).items():
        for m in re.finditer(r"\b(openapi-typescript|openapi-ts)\b([^&|;]*)", cmd):
            args = m.group(2).split()
            src = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-i", "--input")), None)
            if src is None and m.group(1) == "openapi-typescript":
                src = next((a for a in args if not a.startswith("-")), None)
            if src:
                (urls if "://" in src else files).append((src, f"package.json scripts.{name}"))
    cfg = _ts_config(project)
    if cfg:
        text = cfg.read_text(encoding="utf-8")
        m = re.search(r"\binput\s*:\s*(?:\{[^}]*?\bpath\s*:\s*)?([^,\n}]+)", text)
        val = _expr(m.group(1), env) if m else None
        if val:
            (urls if "://" in val else files).append((val, f"{cfg.name} input"))
    files.append(("src/@types/schema.yaml", "default"))
    seen, out = set(), []
    for src, origin in urls + files:
        if src not in seen:
            seen.add(src)
            out.append((src, origin))
    return out


def load_project_schema(project: Path, explicit: str | None, log=print) -> tuple[dict, str, list[str]]:
    """(document, source, problems): --schema, else the first candidate that loads."""
    cands = [(explicit, "--schema")] if explicit else schema_candidates(project)
    problems = []
    for src, origin in cands:
        if "://" not in src and not (Path(src) if Path(src).is_absolute() else project / src).exists():
            problems.append(f"{src} ({origin}): not found")
            continue
        try:
            doc = S.load(src, project)
            log(f"schema: {src} ({origin})")
            return doc, src, problems
        except Exception as e:  # unreachable dev host, 404, not OpenAPI: try the next source
            problems.append(f"{src} ({origin}): {str(e).splitlines()[0][:160]}")
            log(f"schema: {src} ({origin}) failed: {problems[-1]}")
    raise SystemExit("no OpenAPI schema could be loaded:\n  " + "\n  ".join(problems) + "\npass --schema URL|FILE")


def src_files(project: Path) -> list[Path]:
    src = project / "src"
    return sorted(p for p in src.rglob("*") if p.suffix in SRC_EXT and p.is_file() and "node_modules" not in p.parts
                  and not p.name.endswith(".d.ts")) if src.exists() else []


def rel(project: Path, p: Path) -> str:
    return str(p.relative_to(project)) if p.is_relative_to(project) else str(p)


def resolve_import(project: Path, frm: Path, spec: str) -> Path | None:
    if spec.startswith("@/"):
        base = project / "src" / spec[2:]
    elif spec.startswith("."):
        base = (frm.parent / spec).resolve()
    else:
        return None
    for cand in [base] + [Path(f"{base}{e}") for e in SRC_EXT] + [base / f"index{e}" for e in SRC_EXT]:
        if cand.is_file():
            return cand.resolve()
    return None


STATIC_IMPORT = re.compile(r"""(?:^|\n)\s*(?:import|export)\s[^'"`;]*?from\s*['"]([^'"]+)['"]|(?:^|\n)\s*import\s*['"]([^'"]+)['"]""")


def reachable(project: Path, start: Path, cache: dict) -> set[Path]:
    """Files statically imported from `start` (dynamic `import()` = lazy routes, not followed)."""
    seen, todo = set(), [start.resolve()]
    while todo:
        f = todo.pop()
        if f in seen:
            continue
        seen.add(f)
        if f not in cache:
            text = f.read_text(encoding="utf-8", errors="replace")
            cache[f] = [r for m in STATIC_IMPORT.finditer(text)
                        if (r := resolve_import(project, f, m.group(1) or m.group(2)))]
        todo += cache[f]
    return seen


def routes(project: Path) -> list[dict]:
    """[{route, component, file, router}] from `<Route path=… element={<X />}>` and X's (lazy) import."""
    out = []
    for f in src_files(project):
        text = f.read_text(encoding="utf-8", errors="replace")
        if "<Route" not in text:
            continue
        imports = {}
        for m in re.finditer(r"(?:const|let)\s+(\w+)\s*=\s*(?:React\.)?lazy\(\s*\(\)\s*=>\s*import\(\s*['\"]([^'\"]+)", text):
            imports[m.group(1)] = m.group(2)
        for m in re.finditer(r"import\s+(\w+)\s+from\s+['\"]([^'\"]+)['\"]", text):
            imports.setdefault(m.group(1), m.group(2))
        for m in re.finditer(r"<Route\b", text):
            chunk = text[m.end(): m.end() + 400].split("<Route", 1)[0]
            p = re.search(r"\bpath=\s*[{]?\s*['\"]([^'\"]+)['\"]", chunk)
            el = re.search(r"\belement=\{\s*<(\w+)", chunk)
            if p and el and el.group(1) in imports:
                file = resolve_import(project, f, imports[el.group(1)])
                if file:
                    out.append({"route": p.group(1), "component": el.group(1), "file": file, "router": f})
    return out


def file_groups(project: Path) -> tuple[dict[Path, list[str]], list[dict]]:
    """File -> route groups it renders in: its routes; 'app' (static imports of the router / main.tsx: layout,
    modals, hooks) when no route imports it."""
    rs = routes(project)
    cache: dict = {}
    groups: dict[Path, list[str]] = {}
    for r in rs:
        for f in reachable(project, r["file"], cache):
            groups.setdefault(f, []).append(r["route"]) if r["route"] not in groups.get(f, []) else None
    starts = {r["router"] for r in rs} | {p for p in (project / "src" / "main.tsx", project / "src" / "App.tsx")
                                          if p.exists()}
    for s in starts:
        for f in reachable(project, s, cache):
            groups.setdefault(f, ["app"])
    return groups, rs


# ------------------------------------------------------------------ client stack

def _export_file(project: Path, pattern: str) -> tuple[Path, re.Match] | tuple[None, None]:
    for f in src_files(project):
        m = re.search(pattern, f.read_text(encoding="utf-8", errors="replace"))
        if m:
            return f, m
    return None, None


def module_spec(project: Path, f: Path) -> str:
    r = f.relative_to(project / "src").with_suffix("")
    return "@/" + str(r).removesuffix("/index")


def hey_names(project: Path) -> dict:
    """@hey-api/openapi-ts output: (METHOD, url) -> sdk function, plus the exports of the TanStack plugin file."""
    cfg = _ts_config(project)
    outdir = "src/client"
    if cfg:
        m = re.search(r"\boutput\s*:\s*(?:\{[^}]*?\bpath\s*:\s*)?['\"]([^'\"]+)['\"]", cfg.read_text(encoding="utf-8"))
        outdir = m.group(1) if m else outdir
    d = project / outdir
    sdk, rq, types = d / "sdk.gen.ts", d / "@tanstack" / "react-query.gen.ts", d / "types.gen.ts"
    ops = {}
    if sdk.exists():
        for chunk in sdk.read_text(encoding="utf-8").split("\nexport const ")[1:]:
            name = re.match(r"\w+", chunk).group(0)
            m, u = re.search(r"\)\.(get|post|put|patch|delete)<", chunk), re.search(r"url:\s*['\"]([^'\"]+)", chunk)
            if m and u:
                ops[(m.group(1).upper(), u.group(1))] = name
    exports = set(re.findall(r"export const (\w+)", rq.read_text(encoding="utf-8"))) if rq.exists() else set()
    tnames = set(re.findall(r"export type (\w+)", types.read_text(encoding="utf-8"))) if types.exists() else set()
    base = None
    cg = d / "client.gen.ts"
    if cg.exists():
        m = re.search(r"baseUrl:\s*['\"]([^'\"]*)['\"]", cg.read_text(encoding="utf-8"))
        base = m.group(1) if m else None
    return {"dir": outdir, "ops": ops, "exports": exports, "types": tnames, "generated": rq.exists(),
            "rq_spec": module_spec(project, rq) if rq.exists() else "@/" + outdir.removeprefix("src/") +
            "/@tanstack/react-query.gen", "base_url": base}


def detect_stack(project: Path) -> dict:
    pkg = package(project)
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    qf, qm = _export_file(project, r"export const (\w+)\s*(?::[^=]+)?=\s*new QueryClient\b")
    qc = {"name": qm.group(1), "spec": module_spec(project, qf)} if qf else {"name": "queryClient", "spec": None}
    rc, _ = _export_file(project, r"export const readCache\b")
    common = {"query_client": qc, "read_cache": module_spec(project, rc) if rc else None}
    if "openapi-react-query" in deps:
        f, _ = _export_file(project, r"from ['\"]openapi-react-query['\"]")
        text = f.read_text(encoding="utf-8") if f else ""
        imp = re.search(r"import\s+(\w+)\s+from ['\"]openapi-react-query['\"]", text)
        m = re.search(rf"export const (\w+|\$\w*)\s*=\s*{re.escape(imp.group(1))}\(", text) if imp else None
        api = m.group(1) if m else "$api"
        base = re.search(r"baseUrl\s*:\s*([^\n]+(?:\n\s*[?:][^\n]+)*)", text)
        tm = re.search(r"import\s+type\s+\{[^}]*\bpaths\b[^}]*\}\s+from\s+['\"]([^'\"]+)['\"]", text)
        types_file = resolve_import(project, f, tm.group(1)) if f and tm else None
        if types_file is None:
            types_file, _ = _export_file(project, r"export interface paths\b")
        return {"kind": "openapi-react-query", "api": api, "file": rel(project, f) if f else None,
                "spec": module_spec(project, f) if f else "@/queryClient",
                "types_spec": module_spec(project, types_file) if types_file else "@/@types/openapi",
                "types_file": rel(project, types_file) if types_file else None,
                "base_url_expr": base.group(1).strip() if base else None, **common}
    if "@hey-api/openapi-ts" in deps:
        return {"kind": "hey-api", **hey_names(project), **common}
    f, m = _export_file(project, r"export const (\w+)\s*=\s*createClient\s*<\s*paths\s*>")
    if f:
        return {"kind": "openapi-fetch", "client": m.group(1), "spec": module_spec(project, f), **common}
    return {"kind": "fetch", **common}


def _init(ep: dict, kind: str, body: bool = False) -> str:
    """Request options object with the required params (and body fields) as same-named variables."""
    groups = {}
    for p in ep["params"]:
        if p["required"] and p["in"] in ("path", "query"):
            groups.setdefault(p["in"], []).append(p["name"])
    parts = [f"{k}: {{ {', '.join(v)} }}" for k, v in groups.items()]
    inner = ", ".join(parts)
    out = []
    if inner:
        out.append(f"params: {{ {inner} }}" if kind == "openapi-react-query" or kind == "openapi-fetch" else inner)
    if body and ep.get("body"):
        names = [r["path"] for r in ep["body"]["fields"] if "." not in r["path"] and "[" not in r["path"]
                 and r["required"]]
        out.append(f"body: {{ {', '.join(names)} }}" if names else "body: {…}")
    return "{ " + ", ".join(out) + " }" if out else "{}"


def code(ep: dict, stack: dict) -> dict:
    """Exact identifiers to read / call / key / invalidate / type an endpoint with the project's client.
    `derived`: names computed, not found in a generated file (regenerate the client, then check)."""
    kind, m, path = stack["kind"], ep["method"].lower(), ep["path"]
    qc = stack["query_client"]["name"]
    req = any(p["required"] for p in ep["params"] if p["in"] in ("path", "query"))
    out: dict = {"derived": False}
    if kind == "openapi-react-query":
        api = stack["api"]
        init = _init(ep, kind)
        r = ep["response"]
        resp = ep.get("_response") or {}
        status = r["status"] or "200"
        out["type"] = (f"components['schemas']['{resp['x-ref']}']" if resp.get("x-ref") else
                       f"paths['{path}']['{m}']['responses'][{status}]['content']['{r['content_type'] or 'application/json'}']")
        out["import"] = (f"import {{ {api}, {qc} }} from '{stack['spec']}'; "
                         f"import type {{ {'components' if resp.get('x-ref') else 'paths'} }} from '{stack['types_spec']}'")
        if m == "get":
            out["read"] = f"const {{ data }} = {api}.useQuery('get', '{path}', {init})"
            out["key"] = f"['get', '{path}', {init}]"
            out["invalidate"] = f"{qc}.invalidateQueries({{ queryKey: ['get', '{path}'] }})"
            out["cache"] = f"readCache(['get', '{path}', {init}]) as {out['type']} | undefined"
        else:
            out["hook"] = f"const {{ mutateAsync, isPending }} = {api}.useMutation('{m}', '{path}')"
            out["call"] = f"const data = await mutateAsync({_init(ep, kind, True)})"
    elif kind == "hey-api":
        fn = stack["ops"].get((ep["method"], path))
        if not fn:
            fn = camel(ep["operation_id"]) if ep.get("operation_id") else camel(m + " " + " ".join(
                f"by {s[1:-1]}" if s.startswith("{") else s for s in path.split("/") if s))
            out["derived"] = True
        ex = stack["exports"]
        names = {k: fn + suf for k, suf in (("options", "Options"), ("key", "QueryKey"), ("mutation", "Mutation"),
                                              ("infinite", "InfiniteOptions"))}
        if stack["generated"] and m == "get" and names["options"] not in ex or \
                stack["generated"] and m != "get" and names["mutation"] not in ex:
            out["derived"] = True
        init = _init(ep, kind)
        arg = "" if init == "{}" else init
        out["type"] = pascal(fn) + "Response"
        if m == "get" and stack["types"] and out["type"] not in stack["types"]:
            out["derived"] = True
        out["import"] = f"import {{ {', '.join([names['options'], names['key']] if m == 'get' else [names['mutation']])} }} " \
                        f"from '{stack['rq_spec']}'"
        if m == "get":
            out["read"] = f"const {{ data }} = useQuery({names['options']}({arg}))"
            out["key"] = f"{names['key']}({arg})"
            out["invalidate"] = (f"{qc}.invalidateQueries({{ queryKey: [{{ _id: '{fn}' }}] }})" if req else
                                 f"{qc}.invalidateQueries({{ queryKey: {names['key']}() }})")
            out["cache"] = f"readCache<QueryKey, {out['type']}>({names['key']}({arg or '{}'}))"
            if names["infinite"] in ex:
                out["infinite"] = f"useInfiniteQuery({names['infinite']}({arg}))"
        else:
            out["hook"] = f"const {{ mutateAsync, isPending }} = useMutation({names['mutation']}())"
            out["call"] = f"const data = await mutateAsync({_init(ep, kind, True)})"
        out["fn"] = fn
    else:
        init = _init(ep, "openapi-fetch")
        cl = stack.get("client", "fetch")
        call = (f"(await {cl}.{ep['method']}('{path}', {init})).data" if kind == "openapi-fetch"
                else f"(await fetch(`${{BASE}}{path}`)).json()")
        out["type"] = "unknown"
        if m == "get":
            out["key"] = f"['get', '{path}', {init}]"
            out["read"] = f"const {{ data }} = useQuery({{ queryKey: {out['key']}, queryFn: async () => {call} }})"
            out["invalidate"] = f"{qc}.invalidateQueries({{ queryKey: ['get', '{path}'] }})"
            out["cache"] = f"readCache({out['key']})"
        else:
            out["hook"] = f"const {{ mutateAsync, isPending }} = useMutation({{ mutationFn: async () => {call} }})"
            out["call"] = "const data = await mutateAsync()"
    return out


def stack_problems(project: Path, stack: dict, eps: list[dict], base: str, env: dict) -> list[str]:
    """Client generated from an older schema, or a baseUrl that misses the schema base path."""
    out = []
    if stack["kind"] == "openapi-react-query":
        tf = project / stack["types_file"] if stack.get("types_file") else None
        if tf and tf.exists():
            have = set(re.findall(r'^\s{4}"(/[^"]*)":\s*\{', tf.read_text(encoding="utf-8"), re.M))
            miss = sorted({e["path"] for e in eps} - have)
            if miss:
                out.append(f"{stack['types_file']} lacks {len(miss)} schema path(s) ({', '.join(miss[:6])}"
                           f"{'…' if len(miss) > 6 else ''}): run the generate-openapi script before wiring")
        expr = stack.get("base_url_expr") or ""
        names = list(dict.fromkeys(re.findall(r"VITE_\w+", expr)))
        example = read_env(project, (".env.example",))
        for n in names:
            if n not in env:
                out.append(f"{n} (client baseUrl) is not set in .env / .env.local / .env.development"
                           + (f" (.env.example has {example[n]!r})" if n in example else "")
                           + f": requests go to '<origin>undefined/…'; set it to '{base or '/'}'")
        vals = {n: env[n] for n in names if n in env}
        if base and vals and not any(v.rstrip("/").endswith(base) for v in vals.values()) and base not in expr:
            out.append(f"client baseUrl uses {', '.join(f'{k}={v!r}' for k, v in vals.items())} but the schema base "
                       f"path is '{base}': requests would miss it (set it to '{base}'; vite proxies /api)")
    elif stack["kind"] == "hey-api":
        if not stack["generated"]:
            out.append(f"{stack['dir']}/@tanstack/react-query.gen.ts missing: run openapi-ts; names below are derived")
        ops = set(stack["ops"])
        schema_ops = {(e["method"], e["path"]) for e in eps}
        if ops and ops - schema_ops:
            out.append(f"generated client has {len(ops - schema_ops)} endpoint(s) not in this schema "
                       f"({', '.join(f'{m} {p}' for m, p in sorted(ops - schema_ops)[:6])}): the schema loaded is not "
                       "the one the client was generated from")
        if ops and schema_ops - ops:
            out.append(f"{len(schema_ops - ops)} schema endpoint(s) missing from the generated client "
                       f"({', '.join(f'{m} {p}' for m, p in sorted(schema_ops - ops)[:6])}): regenerate (openapi-ts)")
        if stack.get("base_url") is not None and base and stack["base_url"].rstrip("/") != base:
            out.append(f"generated client baseUrl '{stack['base_url']}' != schema base path '{base}'")
    return out


# ------------------------------------------------------------------ app-wide data

def _enclosing(text: str, pos: int) -> str | None:
    m = None
    for m in re.finditer(r"export\s+(?:const|function|default\s+function)\s+(\w+)", text[:pos]):
        pass
    return m.group(1) if m else None


def query_sites(project: Path, eps: list[dict], stack: dict, files: list[Path]) -> tuple[list[dict], list[dict]]:
    """(queries, cache getters) written in these files: `$api.useQuery('get', '/x'…)` / `readCache(['get', '/x'…])`,
    hey-api `xxxOptions(` / `readCache(xxxQueryKey(`; each with file, line and the exported function around it."""
    by_key = {(e["method"], e["path"]): e["id"] for e in eps}
    fn_to_ep = {fn: f"{m} {p}" for (m, p), fn in stack.get("ops", {}).items()}
    queries, getters = [], []
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        found = []
        for m in re.finditer(r"\.use(?:Suspense)?Query\(\s*['\"](\w+)['\"]\s*,\s*['\"]([^'\"]+)['\"]", text):
            found.append(("query", m.start(), by_key.get((m.group(1).upper(), m.group(2)), f"{m.group(1).upper()} {m.group(2)}")))
        for m in re.finditer(r"readCache[^(]*\(\s*\[\s*['\"](\w+)['\"]\s*,\s*['\"]([^'\"]+)['\"]", text):
            found.append(("getter", m.start(), by_key.get((m.group(1).upper(), m.group(2)), f"{m.group(1).upper()} {m.group(2)}")))
        for m in re.finditer(r"\b(\w+?)(Options|InfiniteOptions)\(", text):
            if m.group(1) in fn_to_ep:
                found.append(("query", m.start(), fn_to_ep[m.group(1)]))
        for m in re.finditer(r"readCache[^(]*\(\s*(\w+?)QueryKey\(", text):
            if m.group(1) in fn_to_ep:
                found.append(("getter", m.start(), fn_to_ep[m.group(1)]))
        for kind, pos, ep in found:
            row = {"endpoint": ep, "file": rel(project, f), "line": text.count("\n", 0, pos) + 1,
                   "fn": _enclosing(text, pos)}
            (queries if kind == "query" else getters).append(row)
    return queries, getters


def calls_of(project: Path, fn: str | None, files) -> list[str]:
    """Files (of `files`) that call `fn(`."""
    if not fn:
        return []
    pat = re.compile(rf"\b{re.escape(fn)}\s*\(")
    return sorted({rel(project, f) for f in files if f.exists() and pat.search(f.read_text(encoding="utf-8", errors="replace"))})


def app_wide(project: Path, eps: list[dict], stack: dict, groups: dict) -> dict:
    """Queries issued outside pages (App, hooks, layouts, models, store) and existing cache getters."""
    app_files = [f for f in src_files(project) if f.name in ("App.tsx", "main.tsx") or
                 any(d in f.relative_to(project / "src").parts[:1] for d in ("hooks", "layouts", "models", "store"))]
    queries, getters = query_sites(project, eps, stack, app_files)
    # where each query-issuing function is called from: App / layouts = mounted on every route
    roots = [f for f, g in groups.items() if g == ["app"]] + [r for r in (project / "src" / "App.tsx",) if r.exists()]
    for q in queries:
        if q["file"].endswith(("App.tsx", "main.tsx")) or "/layouts/" in q["file"]:
            q["mounted"] = [q["file"]]
        else:
            q["mounted"] = [x for x in calls_of(project, q["fn"], roots) if x != q["file"]]
    return {"queries": queries, "getters": getters}


# ------------------------------------------------------------------ mutation effects

def _root_fields(n) -> dict:
    if S.is_array(n):
        return _props((n or {}).get("items"))
    return _props(n)


def _reward_evidence(ep: dict) -> bool:
    """The action grants something: a reward-named field or schema in the response."""
    rows = ep["response"]["fields"]
    names = " ".join([r["path"] for r in rows] + [r.get("type", "") for r in rows] + [ep["response"]["ref"] or "",
                                                                                         ep["response"]["type"] or ""])
    return "reward" in toks(names) or "prize" in toks(names) or "gift" in toks(names)


def _id_items(ep: dict) -> list[dict]:
    """Ids an action carries: response fields '<x>Id' (root, or per item of a root array), request body '<x>Id'
    fields, path params ('/streak/{id}' -> streak)."""
    out = []
    resp = ep.get("_response") or {}
    arr = S.is_array(resp)
    for k, v in _root_fields(resp).items():
        if k.endswith("Id"):
            out.append({"from": "response", "name": k, "x": frozenset(toks(k) - {"id"}), "each": arr,
                        "nullable": bool(v.get("nullable"))})
    for k in _props(ep.get("_body")):
        if k.endswith("Id"):
            out.append({"from": "request", "name": k, "x": frozenset(toks(k) - {"id"}), "where": "body"})
    segs = [s for s in ep["path"].split("/") if s]
    for i, s in enumerate(segs):
        if s.startswith("{"):
            name = s[1:-1]
            x = toks(name) - {"id"} or (toks(segs[i - 1]) - VERBS if i else set())
            if x:
                out.append({"from": "request", "name": name, "x": frozenset(x), "where": "path"})
    return out


def _enum_sources(get: dict) -> list[tuple[str, list]]:
    """(field path, enum values) of enum fields inside list items: 'items[].sourceType' -> which action made a record."""
    out = []
    def walk(n, path, in_list):
        if not isinstance(n, dict) or n.get("x-cycle"):
            return
        if in_list and "enum" in n and all(isinstance(v, str) for v in n["enum"]):
            out.append((path, n["enum"]))
        if S.is_array(n):
            walk(n.get("items") or {}, path + "[]", True)
        for k, v in _props(n).items():
            walk(v, f"{path}.{k}" if path else k, in_list)
    walk(get.get("_response") or {}, "", False)
    return out


def _path_joins(path: str) -> set[str]:
    """Snake-case names an enum would use for this action: '/cut-cake/first-reward' -> cut_cake, cut_cake_first_reward…
    (always from the first resource word: '/spin/premium' is 'spin', not 'premium')."""
    w = [x for x in re.split(r"[^a-z0-9]+", re.sub(r"\{[^}]*\}", "", path.lower())) if x]
    while w and w[0] in VERBS:
        w = w[1:]
    return {"_".join(w[:j]) for j in range(1, len(w) + 1)}


def _id_list(k: str, v: dict) -> bool:
    """A list of scalar ids ('claimedStreakIds')."""
    return S.is_array(v) and not S.is_object(v.get("items") or {}) and "id" in toks(k)


CONFIG_SEGS = {"config", "configs", "param", "params", "setting", "settings"}


def effects(eps: list[dict]) -> dict[str, dict]:
    """Per mutation: which GET caches its response can update (setQueryData) and which must be refetched.

    (a) replace: same root schema; (b) upsert by id: response (items) = items of a GET list with an id key;
    (c) merge: response root fields with the same name+type as GET root fields (others stay uncovered);
    (+) append: response '<x>Id' -> GET '<claimed…><X>Ids' list. Related GETs that the response does not cover:
    fields named after the action ('/spin' -> 'spins'), id lists filled from the request, list items whose enum names
    the action (history 'sourceType: spin') -> invalidate; same tag / path prefix / id source only -> check."""
    gets = [e for e in eps if e["method"] == "GET" and e.get("_response")]
    out = {}
    for m in (e for e in eps if e["method"] != "GET"):
        R = m.get("_response")
        rf = _root_fields(R) if R else {}
        ids = _id_items(m)
        segs = segments(m["path"])
        joins = _path_joins(m["path"])
        reward = _reward_evidence(m) if R else False
        res = {"set": [], "invalidate": [], "check": [], "id_sources": []}
        for g in gets:
            Q = g["_response"]
            qp = _props(Q)
            covered, sets = set(), []
            if R and ((R.get("x-ref") and R.get("x-ref") == Q.get("x-ref")) or
                      (not R.get("x-ref") and not Q.get("x-ref") and S.signature(R) and S.signature(R) == S.signature(Q))):
                res["set"].append({"get": g["id"], "kind": "replace"})
                continue
            if R:
                srcs = []
                if R.get("x-ref") and S.is_object(R):
                    srcs.append(("data", R["x-ref"], False))
                if S.is_array(R) and (R.get("items") or {}).get("x-ref"):
                    srcs.append(("data", R["items"]["x-ref"], True))
                for k, v in _props(R).items():
                    if S.is_array(v) and (v.get("items") or {}).get("x-ref"):
                        srcs.append((f"data.{k}", v["items"]["x-ref"], True))
                for row in g["response"]["fields"]:
                    for expr, ref, many in srcs:
                        if row.get("item_ref") == ref and row.get("id_key"):
                            sets.append({"get": g["id"], "kind": "upsert", "target": row["path"], "id_key": row["id_key"],
                                         "source": expr, "many": many})
                            covered.add(row["path"].split(".")[0].split("[")[0])
                if S.is_object(R) and qp:
                    same = [k for k in rf if k in qp and k not in covered and S.type_of(rf[k]) == S.type_of(qp[k])]
                    if same and set(same) - S.GENERIC:
                        sets.append({"get": g["id"], "kind": "merge", "fields": same})
                        covered |= set(same)
            # id lists in the GET ('claimedStreakIds'): appended by the action
            req_append = []
            for k, v in qp.items():
                it = (v.get("items") or {}) if S.is_array(v) else None
                if it is None or S.is_object(it) or "id" not in toks(k):
                    continue
                x = frozenset(toks(k) - ID_LIST_WORDS)
                for idi in ids:
                    if idi["x"] != x:
                        continue
                    if idi["from"] == "response":
                        sets.append({"get": g["id"], "kind": "append", "target": k, "source": idi["name"],
                                     "each": idi["each"], "nullable": idi.get("nullable", False)})
                        covered.add(k)
                    elif k not in covered:
                        req_append.append({"field": k, "id": idi["name"], "where": idi["where"]})
                    break
            res["set"] += sets
            # counters / flags named after the action ('/spin' -> spins, usedSpins); id lists only via the id rule
            named = [k for k, v in qp.items() if k not in covered and any(s <= toks(k) for s in segs)
                     and not S.is_object(v) and not (S.is_array(v) and S.is_object(v.get("items") or {}))
                     and not _id_list(k, v)]
            reasons, changed = [], []
            if named:
                changed += named
                reasons.append(f"field(s) named after the action: {', '.join(named)}")
            for ra in req_append:
                if ra["field"] not in changed:
                    changed.append(ra["field"])
                reasons.append(f"{ra['field']} gets the request {ra['where']} `{ra['id']}` (not returned)")
            enum_hit = [(p, v) for p, vals in _enum_sources(g) for v in vals if v in joins]
            enum_hit = sorted(enum_hit, key=lambda pv: -len(pv[1]))[:1]
            weak = []
            if enum_hit:
                p, v = enum_hit[0]
                (reasons if reward else weak).append(f"new record in {p.split('[]')[0]}[] ({p.split('.')[-1]} '{v}')"
                                                     + ("" if reward else ": response names no reward"))
            for idi in ids:
                if idi["from"] != "request":
                    continue
                for row in g["response"]["fields"]:
                    last = row["path"].split(".")[-1]
                    if row.get("id_key") and frozenset(toks(last)) == idi["x"]:
                        res["id_sources"].append({"param": idi["name"], "where": idi["where"], "get": g["id"],
                                                  "path": f"{row['path']}[].{row['id_key']}"})
                        weak.append(f"id source of `{idi['name']}`: {row['path']}[].{row['id_key']} (invalidate only if "
                                    "the action changes this list)")
            if g["path"] == m["path"]:
                weak.append("same path")
            elif g["path"].split("/")[1:2] == m["path"].split("/")[1:2]:
                weak.append("same path prefix")
            if set(g["tags"]) & set(m["tags"]):
                weak.append(f"same tag {sorted(set(g['tags']) & set(m['tags']))[0]}")
            if reasons and g["path"].split("/")[1:2][0] in CONFIG_SEGS:
                weak = [f"config endpoint (user actions do not change it): {'; '.join(reasons)}"] + weak
                reasons = []
            if reasons:
                res["invalidate"].append({"get": g["id"], "fields": changed, "reasons": reasons + weak})
            elif weak and not any(s["get"] == g["id"] for s in sets):
                res["check"].append({"get": g["id"], "reasons": weak})
            if sets and not reasons:
                left = [k for k in qp if k not in covered]
                if left:
                    sets[-1]["not_returned"] = left
        out[m["id"]] = res
    return out


def effect_code(e: dict, kind: str, get_code: dict) -> str:
    """setQueryData statement for one effect, `data` = the mutation response."""
    qc, key, t = get_code["_qc"], get_code["key"], get_code["type"]
    head = f"{qc}.setQueryData<{t}>({key}, "
    if kind == "replace":
        return head + "data)"
    if kind == "merge":
        return head + "(old) => old && { ...old, " + ", ".join(f"{k}: data.{k}" for k in e["fields"]) + " })"
    if kind == "append":
        src = f"...data.map((r) => r.{e['source']})" if e["each"] else f"data.{e['source']}"
        body = f"{{ ...old, {e['target']}: [...old.{e['target']}, {src}] }}"
        return head + (f"(old) => old && (data.{e['source']} == null ? old : {body}))" if e.get("nullable") and not e["each"]
                       else f"(old) => old && {body})")
    if kind == "upsert":
        tgt, idk, src = e["target"], e["id_key"], e["source"]
        if "." in tgt.split("[]")[0] or tgt.count("[]") > 1:
            return f"// upsert {src} into {tgt} by {idk} (nested list: update by hand)"
        acc = "old" if tgt in ("", "[]") else f"old.{tgt}"
        lst = (f"[...{acc}.filter((x) => !{src}.some((r) => r.{idk} === x.{idk})), ...{src}]" if e["many"] else
               f"{acc}.some((x) => x.{idk} === {src}.{idk}) ? {acc}.map((x) => (x.{idk} === {src}.{idk} ? {src} : x)) "
               f": [...{acc}, {src}]")
        return head + (f"(old) => old && ({lst}))" if acc == "old" else f"(old) => old && {{ ...old, {tgt}: {lst} }})")
    return ""


# ------------------------------------------------------------------ TODOs and matching

def scan_todos(project: Path, groups: dict) -> list[dict]:
    """Every `TODO: replace with API` marker, identical markers in one file merged (list items)."""
    by = {}
    for f in src_files(project):
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        for i, line in enumerate(lines):
            m = TODO_RE.search(line)
            if not m:
                continue
            text = m.group(1).strip().rstrip("*/").strip()
            key = (f, text)
            if key in by:
                by[key]["lines"].append(i + 1)
                continue
            ctx = [l.strip()[:140] for l in lines[i + 1:i + 6] if l.strip() and not TODO_RE.search(l)][:2]
            near = "\n".join(lines[max(0, i - 3):i + 4])
            by[key] = {"file": rel(project, f), "lines": [i + 1], "text": text, "context": ctx,
                       "groups": groups.get(f.resolve(), ["unrouted"]),
                       "feature": str(f.parent.relative_to(project / "src")),
                       "action": bool(ACTION_RE.search(text)) or bool(re.search(r"\bonClick\b|mutate", near)
                                                                          and VERB_RE.search(text))}
    return sorted(by.values(), key=lambda t: (t["file"], t["lines"][0]))


def scan_stubs(project: Path, groups: dict) -> list[dict]:
    """Hardcoded action stubs in UI code (components / pages / layouts, not lib helpers): console.log, client-side
    random results, empty handlers."""
    out = []
    pats = [(r"console\.log\(", "console.log"), (r"Math\.random\(", "client-side random (server result?)"),
            (r"on[A-Z]\w*=\{\s*\(\)\s*=>\s*\{\s*\}\s*\}", "empty handler")]
    for f in src_files(project):
        g = groups.get(f.resolve())
        if not g or f.relative_to(project / "src").parts[0] not in ("components", "pages", "layouts", "features",
                                                                     "views", "screens"):
            continue
        for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines()):
            for pat, what in pats:
                if re.search(pat, line):
                    out.append({"file": rel(project, f), "line": i + 1, "what": what, "code": line.strip()[:140],
                                "groups": g})
    return out


def mapping_notes(design: Path | None) -> dict[str, str]:
    """mapping.json field -> its notes (requirement wording helps matching TODO fields to schema names)."""
    if not design or not (design / "mapping.json").exists():
        return {}
    mp = json.loads((design / "mapping.json").read_text(encoding="utf-8"))
    out: dict[str, list] = {}
    for unit in (mp.get("elements") or {}).values():
        for el in (unit or {}).values():
            if isinstance(el, dict) and el.get("field"):
                out.setdefault(el["field"], []).append(el.get("note") or "")
    for lst in (mp.get("lists") or {}).values():
        for el in lst or []:
            if isinstance(el, dict) and el.get("field"):
                out.setdefault(el["field"], []).append(el.get("note") or "")
    return {k: " ".join(dict.fromkeys(v)) for k, v in out.items()}


def _enum_words(type_str: str) -> set[str]:
    """Values of an enum/const type string ('enum(normal|premium)', 'const "spin_phase_1" | …')."""
    if not type_str.startswith(("enum(", "const ")):
        return set()
    return toks(" ".join(re.findall(r"[A-Za-z][\w-]*", re.sub(r"\b(enum|const|null)\b", " ", type_str))))


def candidates(eps: list[dict]) -> tuple[list[dict], list[dict]]:
    """(read candidates, action candidates) with their tokens. Reads: each GET as a whole (path words) and each
    response field (its last two path segments; list rows also carry their items' enum values as context).
    Actions: mutations (path words; operationId, tags, body fields, response title as context)."""
    reads, acts = [], []
    for e in eps:
        ptoks = toks(re.sub(r"\{[^}]*\}", "", e["path"]))
        ctx = ptoks | toks(" ".join([e.get("operation_id") or "", " ".join(e["tags"]), e["response"]["ref"] or ""]))
        if e["method"] == "GET":
            reads.append({"endpoint": e["id"], "path": "", "type": e["response"]["ref"] or e["response"]["type"] or "",
                          "tokens": ptoks or ctx, "ctx": ctx})
            rows = e["response"]["fields"]
            for r in rows:
                segs = [s for s in r["path"].replace("[]", "").split(".") if s]
                ft = toks(" ".join(segs[-2:])) or ctx
                extra = set()
                if r["type"].endswith("[]"):
                    for c in rows:
                        if c["path"].startswith(r["path"] + "[]."):
                            extra |= _enum_words(c["type"])
                reads.append({"endpoint": e["id"], "path": r["path"], "type": r["type"], "tokens": ft,
                              "ctx": ctx | extra | _enum_words(r["type"])})
        else:
            body = toks(" ".join(r["path"] for r in (e["body"] or {}).get("fields", [])))
            acts.append({"endpoint": e["id"], "path": "", "type": e["response"]["type"] or "",
                         "tokens": ptoks or ctx, "ctx": ctx | body})
    return reads, acts


def score(weights: dict[str, float], cands: list[dict]) -> list[dict]:
    """Token overlap weighted by rarity (idf) and by the TODO token weight (identifier 1.5, prose 1, mapping note
    0.5): candidate name tokens count fully, context tokens (endpoint path / tag / title, item enum values) half.
    Normalised by the TODO weight, damped by name tokens the TODO does not mention."""
    n = len(cands) or 1
    df: dict[str, int] = {}
    for c in cands:
        for t in c["tokens"] | c["ctx"]:
            df[t] = df.get(t, 0) + 1
    idf = lambda t: math.log(1 + n / df.get(t, 0.5))
    total = sum(idf(t) * w for t, w in weights.items()) or 1.0
    ids = {t for t, w in weights.items() if w >= 1.5}
    out = []
    for c in cands:
        hit = c["tokens"] & weights.keys()
        side = (c["ctx"] & weights.keys()) - hit
        if not hit and not side:
            continue
        s = sum(idf(t) * weights[t] for t in hit) + 0.5 * sum(idf(t) * weights[t] for t in side)
        s = s / total * (0.5 + 0.5 * len(hit) / max(1, len(c["tokens"])))
        if ids and not ids & (c["tokens"] | c["ctx"]):
            s *= 0.6  # the TODO names its data with identifiers (`config_Streak`): prose-only matches rank lower
        if s > 0.03:
            out.append({"endpoint": c["endpoint"], "path": c["path"], "type": c["type"], "score": round(min(s, 1.0), 2)})
    return sorted(out, key=lambda x: (-x["score"], x["endpoint"], x["path"]))


def todo_weights(text: str, note: str = "") -> dict[str, float]:
    w = {t: 0.5 for t in toks(note)}
    w.update({t: 1.0 for t in toks(text)})
    w.update({t: 1.5 for t in code_toks(text)})
    return w


def match_todos(todos: list[dict], eps: list[dict], notes: dict[str, str]) -> None:
    reads, acts = candidates(eps)
    for t in todos:
        note = " ".join(f"{f} {n}" for f, n in notes.items() if f and f in t["text"])
        t["note"] = note[:300] or None
        t["matches"] = score(todo_weights(t["text"], note), acts if t["action"] else reads)[:3]


# ------------------------------------------------------------------ probe

def _fill(ep: dict) -> tuple[dict, dict, str | None]:
    """Values for required params (schema default / example / enum / minimum); reason when one cannot be filled."""
    path, query = {}, {}
    for p in ep["params"]:
        s = p["_schema"]
        if p["in"] not in ("path", "query"):
            continue
        val = s.get("default", s.get("example", (s.get("enum") or [None])[0]))
        if val is None and s.get("type") in ("integer", "number") and p["in"] == "query" and "minimum" in s:
            val = s["minimum"]
        if val is None:
            if p["required"]:
                return {}, {}, f"needs {p['in']} param `{p['name']}` ({p['type']}) with no default"
            continue
        if p["required"] or p["in"] == "query" and "default" in s:
            (path if p["in"] == "path" else query)[p["name"]] = val
    return path, query, None


def trim(v, depth: int = 0):
    """Sample kept small: 3 items per list, long strings cut."""
    if isinstance(v, list):
        return [trim(x, depth + 1) for x in v[:3]]
    if isinstance(v, dict):
        return {k: trim(x, depth + 1) for k, x in v.items()}
    if isinstance(v, str) and len(v) > 300:
        return v[:300] + "…"
    return v


def probe(eps: list[dict], host: str, base: str, cookie: str | None, out: Path, log=print) -> list[dict]:
    """GET every endpoint whose required params can be filled (never another method); save trimmed samples and the
    mismatches vs the schema."""
    rows = []
    for ep in (e for e in eps if e["method"] == "GET"):
        pp, qq, why = _fill(ep)
        if why:
            rows.append({"endpoint": ep["id"], "skipped": why})
            continue
        path = re.sub(r"\{(\w+)\}", lambda m: str(pp[m.group(1)]), ep["path"])
        url = host.rstrip("/") + base + path + (f"?{urlencode(qq)}" if qq else "")
        try:
            status, body = S.fetch(url, cookie)
        except Exception as e:
            rows.append({"endpoint": ep["id"], "url": url, "error": str(e)[:200]})
            continue
        row = {"endpoint": ep["id"], "url": url, "status": status}
        try:
            data = json.loads(body.decode("utf-8"))
        except ValueError:
            row["error"] = f"not JSON: {body[:120]!r}"
            rows.append(row)
            continue
        if 200 <= status < 300:
            probs = S.validate(data, ep.get("_response") or {})
            row["mismatches"] = [{"kind": k, "path": p, "message": msg} for k, p, msg in probs]
            name = (path.strip("/") or "_root") + ".json"
            f = out / "samples" / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(trim(data), ensure_ascii=False, indent=2), encoding="utf-8")
            row["sample"] = str(f.relative_to(out))
            row["sizes"] = {k: len(v) for k, v in (data.items() if isinstance(data, dict) else [("[]", data)])
                            if isinstance(v, list)}
        else:
            row["error"] = json.dumps(data, ensure_ascii=False)[:200]
        log(f"probe {ep['id']}: {status}" + (f", {len(row.get('mismatches', []))} mismatch(es)" if "mismatches" in row else ""))
        rows.append(row)
    return rows


# ------------------------------------------------------------------ plan

def _group_order(g: str, rs: list[dict]) -> tuple:
    order = [r["route"] for r in rs]
    return (0, order.index(g)) if g in order else (1, 0) if g == "app" else (2, 0)


def build(project: Path, schema: str | None = None, design: Path | None = None, do_probe: bool = False,
          cookie: str | None = None, host: str | None = None, log=print) -> dict:
    doc, src, schema_problems = load_project_schema(project, schema, log)
    base = S.base_path(doc)
    eps = S.endpoints(doc)
    stack = detect_stack(project)
    env = read_env(project)
    qc = stack["query_client"]["name"]
    codes = {}
    for e in eps:
        c = code(e, stack)
        c["_qc"] = qc
        codes[e["id"]] = c
    groups, rs = file_groups(project)
    todos = scan_todos(project, groups)
    match_todos(todos, eps, mapping_notes(design))
    eff = effects(eps)
    for mid, res in eff.items():
        for s in res["set"]:
            s["code"] = effect_code(s, s["kind"], codes[s["get"]])
        for i in res["invalidate"]:
            i["code"] = codes[i["get"]]["invalidate"]
    wide = app_wide(project, eps, stack, groups)
    issued = {q["endpoint"] for q in wide["queries"]}
    used: dict[str, set] = {}
    for t in todos:
        for mt in t["matches"]:
            if mt["score"] >= 0.3 and mt["endpoint"].startswith("GET "):
                used.setdefault(mt["endpoint"], set()).update(t["groups"])
    no_params = {e["id"] for e in eps if e["method"] == "GET" and not any(p["required"] for p in e["params"])}
    prefetch = [{"endpoint": k, "groups": sorted(v, key=lambda g: _group_order(g, rs))} for k, v in sorted(used.items())
                if len(v) >= 2 and k in no_params and k not in issued]
    host = host or (f"{urlsplit(src).scheme}://{urlsplit(src).netloc}" if "://" in src else None)
    if do_probe and not host:
        raise SystemExit("--probe needs --host (the schema was not loaded from a URL)")
    return {"project": str(project), "schema": {"source": src, "base_path": base, "problems": schema_problems,
                                                "title": (doc.get("info") or {}).get("title"),
                                                "version": (doc.get("info") or {}).get("version")},
            "host": host, "stack": {k: v for k, v in stack.items() if k not in ("ops", "exports", "types")},
            "stack_problems": stack_problems(project, stack, eps, base, env),
            "generated_only": [{"endpoint": f"{m} {p}", "names": sorted(n for n in stack["exports"] if n.startswith(fn)
                                                                       and n[len(fn):] in ("Options", "QueryKey",
                                                                                           "Mutation", "InfiniteOptions",
                                                                                           "InfiniteQueryKey"))}
                               for (m, p), fn in sorted(stack.get("ops", {}).items())
                               if not any(e["method"] == m and e["path"] == p for e in eps)],
            "routes": [{"route": r["route"], "component": r["component"], "file": rel(project, r["file"])} for r in rs],
            "endpoints": [{**S.public(e), "code": {k: v for k, v in codes[e["id"]].items() if not k.startswith("_")}}
                          for e in eps],
            "app_wide": {**wide, "prefetch": prefetch}, "effects": eff, "todos": todos,
            "stubs": scan_stubs(project, groups), "route_actions": route_actions(todos, eps, eff, rs),
            "probe": None, "_eps": eps}


def route_actions(todos: list[dict], eps: list[dict], eff: dict, rs: list[dict]) -> dict[str, list[dict]]:
    """Mutations to wire per route group: those an action TODO matches (near-ties kept), those whose id comes from a
    list read on the route ('/streak/{id}' when the route shows /config streaks), those named like the route."""
    out: dict[str, list[dict]] = {}

    def add(g: str, mid: str, why: str) -> None:
        lst = out.setdefault(g, [])
        if not any(x["endpoint"] == mid for x in lst):
            lst.append({"endpoint": mid, "why": why})
    reads: dict[str, set] = {}
    for t in todos:
        if t["action"]:
            top = t["matches"][0]["score"] if t["matches"] else 0
            for m in [m for m in t["matches"] if m["score"] >= 0.8 * top][:2]:
                for g in t["groups"]:
                    add(g, m["endpoint"], f"TODO `{t['text']}` ({t['file']}:{t['lines'][0]})")
        else:
            for m in t["matches"]:
                if m["score"] >= 0.1:
                    for g in t["groups"]:
                        reads.setdefault(g, set()).add((m["endpoint"], m["path"].split("[]")[0]))
    muts = [e for e in eps if e["method"] != "GET"]
    for g, rd in reads.items():
        for m in muts:
            for s in eff.get(m["id"], {}).get("id_sources", []):
                if (s["get"], s["path"].split("[]")[0]) in rd:
                    add(g, m["id"], f"its `{s['param']}` comes from {s['get']} `{s['path']}`, read on this route")
    for r in rs:
        rt = toks(r["route"]) | toks(r["component"])
        for m in muts:
            segs = segments(m["path"])
            if segs and segs[0] & rt:
                add(r["route"], m["id"], f"path named like the route ({r['component']})")
    return out


def _fields_line(ep: dict, limit: int = 14) -> str:
    rows = [r for r in ep["response"]["fields"] if r["path"].count(".") <= 1]
    s = ", ".join(f"{r['path']}: {r['type']}" + ("" if r["required"] else "?") for r in rows[:limit])
    return s + (f", … ({len(ep['response']['fields'])} fields in api.json)" if len(rows) > limit else "")


def _req_line(ep: dict, eff: dict) -> str:
    srcs = {(s["param"]): s for s in eff.get("id_sources", [])}
    parts = []
    for p in ep["params"]:
        where = srcs.get(p["name"])
        parts.append(f"{p['in']} `{p['name']}`: {p['type']}{'' if p['required'] else '?'}"
                     + (f" ← {where['get']} `{where['path']}`" if where else ""))
    for r in (ep["body"] or {}).get("fields", []):
        if "." in r["path"]:
            continue
        where = srcs.get(r["path"])
        parts.append(f"body `{r['path']}`: {r['type']}{'' if r['required'] else '?'}"
                     + (f" ← {where['get']} `{where['path']}`" if where else " ← UI state / user input"))
    if ep["body"] and ep["body"]["content_type"] != "application/json":
        parts.append(f"body is {ep['body']['content_type']} (openapi-fetch: FormData + bodySerializer)")
    return "; ".join(parts) or "none"


def _getter_for(plan: dict, ep_id: str) -> dict | None:
    return next((g for g in plan["app_wide"]["getters"] if g["endpoint"] == ep_id), None)


def getter_name(ep: dict) -> str:
    """Name for a new cache getter: getState (operationId getState), getConfig (GET /config)."""
    name = camel(ep.get("operation_id") or " ".join(w for w in words(ep["path"])))
    return name if name.startswith("get") else camel("get " + name)


def render(plan: dict) -> str:
    eps = {e["id"]: e for e in plan["endpoints"]}
    eff = plan["effects"]
    st = plan["stack"]
    probes = {p["endpoint"]: p for p in plan["probe"] or []}
    L = [f"# API plan — {Path(plan['project']).name}", ""]
    L.append(f"Schema `{plan['schema']['source']}` ({plan['schema']['title']} {plan['schema']['version']}), base path "
             f"`{plan['schema']['base_path']}`, {len(eps)} endpoints. Stack **{st['kind']}**"
             + (f": `{st['api']}` from `{st['spec']}`" if st["kind"] == "openapi-react-query" else
                f": generated `{st['rq_spec']}`" if st["kind"] == "hey-api" else "")
             + f", `{st['query_client']['name']}` from `{st['query_client']['spec']}`"
             + (f", `readCache` from `{st['read_cache']}`" if st.get("read_cache") else "") + ".")
    L += ["", "Rule: after a mutation, `setQueryData` with what the response returns; `invalidateQueries` for what the "
          "action changes but the response does not return. Confirm each effect with the requirement. Keys must match "
          "exactly (same init object) for `readCache` / `setQueryData`; `invalidateQueries` matches by prefix.", ""]
    # app-wide
    w = plan["app_wide"]
    L.append("## App-wide data")
    for q in w["queries"]:
        g = _getter_for(plan, q["endpoint"])
        L.append(f"- {q['endpoint']} already queried by `{q['fn']}` ({q['file']}:{q['line']})"
                 + (f", mounted in {', '.join(q['mounted'])}" if q.get("mounted") else ", not mounted app-wide")
                 + (f" → read it with `{g['fn']}()` ({g['file']}), never re-query" if g else
                    " → add a getter, never re-query"))
    for g in w["getters"]:
        if not any(q["endpoint"] == g["endpoint"] for q in w["queries"]):
            L.append(f"- getter `{g['fn']}()` ({g['file']}:{g['line']}) reads {g['endpoint']} but nothing queries it "
                     "app-wide")
    for p in w["prefetch"]:
        c = eps[p["endpoint"]]["code"]
        L.append(f"- prefetch {p['endpoint']} (no params, used by {', '.join(p['groups'])}): `{c['read']}` in the app "
                 f"root + getter `export const {getter_name(eps[p['endpoint']])} = () => {c['cache']}`")
    if not (w["queries"] or w["prefetch"]):
        L.append("- none")
    probs = plan["schema"]["problems"] + plan["stack_problems"]
    if probs:
        L += ["", "Open points:"] + [f"- {p}" for p in probs]
    L.append("")
    # per route
    order = sorted({g for t in plan["todos"] for g in t["groups"]} | {r["route"] for r in plan["routes"]},
                   key=lambda g: _group_order(g, [{"route": r["route"]} for r in plan["routes"]]))
    placed = set()
    for g in order:
        ts = [t for t in plan["todos"] if g in t["groups"]]
        r = next((r for r in plan["routes"] if r["route"] == g), None)
        title = (f"Route `{g}` — {r['component']} ({r['file']})" if r else
                 "App layout (rendered on every route: header, modals)" if g == "app" else "Files no route imports")
        L += [f"## {title}", ""]
        reads = [t for t in ts if not t["action"]]
        acts = [t for t in ts if t["action"]]
        refs = []
        if reads:
            L.append("### Reads")
            for t in reads:
                L.append(_todo_line(t))
                refs += [m["endpoint"] for m in t["matches"][:1] if m["score"] >= 0.1]
        stubs = [s for s in plan["stubs"] if g in s["groups"]]
        ra = plan["route_actions"].get(g, [])
        mids = [x["endpoint"] for x in ra]
        why = {x["endpoint"]: x["why"] for x in ra}
        if acts or stubs or mids:
            L += ["", "### Actions"]
            for t in acts:
                L.append(_todo_line(t))
            for s in stubs:
                L.append(f"- stub {s['what']}: {s['file']}:{s['line']} `{s['code']}`")
        for mid in mids:
            placed.add(mid)
            L += _action_block(eps[mid], eff.get(mid, {}), eps, plan, why.get(mid))
            refs += [x["get"] for x in eff.get(mid, {}).get("set", []) + eff.get(mid, {}).get("invalidate", [])]
        refs = list(dict.fromkeys(refs))
        if refs:
            L += ["", "### Endpoints used here"]
            for rid in refs:
                L += _endpoint_ref(eps[rid], plan, probes.get(rid))
        L.append("")
    rest = [e for e in plan["endpoints"] if e["method"] != "GET" and e["id"] not in placed]
    if rest:
        L += ["## Actions no TODO points at", ""]
        for e in rest:
            L += _action_block(e, eff.get(e["id"], {}), eps, plan)
        L.append("")
    L += ["## Endpoint index", ""]
    for e in plan["endpoints"]:
        c = e["code"]
        L.append(f"- {e['id']}" + (f" ({e['operation_id']})" if e.get("operation_id") else "") + ": "
                 + (f"`{c.get('read')}` · key `{c.get('key')}`" if e["method"] == "GET" else f"`{c.get('hook')}`")
                 + (" — derived" if c.get("derived") else ""))
    for g in plan.get("generated_only", []):
        L.append(f"- {g['endpoint']} — only in the generated client: {', '.join(f'`{n}`' for n in g['names'])}")
    L.append("")
    if plan["probe"] is not None:
        L += ["## Probe (real GET samples)", ""]
        for p in plan["probe"]:
            if "skipped" in p:
                L.append(f"- {p['endpoint']}: skipped — {p['skipped']}")
            elif "error" in p:
                L.append(f"- {p['endpoint']}: {p.get('status', '')} {p['error']}")
            else:
                mm = p["mismatches"]
                errs = [f"{m['path']}: {m['message']}" for m in mm if m["kind"] == "error"]
                extra = [m["path"] for m in mm if m["kind"] == "extra"]
                empty = [m["path"] for m in mm if m["kind"] == "empty"]
                L.append(f"- {p['endpoint']}: {p['status']} → `{p['sample']}`"
                         + (f" (lists: {', '.join(f'{k}={v}' for k, v in p['sizes'].items())})" if p["sizes"] else "")
                         + ("" if mm else " — matches the schema")
                         + (f"; mismatches: {'; '.join(errs[:6])}" if errs else "")
                         + (f"; extra: {', '.join(extra[:8])}" if extra else "")
                         + (f"; empty: {', '.join(empty[:6])}" if empty else ""))
        L.append("")
    return "\n".join(L)


def _todo_line(t: dict) -> str:
    lines = t["lines"]
    where = f"{t['file']}:{lines[0]}" + (f" (+{len(lines) - 1} same)" if len(lines) > 1 else "")
    ctx = " ⏎ ".join(f"`{c}`" for c in t["context"])
    short = lambda s: s if len(s) <= 60 else s[:57] + "…"
    cands = " · ".join(f"{m['endpoint']}" + (f" `{m['path']}` {short(m['type'])}" if m["path"] else
                                             " (whole response)" if m["endpoint"].startswith("GET ") else "")
                       + f" ({m['score']})"
                       for m in t["matches"]) or "no candidate (not in the schema? ask)"
    return f"- `{t['text']}` — {where}" + (f" · {ctx}" if ctx else "") + f"\n  → {cands}"


def _action_block(ep: dict, eff: dict, eps: dict, plan: dict, why: str | None = None) -> list[str]:
    c = ep["code"]
    L = ["", f"#### {ep['id']}" + (f" ({ep['operation_id']})" if ep.get("operation_id") else "")
         + (" — names derived, not found in the generated client" if c.get("derived") else ""),
         *([f"- why here: {why}"] if why else []),
         f"- code: `{c.get('hook')}` → `{c.get('call')}`",
         f"- request: {_req_line(ep, eff)}",
         f"- response {ep['response']['status']}: {ep['response']['ref'] or ep['response']['type']} — {_fields_line(ep)}"]
    sets, invs, checks = eff.get("set", []), eff.get("invalidate", []), eff.get("check", [])
    if not (sets or invs):
        L.append("- cache: no GET is updated by this response and none is clearly changed: confirm with the requirement")
    for s in sets:
        what = {"replace": "replace", "merge": f"merge {', '.join(s.get('fields', []))}",
                "append": f"append `{s.get('source')}` to {s.get('target')}",
                "upsert": f"upsert {s.get('source')} into {s.get('target')} by {s.get('id_key')}"}[s["kind"]]
        L.append(f"- setQueryData {s['get']} ({what}): `{s['code']}`"
                 + (f"; not returned (assumed unchanged by this action: invalidate if the requirement says otherwise): "
                    f"{', '.join(s['not_returned'])}" if s.get("not_returned") else ""))
    for i in invs:
        L.append(f"- invalidate {i['get']}" + (f" ({', '.join(i['fields'])})" if i["fields"] else "")
                 + f": `{i['code']}` — {'; '.join(i['reasons'])}")
    for ch in checks:
        L.append(f"- check {ch['get']}: {'; '.join(ch['reasons'])}")
    return L


def _endpoint_ref(ep: dict, plan: dict, pr: dict | None) -> list[str]:
    c = ep["code"]
    g = _getter_for(plan, ep["id"])
    issued = [q for q in plan["app_wide"]["queries"] if q["endpoint"] == ep["id"]]
    L = [f"- **{ep['id']}**" + (f" ({ep['operation_id']})" if ep.get("operation_id") else "")
         + (" — names derived" if c.get("derived") else "")]
    if ep["method"] == "GET":
        if issued:
            L.append(f"  - already queried app-wide by `{issued[0]['fn']}`"
                     + (f"; read with `{g['fn']}()` ({g['file']})" if g else f"; read with `{c['cache']}`"))
        L.append(f"  - read: `{c['read']}` · key `{c['key']}` · type `{c['type']}`")
        if ep["params"]:
            L.append("  - params: " + ", ".join(f"{p['in']} {p['name']}: {p['type']}{'' if p['required'] else '?'}"
                                                + (f" = {p['default']}" if "default" in p else "") for p in ep["params"]))
        L.append(f"  - fields: {_fields_line(ep, 24)}")
        if pr and pr.get("sample"):
            L.append(f"  - sample: `{pr['sample']}`" + (f" ({len([m for m in pr['mismatches'] if m['kind'] == 'error'])} "
                                                         "schema mismatch(es), see Probe)" if any(m['kind'] == 'error' for m in pr['mismatches']) else ""))
    return L


def run(project: Path, out: Path, schema: str | None = None, design: Path | None = None, do_probe: bool = False,
        cookie: str | None = None, host: str | None = None, log=print) -> dict:
    plan = build(project, schema, design, do_probe, cookie, host, log)
    out.mkdir(parents=True, exist_ok=True)
    if do_probe:
        if not cookie:
            log("probe: no --cookie / PSD2UI_COOKIE: endpoints behind login will answer 401")
        plan["probe"] = probe(plan.pop("_eps"), plan["host"], plan["schema"]["base_path"], cookie, out, log)
    else:
        plan.pop("_eps")
    (out / "api.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (out / "API_PLAN.md").write_text(render(plan), encoding="utf-8")
    n_act = sum(1 for t in plan["todos"] if t["action"])
    log(f"api: {len(plan['endpoints'])} endpoints, {len(plan['todos'])} TODO group(s) ({n_act} actions), "
        f"{len(plan['effects'])} mutations -> {out / 'API_PLAN.md'}, {out / 'api.json'}")
    for p in plan["schema"]["problems"] + plan["stack_problems"]:
        log(f"open point: {p}")
    return plan
