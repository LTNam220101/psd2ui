"""Convert the LLM's static HTML + CSS layout into a React page (index.tsx + Style.module.scss).

Targets the conventions of the Vite + React + TS + SCSS-module projects (e.g. FCM.challenge-react-2026):
  - classes are read from `style` (CSS module) with bracket access, multi-class elements use `clsx`;
  - every PSD px length goes through the project's `px2res` mixin (vh on wide screens, vw below the
    stage aspect ratio via `@include widescreen`), or its hand-expanded equivalent where the mixin
    cannot express the value (commas, functions, custom properties).

Stdlib only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

__all__ = ["convert", "convert_modal", "convert_alert", "theme_scss", "split_header"]


def convert(html: str, css: str, component: str, *, stage_w: int = 1920, stage_h: int = 1080,
            image_prefix: str = "/images/", stage: bool = True, stage_background: str | None = None,
            module: str = "./Style.module.scss") -> tuple[str, str]:
    """Return (tsx_source, scss_source) for src/pages/<component>/index.tsx + Style.module.scss.
    stage=False: a component that is not a page (no forced `.stage` rule). stage_background="transparent": the
    page's background lives on the root layout (shared event background), so `.stage` gets none."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", component):
        raise ValueError(f"component must be a valid JS identifier, got {component!r}")
    if stage_w <= 0 or stage_h <= 0:
        raise ValueError(f"stage size must be positive, got {stage_w}x{stage_h}")
    tsx = _html_to_tsx(html, component, image_prefix, module)
    scss = _css_to_scss(css, component, stage_w=stage_w, stage_h=stage_h, image_prefix=image_prefix,
                        stage=stage, stage_background=stage_background)
    return tsx, scss


def split_header(html: str, css: str) -> tuple[str, str, str, str, str | None] | None:
    """Cut the element marked data-header out of a page layout -> (page html, page css, header html, header css,
    note), or None when there is none. The header root becomes <header> with z-index 500 (above every page
    backdrop), placed relative to the stage: offsets of absolutely positioned ancestors are added to its left/top
    (note says so when an ancestor is laid out by flow/flex and the offset cannot be known). Rules that only touch
    header classes move with it, @keyframes are kept on both sides."""
    root = _tree(html)
    path = _path_to_attr(root, "data-header")
    if path is None:
        return None
    *ancestors, el = path
    ancestors[-1].children.remove(el)
    el.tag = "header"
    el.attrs = [(k, v) for k, v in el.attrs if k != "data-header"]
    if not _classes(el):
        el.attrs.append(("class", "event-header"))
    root_cls = _classes(el)[0]
    head_classes = {c for n in [el, *_walk_el(el)] for c in _classes(n)}
    items = _parse_css(_strip_comments(css))
    rules = {it.prelude.strip(): it for it in items if isinstance(it, _Block)}

    def px(cls: str, prop: str) -> float | None:
        rule = rules.get(f".{cls}")
        d = next((c for c in rule.children if isinstance(c, _Decl) and c.prop == prop), None) if rule else None
        m = re.fullmatch(r"(-?[\d.]+)px", d.value.strip()) if d else None
        return float(m.group(1)) if m else None

    dx = dy = 0.0
    note = None
    for anc in ancestors[1:]:  # ancestors[0] is the document root
        cls = _classes(anc)
        if not cls or cls[0] == "stage":
            continue
        x, y = px(cls[0], "left"), px(cls[0], "top")
        if x is None or y is None:
            note = f"ancestor .{cls[0]} has no px left/top: check the header position"
            continue
        dx, dy = dx + x, dy + y
    page_items, head_items = [], []
    for it in items:
        if isinstance(it, _Block) and re.match(r"@(?:-\w+-)?keyframes", it.prelude):
            page_items.append(it)
            head_items.append(it)
            continue
        cls = set(re.findall(r"\.([\w-]+)", it.prelude)) if isinstance(it, _Block) else set()
        (head_items if cls and cls <= head_classes else page_items).append(it)
    extra = [_Decl("z-index", "500", False), _Decl("pointer-events", "auto", False)]
    if dx or dy:
        x, y = px(root_cls, "left") or 0.0, px(root_cls, "top") or 0.0
        extra += [_Decl("left", f"{x + dx:g}px", False), _Decl("top", f"{y + dy:g}px", False)]
    own = rules.get(f".{root_cls}")
    if own is None:
        head_items.append(_Block(f".{root_cls}", extra))
    else:  # same rule, so the header position stays readable in one place
        props = {d.prop for d in extra}
        own.children = [c for c in own.children if not (isinstance(c, _Decl) and c.prop in props)] + extra
    return _to_html(root.children), _css_text(page_items), _to_html([el]), _css_text(head_items), note


def _path_to_attr(el: _Element, attr: str) -> list[_Element] | None:
    """[el, …ancestors…, element carrying `attr`] for the first such descendant."""
    for c in el.children:
        if isinstance(c, _Element):
            if any(k == attr for k, _ in c.attrs):
                return [el, c]
            sub = _path_to_attr(c, attr)
            if sub:
                return [el, *sub]
    return None


# --------------------------------------------------------------------------------------------- HTML

_VOID_TAGS = frozenset({"img", "br", "hr", "input", "meta", "link", "source", "wbr", "area", "col"})
_SKIP_TAGS = frozenset({"script", "style", "template"})
# Whitespace between two of these siblings is rendered by the browser, so it is kept as {' '}.
_INLINE_TAGS = frozenset({"span", "a", "img", "button", "strong", "em", "b", "i", "small", "label",
                          "sup", "sub", "code", "u", "s"})
_ATTR_RENAME = {"class": "className", "for": "htmlFor", "tabindex": "tabIndex"}
_HTML_WS = re.compile(r"[ \t\n\r\f]+")  # not \s: U+00A0 (&nbsp;) is significant
_JSX_SPECIAL = re.compile(r"[{}<>]|&(?=#?\w+;)")
_ASSET_SRC = re.compile(r"^(?:\./)?assets/")


@dataclass
class _Element:
    tag: str
    attrs: list[tuple[str, str | None]]
    children: list[_Element | str] = field(default_factory=list)


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Element("#root", [])
        self._stack = [self.root]
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if self._skip or tag in _SKIP_TAGS:
            self._skip += tag in _SKIP_TAGS
            return
        el = _Element(tag, attrs)
        self._stack[-1].children.append(el)
        if tag not in _VOID_TAGS:
            self._stack.append(el)

    def handle_startendtag(self, tag, attrs):
        if self._skip or tag in _SKIP_TAGS:
            return
        self._stack[-1].children.append(_Element(tag, attrs))

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip or tag in _VOID_TAGS:
            return
        for i in range(len(self._stack) - 1, 0, -1):
            if self._stack[i].tag == tag:
                del self._stack[i:]
                return
        # stray end tag: ignored

    def handle_data(self, data):
        if self._skip:
            return
        children = self._stack[-1].children
        if children and isinstance(children[-1], str):
            children[-1] += data
        else:
            children.append(data)

    # comments, doctype, processing instructions are dropped (no handlers)


def _html_to_tsx(html: str, component: str, image_prefix: str, module: str = "./Style.module.scss") -> str:
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    state = {"clsx": False}
    parts = _child_parts(builder.root.children)
    if len(parts) == 1 and isinstance(parts[0], _Element):
        body = _render(parts[0], 2, image_prefix, state)
    else:
        body = _render_children_block("<>", "</>", parts, 2, image_prefix, state)
    imports = ["import clsx from 'clsx'"] if state["clsx"] else []
    imports.append(f"import style from '{module}'")
    return "\n".join([
        *imports,
        "",
        f"const {component} = () => {{",
        "  return (",
        *body,
        "  )",
        "}",
        "",
        f"export default {component}",
        "",
    ])


def _is_inline(node: _Element | str | None) -> bool:
    return isinstance(node, str) or (isinstance(node, _Element) and node.tag in _INLINE_TAGS)


def _child_parts(children: list[_Element | str]) -> list[_Element | str]:
    """Collapse whitespace; drop inter-tag whitespace unless both neighbours are inline."""
    parts: list[_Element | str] = []
    for i, child in enumerate(children):
        if isinstance(child, _Element):
            parts.append(child)
            continue
        text = _HTML_WS.sub(" ", child)
        if text == " ":
            prev = children[i - 1] if i > 0 else None
            nxt = children[i + 1] if i + 1 < len(children) else None
            if prev is None or nxt is None or not (_is_inline(prev) and _is_inline(nxt)):
                continue
        if text:
            parts.append(text)
    if parts and isinstance(parts[0], str):
        parts[0] = parts[0].lstrip(" ")
    if parts and isinstance(parts[-1], str):
        parts[-1] = parts[-1].rstrip(" ")
    return [p for p in parts if not isinstance(p, str) or p]


def _escape_text(text: str) -> str:
    return _JSX_SPECIAL.sub(lambda m: "{'" + m.group(0) + "'}", text)


def _attr_value(value: str) -> str:
    if '"' in value or re.search(r"&#?\w+;", value):
        return "{" + json.dumps(value, ensure_ascii=False) + "}"
    return f'"{value}"'


def _render_attrs(el: _Element, image_prefix: str, state: dict) -> str:
    out: list[str] = []
    has_type = False
    for name, value in el.attrs:
        if name in ("data-psd", "data-field", "data-list", "data-anim", "data-header", "style") or name.startswith("on"):
            continue
        if name == "class":
            classes = (value or "").split()
            if state.get("global"):  # global stylesheet (_modal.scss): plain class names
                if classes:
                    out.append(f'className="{" ".join(classes)}"')
            elif len(classes) == 1:
                out.append(f"className={{style['{classes[0]}']}}")
            elif classes:
                state["clsx"] = True
                out.append("className={clsx(" + ", ".join(f"style['{c}']" for c in classes) + ")}")
            continue
        if name == "type":
            has_type = True
        if name == "src" and value is not None and el.tag == "img":
            value = _ASSET_SRC.sub(lambda _m: image_prefix, value, count=1)
        name = _ATTR_RENAME.get(name, name)
        out.append(name if value is None else f"{name}={_attr_value(value)}")
    if el.tag == "button" and not has_type:
        out.append('type="button"')
    return "".join(" " + a for a in out)


def _todo_comment(el: _Element, pad: str) -> list[str]:
    """data-field / data-list (from the requirement mapping) -> a TODO marking the API integration spot."""
    a = dict(el.attrs)
    if a.get("data-list"):
        return [f"{pad}{{/* TODO: replace with API: list {a['data-list']} (hardcoded items below) */}}"]
    if a.get("data-field"):
        return [f"{pad}{{/* TODO: replace with API: {a['data-field']} */}}"]
    return []


def _render(el: _Element, depth: int, image_prefix: str, state: dict) -> list[str]:
    pad = "  " * depth
    todo = _todo_comment(el, pad)
    attrs = _render_attrs(el, image_prefix, state)
    parts = [] if el.tag in _VOID_TAGS else _child_parts(el.children)
    if not parts:
        return todo + [f"{pad}<{el.tag}{attrs} />"]
    if len(parts) == 1 and isinstance(parts[0], str):
        return todo + [f"{pad}<{el.tag}{attrs}>{_escape_text(parts[0])}</{el.tag}>"]
    return todo + _render_children_block(f"<{el.tag}{attrs}>", f"</{el.tag}>", parts, depth, image_prefix, state)


def _render_children_block(open_tag: str, close_tag: str, parts: list[_Element | str], depth: int,
                           image_prefix: str, state: dict) -> list[str]:
    pad = "  " * depth
    lines = [pad + open_tag]
    last = len(parts) - 1
    for i, part in enumerate(parts):
        if isinstance(part, _Element):
            lines.extend(_render(part, depth + 1, image_prefix, state))
            continue
        # JSX trims whitespace at line edges next to tags, so significant edge spaces become {' '}.
        lead = "{' '}" if part.startswith(" ") and i > 0 else ""
        trail = "{' '}" if part.endswith(" ") and i < last and part.strip(" ") else ""
        text = _escape_text(part.strip(" "))
        lines.append(pad + "  " + (lead + text + trail if text else lead or "{' '}"))
    lines.append(pad + close_tag)
    return lines


# ---------------------------------------------------------------------------------------------- CSS

@dataclass
class _Decl:
    prop: str
    value: str
    important: bool


@dataclass
class _Block:
    prelude: str
    children: list[_Decl | _Block | str]  # str = at-statement such as `@import ...;`


_PX = re.compile(r"(?<![\w.#-])([+-]?)(\d+(?:\.\d+)?|\.\d+)px\b", re.I)
_ZERO = re.compile(r"[+-]?(?:0+(?:\.0*)?|\.0+)(?:px)?", re.I)
_IMPORTANT = re.compile(r"\s*!\s*important\s*$", re.I)
_URL_ASSET = re.compile(r"""url\(\s*(['"]?)(?:\./)?assets/(.*?)\1\s*\)""", re.I | re.S)
_CALC_FN = re.compile(r"\b(?:calc|min|max|clamp)\(", re.I)


def _strip_comments(css: str) -> str:
    out, i, n = [], 0, len(css)
    while i < n:
        c = css[i]
        if c in "'\"":
            j = _string_end(css, i)
            out.append(css[i:j])
            i = j
        elif css.startswith("/*", i):
            j = css.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _string_end(text: str, i: int) -> int:
    """Index just past the string literal starting at text[i]."""
    quote, j, n = text[i], i + 1, len(text)
    while j < n and text[j] != quote:
        j += 2 if text[j] == "\\" else 1
    return min(j + 1, n)


def _scan(text: str, i: int, stops: str) -> int:
    """First index >= i of a char in `stops` outside strings and parentheses (len(text) if none)."""
    depth, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            i = _string_end(text, i)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and c in stops:
            return i
        i += 1
    return n


def _parse_css(text: str) -> list[_Decl | _Block | str]:
    items: list[_Decl | _Block | str] = []
    i, n = 0, len(text)
    while i < n:
        j = _scan(text, i, ";{}")
        if j < n and text[j] == "{":
            depth, k = 1, j + 1
            while k < n and depth:
                k = _scan(text, k, "{}")
                if k < n:
                    depth += 1 if text[k] == "{" else -1
                    k += 1
            end = k - 1 if depth == 0 else n
            items.append(_Block(" ".join(text[i:j].split()), _parse_css(text[j + 1:end])))
            i = end + 1
            continue
        seg = text[i:j].strip()
        i = j + 1
        if not seg:
            continue
        if seg.startswith("@"):
            items.append(" ".join(seg.split()))
        elif ":" in seg:
            prop, value = seg.split(":", 1)
            prop = prop.strip()
            if not prop.startswith("--"):
                prop = prop.lower()
            value = value.strip()
            important = bool(_IMPORTANT.search(value))
            items.append(_Decl(prop, _IMPORTANT.sub("", value).strip(), important))
    return items


def _segments(value: str) -> list[tuple[bool, str]]:
    """Split a value into (is_code, text); string literals and url(...) are not code."""
    out: list[tuple[bool, str]] = []
    i, start, n = 0, 0, len(value)
    while i < n:
        c = value[i]
        if c in "'\"":
            j = _string_end(value, i)
        elif value[i:i + 4].lower() == "url(":
            j = _scan(value, i + 4, ")") + 1
        else:
            i += 1
            continue
        if start < i:
            out.append((True, value[start:i]))
        out.append((False, value[i:j]))
        i = start = min(j, n)
    if start < n:
        out.append((True, value[start:]))
    return out


def _has_px(value: str) -> bool:
    return any(code and _PX.search(text) for code, text in _segments(value))


def _num(x: float) -> str:
    s = f"{round(x, 4):.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _scale_px(value: str, per_px: float, unit: str) -> str:
    """Replace every Npx (outside strings/urls) with N*per_px<unit>."""
    keep_zero_unit = bool(_CALC_FN.search(value))  # unitless 0 is invalid inside calc()

    def repl(m: re.Match) -> str:
        n = float(m.group(1) + m.group(2)) * per_px
        s = _num(n)
        return s if s == "0" and not keep_zero_unit else s + unit

    return "".join(_PX.sub(repl, text) if code else text for code, text in _segments(value))


def _px2res_args(value: str) -> list[str] | None:
    """Mixin arguments if `value` is a plain space-separated list the px2res mixin can express."""
    if any(c in value for c in ",()'\"/\\"):
        return None
    args = []
    for tok in value.split():
        m = _PX.fullmatch(tok)
        if m:
            args.append(_num(float(m.group(1) + m.group(2))))
        elif _ZERO.fullmatch(tok):
            args.append("0")
        elif _PX.search(tok):
            return None
        else:
            args.append(f'"{tok}"')  # the mixin passes strings through untouched
    return args


def _decl_lines(d: _Decl, stage_w: int, stage_h: int, image_prefix: str, *, keyframes: bool) -> list[str]:
    value = _URL_ASSET.sub(lambda m: _asset_url(image_prefix + m.group(2)), d.value)
    bang = " !important" if d.important else ""
    if not _has_px(value):
        return [f"{d.prop}: {value}{bang};"]
    vh = _scale_px(value, 100 / stage_h, "vh")
    if keyframes:
        # `@include widescreen` expands to a nested @media, which is not allowed inside @keyframes,
        # so keyframe px values only get the vh form (exact on >= 16:9 screens, scaled by height below).
        return [f"{d.prop}: {vh}{bang};"]
    args = None if d.prop.startswith("--") else _px2res_args(value)
    if args is not None:
        if d.important:
            args.append('"!important"')
        return [f"@include px2res({d.prop}, {', '.join(args)});"]
    vw = _scale_px(value, 100 / stage_w, "vw")
    return [f"{d.prop}: {vh}{bang};", "@include widescreen {", f"  {d.prop}: {vw}{bang};", "}"]


def _asset_url(path: str) -> str:
    return f"url({path})" if re.fullmatch(r"[^\s'\"()\\]+", path) else f"url({json.dumps(path)})"


def _emit(items: list[_Decl | _Block | str], depth: int, stage_w: int, stage_h: int, image_prefix: str,
          *, keyframes: bool = False) -> list[str]:
    pad = "  " * depth
    lines: list[str] = []
    for item in items:
        if isinstance(item, str):
            if not item.lower().startswith("@charset"):
                lines.append(f"{pad}{item};")
            continue
        if isinstance(item, _Decl):
            lines.extend(pad + ln for ln in _decl_lines(item, stage_w, stage_h, image_prefix, keyframes=keyframes))
            continue
        name = item.prelude.split(" ", 1)[0].lower()
        if name == "@font-face":
            continue  # the project loads its own fonts
        is_kf = keyframes or re.fullmatch(r"@(?:-\w+-)?keyframes", name) is not None
        if depth == 0 and lines:
            lines.append("")
        lines.append(f"{pad}{item.prelude} {{")
        lines.extend(_emit(item.children, depth + 1, stage_w, stage_h, image_prefix, keyframes=is_kf))
        lines.append(f"{pad}}}")
    return lines


def _css_to_scss(css: str, component: str, *, stage_w: int, stage_h: int, image_prefix: str, stage: bool = True,
                 stage_background: str | None = None) -> str:
    items = _parse_css(_strip_comments(css))
    if stage:
        stage_decls: list[_Decl | _Block | str] = [
            _Decl("position", "relative", False),
            _Decl("width", f"{stage_w}px", False),
            _Decl("height", f"{stage_h}px", False),
        ]
        drop = {"position", "width", "height"}
        if stage_background:
            stage_decls.append(_Decl("background", stage_background, False))
            drop |= {"background", "background-image", "background-size", "background-repeat", "background-position",
                     "background-color"}
        rule = next((it for it in items if isinstance(it, _Block) and it.prelude == ".stage"), None)
        if rule is None:
            items.insert(0, _Block(".stage", stage_decls))
        else:
            rule.children = stage_decls + [c for c in rule.children if not (isinstance(c, _Decl) and c.prop in drop)]
    header = f"// Generated by psd2ui from {component} layout. Sizes are PSD px via px2res."
    return "\n".join([header, "", *_emit(items, 0, stage_w, stage_h, image_prefix), ""])


def _css_text(items: list) -> str:
    out = []
    for it in items:
        if isinstance(it, str):
            out.append(it + ";")
        elif isinstance(it, _Decl):
            out.append(f"{it.prop}: {it.value}{' !important' if it.important else ''};")
        else:
            out.append(f"{it.prelude} {{ {' '.join(_css_text([c]) for c in it.children)} }}")
    return "\n".join(out)


# ------------------------------------------------------------------------------ popups (project Modal/alert)

POPUP_BODY = "popup-body"   # root of a popup's own content (inside .modal-content / .swal2-html-container)
POPUP_AREA = "popup-area"   # wrapper class of a modal whose content has its own area
# classes of the project's popup components and of the psd2ui modal theme (popup.theme_css): global, never content
POPUP_THEME_CLASSES = frozenset({
    "stage", "ReactModal__Overlay", "ReactModal__Content", "modal-large", "modal-description", "modal-title",
    "modal-content", "modal-scrollbar", "modal-button", "modal-button-confirm", "modal-button-cancel", "close",
    "swal2-container", "swal2-popup", "swal2-modal", "popup-alert", "popup-success", "popup-error", "popup-confirm",
    "swal2-title", "swal2-html-container", "popup-alert__message", "swal2-actions", "swal2-confirm", "swal2-styled",
    "swal2-cancel", "swal2-close"})
_THEME_SEL = re.compile(r"\.(" + "|".join(re.escape(c) for c in sorted(POPUP_THEME_CLASSES, key=len, reverse=True))
                        + r")(?![\w-])")


def _classes(el: _Element) -> list[str]:
    return (dict(el.attrs).get("class") or "").split()


def _find(el: _Element, cls: str) -> _Element | None:
    for c in el.children:
        if isinstance(c, _Element):
            if cls in _classes(c):
                return c
            hit = _find(c, cls)
            if hit is not None:
                return hit
    return None


def _text(el: _Element | None) -> str:
    if el is None:
        return ""
    out = []
    for c in el.children:
        if isinstance(c, str):
            out.append(c)
        elif c.tag == "br":
            out.append("\n")
        else:
            out.append(_text(c))
    return _HTML_WS.sub(" ", "".join(out)).replace(" \n ", "\n").strip()


def _serialize(nodes: list[_Element | str], image_prefix: str) -> str:
    """Inner HTML (for sweetalert html strings), asset paths rewritten, psd2ui data-* attributes dropped."""
    out = []
    for n in nodes:
        if isinstance(n, str):
            out.append(_HTML_WS.sub(" ", n).replace("&", "&amp;").replace("<", "&lt;"))
            continue
        attrs = []
        for k, v in n.attrs:
            if k.startswith("data-") or k == "style":
                continue
            if k == "src" and v:
                v = _ASSET_SRC.sub(lambda _m: image_prefix, v, count=1)
            attrs.append(k if v is None else f'{k}="{v}"')
        a = "".join(" " + x for x in attrs)
        out.append(f"<{n.tag}{a}>" if n.tag in _VOID_TAGS else f"<{n.tag}{a}>{_serialize(n.children, image_prefix)}</{n.tag}>")
    return "".join(out).strip()


def _selectors(prelude: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in prelude:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    return [*out, cur.strip()]


def _popup_items(css: str, scope) -> list:
    """A popup round's own rules (theme/preview rules dropped), every selector passed through scope()."""
    def walk(items):
        kept = []
        for it in items:
            if not isinstance(it, _Block):
                kept.append(it)
                continue
            if it.prelude.startswith("@"):
                if not re.match(r"@(?:-\w+-)?keyframes", it.prelude):
                    it.children = walk(it.children)
                kept.append(it)
                continue
            if not set(re.findall(r"\.([\w-]+)", it.prelude)) - POPUP_THEME_CLASSES:
                continue  # theme / preview rule
            it.prelude = ", ".join(scope(s) for s in _selectors(it.prelude))
            kept.append(it)
        return kept
    return walk(_parse_css(_strip_comments(css)))


def theme_scss(css: str, *, stage_w: int = 1920, stage_h: int = 1080, image_prefix: str = "/images/",
               name: str = "modal-theme") -> str:
    """popup.theme_css (PSD px) -> the managed `// psd2ui:modal-theme` block of src/styles/base/_modal.scss."""
    items = _parse_css(_strip_comments(css))
    return "\n".join([f"// psd2ui:{name} begin — popup frames from the design (psd2ui popups: frame); generated, "
                      "re-run `psd2ui build` to update", *_emit(items, 0, stage_w, stage_h, image_prefix),
                      f"// psd2ui:{name} end", ""])


def _tree(html: str) -> _Element:
    b = _TreeBuilder()
    b.feed(html)
    b.close()
    return b.root



def _to_html(nodes: list[_Element | str]) -> str:
    """Serialize a parsed layout back to HTML, keeping every attribute (data-* drive the TODO comments)."""
    out = []
    for n in nodes:
        if isinstance(n, str):
            out.append(n.replace("&", "&amp;").replace("<", "&lt;"))
            continue
        a = "".join(f" {k}" if v is None else f' {k}="{v}"' for k, v in n.attrs)
        out.append(f"<{n.tag}{a}>" if n.tag in _VOID_TAGS else f"<{n.tag}{a}>{_to_html(n.children)}</{n.tag}>")
    return "".join(out)

def convert_modal(html: str, css: str, component: str, unit: str, *, stage_w: int = 1920, stage_h: int = 1080,
                  image_prefix: str = "/images/") -> tuple[str, str]:
    """Popup round (frame mode) -> (<component>.tsx on the project's <Modal>, <component>.module.scss with the
    popup's own content). Frame, title, close and button are the modal theme's: the round's skeleton only says which
    the popup uses (title text, .modal-button, .close, modal-large, popup-area)."""
    root = _tree(html)
    content = _find(root, "ReactModal__Content")
    body = _find(content, POPUP_BODY) if content is not None else None
    if body is None:
        raise ValueError(f"{unit}: modal round has no .ReactModal__Content > .{POPUP_BODY} (re-run `psd2ui build`)")
    cls = _classes(content)
    large, area = "modal-large" in cls, POPUP_AREA in cls
    title = _text(_find(content, "modal-title"))
    flag = f"{component[0].lower()}{component[1:]}Status"
    state = {"clsx": False}
    lines = _render(body, 3, image_prefix, state)
    props = [f"modalStatus={{!!{flag}}}", "closeModal={close}", "handleClickOutside={close}"]
    if area:
        props.append("wrapperClassName={`" + ("modal-large " if large else "") + f"${{style['{POPUP_AREA}']}}`}}")
    elif large:
        props.append('wrapperClassName="modal-large"')
    if title:
        props.append(f"title={_attr_value(title)}" if "\n" not in title else f"title={{{json.dumps(title, ensure_ascii=False)}}}")
    if large:
        props.append("haveScroll")
    props.append("hideCancelButton")
    props += (["handleClickConfirm={close}"] if _find(content, "modal-button-confirm") is not None
              else ["hideConfirmButton"])
    if _find(content, "close") is None:
        props.append("hideCloseButton")
    module = f"./{component}.module.scss"
    tsx = "\n".join([
        *(["import clsx from 'clsx'"] if state["clsx"] else []),
        "import { useStore } from '@/store'",
        "import Modal from './Modal'",
        f"import style from '{module}'",
        "",
        f"// Generated by psd2ui from {unit}. Add `{flag}?: boolean` to the store, render <{component} /> once (e.g. in",
        f"// MainLayout) and open it with updateState('{flag}', true). Frame, title, close and button: the",
        "// psd2ui:modal-theme block in src/styles/base/_modal.scss; the content: " + module[2:] + ".",
        f"const {component} = () => {{",
        f"  const {{ {flag}, updateState }} = useStore()",
        f"  const close = () => updateState('{flag}', false)",
        "  return (",
        "    <Modal",
        *[f"      {p}" for p in props],
        "    >",
        *lines,
        "    </Modal>",
        "  )",
        "}",
        "",
        f"export default {component}",
        "",
    ])

    def scope(sel: str) -> str:
        if _THEME_SEL.match(sel):  # the content-area override: theme classes are global, popup-area is local
            return _THEME_SEL.sub(r":global(.\1)", sel)
        if sel.startswith(f".{POPUP_BODY}"):
            return f":global(.ReactModal__Content) {sel}"
        return f":global(.ReactModal__Content) .{POPUP_BODY} {sel}"  # beats the base `.ReactModal__Content p`

    items = _popup_items(css, scope)
    scss = "\n".join([f"// Generated by psd2ui from {unit}: the popup's content. Sizes are PSD px via px2res.", "",
                      *_emit(items, 0, stage_w, stage_h, image_prefix), ""])
    return tsx, scss


def convert_alert(html: str, css: str, unit: str, alert_type: str, *, stage_w: int = 1920, stage_h: int = 1080,
                  image_prefix: str = "/images/", trigger: str = "") -> tuple[str, str]:
    """Popup round (frame mode) of a notification -> (markdown with the showSuccess/showError/showConfirm call to
    paste, `// psd2ui:<unit>` SCSS block styling its customHtml, scoped by its customClass)."""
    root = _tree(html)
    popup = _find(root, "swal2-popup")
    body = _find(popup, POPUP_BODY) if popup is not None else None
    if body is None:
        raise ValueError(f"{unit}: alert round has no .swal2-popup > .{POPUP_BODY} (re-run `psd2ui build`)")
    own = {"popup-alert", f"popup-{alert_type}", "popup-no-title"}
    slug = next((c[6:] for c in _classes(popup) if c.startswith("popup-") and c not in own), "")
    if not slug:
        raise ValueError(f"{unit}: alert round has no popup-<name> class on .swal2-popup")
    title = _text(_find(popup, "swal2-title"))
    confirm = _find(popup, "swal2-confirm")
    data: dict = {}
    if title:
        data["title"] = title
    if any(isinstance(c, _Element) or c.strip() for c in body.children):  # empty: the message carries the text
        data["customHtml"] = _serialize([body], image_prefix)
    data["confirmBtn"] = _text(confirm) if confirm is not None else ""
    if _find(popup, "swal2-close") is None:
        data["canClose"] = False
    # showSuccess passes its own customClass in some projects: repeat popup-success, then the scoping class
    data["customClass"] = " ".join(([f"popup-{alert_type}"] if alert_type == "success" else []) + [f"popup-{slug}"])
    fields = sorted({v for n in [body, *_walk_el(body)] for k, v in n.attrs if k in ("data-field", "data-list") and v})
    fn = {"success": "showSuccess", "error": "showError", "confirm": "showConfirm"}[alert_type]
    args = ['""', json.dumps(data, ensure_ascii=False, indent=2)]
    if alert_type == "confirm":
        args.append("() => { /* TODO: on confirm */ }")
    md = (f"# {unit} (alert, {alert_type})\n\nCall where it is triggered" + (f" ({trigger})" if trigger else "")
          + ":\n\n```ts\n" + f"import {{ {fn} }} from '@/lib/alert'\n\n{fn}({', '.join(args)})\n```\n\n"
          + "Frame, title, close and button: the psd2ui:modal-theme block; the customHtml: the "
          + f"psd2ui:{unit} block (both in src/styles/base/_modal.scss)." + "\n"
          + (f"\nTODO: build customHtml from the API data: {', '.join(fields)} (the sample values above are the PSD's).\n"
             if fields else ""))
    scope_root = f".swal2-container .swal2-popup.popup-{slug}"

    def scope(sel: str) -> str:
        if _THEME_SEL.match(sel):
            return sel if sel.startswith(".swal2-container") else f".swal2-container {sel}"
        if sel.startswith(f".{POPUP_BODY}"):
            return f"{scope_root} {sel}"
        return f"{scope_root} .{POPUP_BODY} {sel}"

    items = _popup_items(css, scope)
    block = "\n".join([f"// psd2ui:{unit} begin — alert content, generated, re-run `psd2ui build` to update",
                       *_emit(items, 0, stage_w, stage_h, image_prefix), f"// psd2ui:{unit} end", ""])
    return md, block


def _walk_el(el: _Element):
    for c in el.children:
        if isinstance(c, _Element):
            yield c
            yield from _walk_el(c)
