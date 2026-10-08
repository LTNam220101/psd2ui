"""OpenAPI helpers shared by `api` (wiring plan) and `verify-api` (runtime check): load a schema (URL or file, YAML or
JSON), inline every `$ref` while remembering its name, flatten request/response shapes into field rows, and validate
real payloads against them. Pure functions, no project knowledge."""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import yaml

METHODS = ("get", "post", "put", "patch", "delete")
GENERIC = {"id", "name", "status", "type", "message", "success", "code", "createdAt", "updatedAt", "data"}


def fetch(url: str, cookie: str | None = None, timeout: float = 20.0) -> tuple[int, bytes]:
    """GET a URL (status, body); HTTP errors return their status instead of raising, network errors raise."""
    req = urllib.request.Request(url, headers={"User-Agent": "psd2ui-api", "Accept": "application/json, */*",
                                               **({"Cookie": cookie} if cookie else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def load(src: str, base: Path | None = None) -> dict:
    """A schema from a URL or a file (relative to `base`). YAML is a superset of JSON, so one parser reads both."""
    if re.match(r"https?://", src):
        status, body = fetch(src)
        if status != 200:
            raise ValueError(f"{src}: HTTP {status}")
        text = body.decode("utf-8")
    else:
        p = Path(src) if base is None or Path(src).is_absolute() else base / src
        text = p.read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    if not isinstance(doc, dict) or "paths" not in doc:
        raise ValueError(f"{src}: not an OpenAPI document (no paths)")
    return doc


def base_path(doc: dict) -> str:
    """Path prefix of every endpoint (`servers[0].url`, absolute or not): '/api/app' -> requests go to <host>/api/app/me."""
    url = ((doc.get("servers") or [{}])[0] or {}).get("url", "") or ""
    return (urlsplit(url).path if "://" in url else url).rstrip("/")


def _pointer(doc: dict, ref: str):
    node = doc
    for part in ref.lstrip("#/").split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def deref(node, doc: dict, seen: tuple = ()):
    """Inline `$ref`s (the target keeps its name as `x-ref`, so shapes can be compared by name later) and fold OpenAPI
    3.1 null unions (`anyOf: [X, {type: null}]`, `type: [X, null]`) into `nullable: true` on X. Cycles stop at the
    repeated ref (`x-cycle`)."""
    if isinstance(node, list):
        return [deref(x, doc, seen) for x in node]
    if not isinstance(node, dict):
        return node
    if isinstance(node.get("$ref"), str):
        ref = node["$ref"]
        name = ref.rsplit("/", 1)[-1]
        if ref in seen:
            return {"x-ref": name, "x-cycle": True}
        out = deref(_pointer(doc, ref), doc, seen + (ref,))
        return {**out, "x-ref": name} if isinstance(out, dict) else out
    out = {k: deref(v, doc, seen) if k not in ("enum", "required", "example", "examples", "default") else v
           for k, v in node.items()}
    for key in ("anyOf", "oneOf"):
        alts = out.get(key)
        if isinstance(alts, list) and any(isinstance(a, dict) and a.get("type") == "null" for a in alts):
            rest = [a for a in alts if not (isinstance(a, dict) and a.get("type") == "null")]
            out.pop(key)
            out = {**out, **rest[0]} if len(rest) == 1 else {**out, key: rest}
            out["nullable"] = True
    t = out.get("type")
    if isinstance(t, list) and "null" in t:
        rest = [x for x in t if x != "null"]
        out = {**out, "type": rest[0] if len(rest) == 1 else rest, "nullable": True}
    return out


def is_array(n: dict) -> bool:
    return isinstance(n, dict) and (n.get("type") == "array" or ("items" in n and "properties" not in n))


def is_object(n: dict) -> bool:
    return isinstance(n, dict) and (n.get("type") == "object" or "properties" in n) and not is_array(n)


def title(n: dict) -> str | None:
    """Readable name of a $ref'd schema: 'SpinReward (def-3)' when it has a title."""
    if not isinstance(n, dict) or not n.get("x-ref"):
        return None
    return f"{n['title']} ({n['x-ref']})" if n.get("title") else n["x-ref"]


def type_of(n) -> str:
    """Compact TypeScript-like type: 'integer', 'string(date-time) | null', 'SpinReward[]', 'enum(a|b)'."""
    if not isinstance(n, dict) or not n:
        return "any"
    if "enum" in n:
        vals = [json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v for v in n["enum"]]
        base = "enum(" + "|".join(vals[:8]) + ("|…" if len(vals) > 8 else "") + ")"
    elif "const" in n:
        base = f"const {json.dumps(n['const'], ensure_ascii=False)}"
    elif is_array(n):
        base = f"{type_of(n.get('items') or {})}[]".replace(" | null[]", "[] (items nullable)")
    elif isinstance(n.get("anyOf") or n.get("oneOf"), list):
        base = " | ".join(type_of(a) for a in (n.get("anyOf") or n.get("oneOf")))
    elif is_object(n):
        base = n.get("title") or n.get("x-ref") or ("object" if n.get("properties") else
                                                     f"map<{type_of(n.get('additionalProperties'))}>"
                                                     if isinstance(n.get("additionalProperties"), dict) else "object")
    elif isinstance(n.get("type"), list):
        base = " | ".join(n["type"])
    else:
        base = n.get("type", "any") + (f"({n['format']})" if n.get("format") and n.get("format") != "binary"
                                       else "(file)" if n.get("format") == "binary" else "")
    return base + (" | null" if n.get("nullable") else "")


def id_key(n: dict) -> str | None:
    """Key that identifies an item of a list: `id`, else the single required `<x>Id` property."""
    props = (n or {}).get("properties") or {}
    if "id" in props:
        return "id"
    ids = [k for k in (n.get("required") or []) if k.endswith("Id") and k in props]
    return ids[0] if len(ids) == 1 else None


def fields(n: dict, path: str = "", required: bool = True, depth: int = 0) -> list[dict]:
    """Field rows of a shape: dotted paths, `[]` for array items ('rewards[].id', root array '[].id'). Arrays of objects
    carry their item `$ref` and `id` key, which is what upserts and list rendering need."""
    rows = []
    if not isinstance(n, dict):
        return rows
    if path:
        row = {"path": path, "type": type_of(n), "required": required, "nullable": bool(n.get("nullable"))}
        it = n.get("items") if is_array(n) else None
        if isinstance(it, dict) and is_object(it):
            row.update({k: v for k, v in (("item_ref", it.get("x-ref")), ("id_key", id_key(it))) if v})
        if n.get("description"):
            row["note"] = n["description"]
        rows.append(row)
    if depth >= 6 or n.get("x-cycle"):
        return rows
    if is_array(n):
        it = n.get("items") or {}
        if is_object(it):
            rows += _children(it, path + "[]", depth)
    elif is_object(n):
        rows += _children(n, path, depth)
    elif not path:
        rows.append({"path": "(root)", "type": type_of(n), "required": True, "nullable": bool(n.get("nullable"))})
    return rows


def _children(n: dict, path: str, depth: int) -> list[dict]:
    req = set(n.get("required") or [])
    rows = []
    for k, v in (n.get("properties") or {}).items():
        rows += fields(v, f"{path}.{k}" if path else k, k in req, depth + 1)
    return rows


def signature(n: dict) -> tuple:
    """Structural identity of an inline shape (two endpoints returning the same inline object)."""
    return tuple((r["path"], r["type"], r["required"]) for r in fields(n))


# ------------------------------------------------------------------ endpoints

def _json_schema(content: dict | None) -> tuple[str | None, dict | None]:
    if not content:
        return None, None
    ct = "application/json" if "application/json" in content else next(iter(content))
    return ct, (content[ct] or {}).get("schema")


def endpoints(doc: dict) -> list[dict]:
    """Every operation with resolved params, body and first 2xx response. Resolved schemas sit under `_body` /
    `_response` (internal: not dumped)."""
    out = []
    for path, item in (doc.get("paths") or {}).items():
        item = deref(item, doc)
        for m in METHODS:
            op = item.get(m)
            if not isinstance(op, dict):
                continue
            params = []
            for p in (item.get("parameters") or []) + (op.get("parameters") or []):
                s = p.get("schema") or {}
                params.append({"name": p["name"], "in": p.get("in"), "required": bool(p.get("required")),
                               "type": type_of(s), **({"default": s["default"]} if "default" in s else {}),
                               "_schema": s})
            rb = op.get("requestBody") or {}
            ct, body = _json_schema(rb.get("content"))
            codes = sorted(c for c in (op.get("responses") or {}) if str(c).startswith("2"))
            code = codes[0] if codes else None
            rct, resp = _json_schema(((op.get("responses") or {}).get(code) or {}).get("content")) if code else (None, None)
            out.append({
                "id": f"{m.upper()} {path}", "method": m.upper(), "path": path,
                "operation_id": op.get("operationId"), "tags": op.get("tags") or [],
                "summary": op.get("summary") or op.get("description"),
                "params": params,
                "body": None if body is None else {"content_type": ct, "required": bool(rb.get("required")),
                                                   "ref": title(body), "type": type_of(body), "fields": fields(body)},
                "response": {"status": str(code) if code else None, "content_type": rct,
                             "ref": title(resp) if resp else None, "type": type_of(resp) if resp else None,
                             "fields": fields(resp) if resp else []},
                "_body": body, "_response": resp,
            })
    return out


def public(ep: dict) -> dict:
    """Endpoint without internal (resolved schema) keys, for api.json."""
    return {k: ([{kk: vv for kk, vv in p.items() if not kk.startswith("_")} for p in v] if k == "params" else v)
            for k, v in ep.items() if not k.startswith("_")}


def path_regex(path: str) -> re.Pattern:
    """'/streak/{id}' -> regex matching '/streak/12' (one segment per parameter)."""
    return re.compile("^" + re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", re.escape(path)) + "$")


def match(eps: list[dict], method: str, path: str) -> tuple[dict | None, dict]:
    """The endpoint serving METHOD path (literal paths before templated ones) + its path params."""
    for ep in sorted((e for e in eps if e["method"] == method.upper()), key=lambda e: e["path"].count("{")):
        m = path_regex(ep["path"]).match(path)
        if m:
            return ep, m.groupdict()
    return None, {}


# ------------------------------------------------------------------ validation

def _is(v, t: str) -> bool:
    return {"integer": lambda: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda: isinstance(v, (int, float)) and not isinstance(v, bool),
            "string": lambda: isinstance(v, str), "boolean": lambda: isinstance(v, bool),
            "array": lambda: isinstance(v, list), "object": lambda: isinstance(v, dict),
            "null": lambda: v is None}.get(t, lambda: True)()


def validate(v, n, path: str = "", out: list | None = None) -> list[tuple[str, str, str]]:
    """Problems of a real value vs its schema: (kind, path, message). kind 'error' = the client code would read the
    wrong thing (null where not nullable, missing required, wrong type, value outside the enum); 'extra' = field the
    schema does not declare; 'empty' = empty array (the sample shows no item shape)."""
    out = [] if out is None else out
    where = path or "(root)"
    if not isinstance(n, dict) or not n or n.get("x-cycle"):
        return out
    if v is None:
        if not n.get("nullable") and n.get("type") not in (None, "null") and "anyOf" not in n and "oneOf" not in n:
            out.append(("error", where, "null but not nullable"))
        return out
    alts = n.get("anyOf") or n.get("oneOf")
    if isinstance(alts, list):
        tries = [validate(v, a, path, []) for a in alts]
        if all(any(k == "error" for k, *_ in t) for t in tries):
            out.append(("error", where, f"matches none of {type_of(n)}"))
        else:
            out += next(t for t in tries if not any(k == "error" for k, *_ in t))
        return out
    if "enum" in n and v not in n["enum"]:
        out.append(("error", where, f"{json.dumps(v, ensure_ascii=False)[:40]} not in {type_of({'enum': n['enum']})}"))
        return out
    if "const" in n and v != n["const"]:
        out.append(("error", where, f"{json.dumps(v)[:40]} != const {json.dumps(n['const'])}"))
        return out
    t = n.get("type") or ("object" if "properties" in n else "array" if "items" in n else None)
    types = t if isinstance(t, list) else [t] if t else []
    if types and not any(_is(v, x) for x in types):
        out.append(("error", where, f"expected {type_of(n)}, got {type(v).__name__} {json.dumps(v, ensure_ascii=False)[:40]}"))
        return out
    if isinstance(v, list):
        if not v:
            out.append(("empty", where, "empty array"))
        for i, x in enumerate(v[:50]):
            validate(x, n.get("items") or {}, f"{path}[{i}]", out)
    elif isinstance(v, dict) and ("properties" in n or "additionalProperties" in n or t == "object"):
        props = n.get("properties") or {}
        for k in n.get("required") or []:
            if k not in v:
                out.append(("error", f"{path}.{k}" if path else k, "missing required field"))
        for k, x in v.items():
            p = f"{path}.{k}" if path else k
            if k in props:
                validate(x, props[k], p, out)
            elif isinstance(n.get("additionalProperties"), dict):
                validate(x, n["additionalProperties"], p, out)
            elif props and n.get("additionalProperties") is not True:
                out.append(("extra", p, "field not in the schema"))
    return out


def coerce_query(value: str, schema: dict):
    """Query/path params arrive as strings: convert them to the schema type before validating."""
    t = (schema or {}).get("type")
    try:
        if t == "integer" and re.fullmatch(r"-?\d+", value):
            return int(value)
        if t == "number":
            return float(value)
        if t == "boolean" and value in ("true", "false"):
            return value == "true"
        if t == "array":
            return [coerce_query(x, schema.get("items") or {}) for x in value.split(",")]
    except ValueError:
        pass
    return value


def check_params(ep: dict, path_params: dict, query: dict) -> list[tuple[str, str, str]]:
    """Path/query params of a real request vs the endpoint's declared params."""
    out = []
    declared = {(p["in"], p["name"]): p for p in ep["params"]}
    for p in ep["params"]:
        if p["in"] not in ("path", "query"):
            continue
        have = path_params if p["in"] == "path" else query
        if p["name"] not in have:
            if p["required"]:
                out.append(("error", f"{p['in']}.{p['name']}", "missing required param"))
            continue
        validate(coerce_query(have[p["name"]], p["_schema"]), p["_schema"], f"{p['in']}.{p['name']}", out)
    for k in query:
        if ("query", k) not in declared:
            out.append(("extra", f"query.{k}", "param not in the schema"))
    return out
