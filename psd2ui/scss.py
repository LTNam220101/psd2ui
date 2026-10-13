"""Edit declarations of an existing SCSS file in place, by block path.

The popup theme restyles the project's own base rules (`.ReactModal__Content { .modal-description {…} }`,
`.swal2-container.swal2-center { .swal2-popup {…} }`) instead of appending new selector chains: in the block a path
names, a property's declaration is replaced when it exists (plain `prop: value;` or `@include px2res(prop, …);`),
added when missing, or deleted; a block is created only when the base has none for that element. Comments, `&`
selectors, `#{}` interpolation, strings and other mixins are kept as they are. Applying the same edits twice changes
nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# setting (or deleting) a shorthand also removes its longhands, so an old `background-image` gradient cannot survive
# a new `background`
FAMILIES = {"background": "background-", "padding": "padding-", "margin": "margin-", "border": "border-",
            "font": "font-", "flex": "flex-", "inset": "inset-"}
_KEEP_IN_FAMILY = {"border": ("border-radius",), "font": ("font-family", "font-size", "font-weight", "font-style"),
                   "flex": ("flex-direction", "flex-wrap", "flex-flow")}


@dataclass
class Decl:
    start: int          # offset of the first character of the statement
    end: int            # offset after its `;` (or the last character when it has none)
    text: str
    prop: str | None    # None: an opaque statement (another mixin, @extend…)


@dataclass
class Block:
    prelude: str
    start: int          # offset of the first character of the prelude
    open: int           # offset of `{`
    close: int          # offset of `}`
    children: list = field(default_factory=list)   # Decl | Block

    @property
    def selectors(self) -> list[str]:
        return [_norm(s) for s in _split_commas(self.prelude)]

    def blocks(self) -> list["Block"]:
        return [c for c in self.children if isinstance(c, Block)]

    def decls(self) -> list[Decl]:
        return [c for c in self.children if isinstance(c, Decl)]

    def size(self) -> int:
        return len(self.children) + sum(b.size() for b in self.blocks())


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\s*([>+~])\s*", r" \1 ", s)).strip()


def _split_commas(s: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in s:
        depth += (ch in "([") - (ch in ")]")
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return [*out, cur]


def _prop(text: str) -> str | None:
    m = re.match(r"@include\s+px2res\s*\(\s*(-?[\w-]+)", text)
    if m:
        return m.group(1).lower()
    if text.startswith("@"):
        return None
    m = re.match(r"(-?[\w-]+)\s*:", text)
    return m.group(1).lower() if m else None


def parse(text: str) -> Block:
    """The SCSS file as a tree of blocks and declarations with their offsets (a root block spans the file)."""
    root = Block("", 0, -1, len(text))
    stack = [root]
    i, n = 0, len(text)
    start = None  # start of the current statement
    depth = 0     # parentheses / brackets inside the statement

    while i < n:
        c = text[i]
        if c in "\"'":
            q, i = c, i + 1
            while i < n and text[i] != q:
                i += 2 if text[i] == "\\" else 1
            i += 1
            if start is None:
                start = i
            continue
        if depth == 0 and text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if text.startswith("#{", i):  # interpolation: its braces are not blocks
            j = text.find("}", i)
            if start is None:
                start = i
            i = n if j < 0 else j + 1
            continue
        if c.isspace():
            i += 1
            continue
        if start is None:
            start = i
        if c in "([":
            depth += 1
        elif c in ")]":
            depth = max(0, depth - 1)
        elif depth == 0 and c == "{":
            b = Block(text[start:i].strip(), start, i, -1)
            stack[-1].children.append(b)
            stack.append(b)
            start = None
        elif depth == 0 and c == ";":
            stmt = text[start:i + 1].strip()
            stack[-1].children.append(Decl(start, i + 1, stmt, _prop(stmt)))
            start = None
        elif depth == 0 and c == "}":
            if start is not None and start < i:
                stmt = text[start:i].strip()
                stack[-1].children.append(Decl(start, start + len(stmt), stmt, _prop(stmt)))
            start = None
            if len(stack) > 1:
                stack.pop().close = i
        i += 1
    return root


# ------------------------------------------------------------------------------------------- lookup

def _last(sel: str) -> str:
    return sel.split(" ")[-1]


def _simple(sel: str) -> str:
    """`& > button` / `> button` / `& .x` -> `button` / `.x`; `&.modal-large` stays."""
    s = re.sub(r"^&\s+", "", sel)
    return re.sub(r"^>\s*", "", s).strip()


def find_root(tree: Block, selector: str) -> Block | None:
    """The block that styles `selector` most (the most declarations and nested rules) among the blocks whose own
    selector ends with it, at any depth: `.swal2-popup` in `.swal2-container.swal2-center { .swal2-popup {…} }`."""
    want = _norm(selector)
    found = []

    def walk(b: Block):
        for c in b.blocks():
            if c.prelude.startswith("@") and not c.prelude.startswith("@media"):
                continue
            if any(s == want or _last(s) == want for s in c.selectors):
                found.append(c)
            walk(c)
    walk(tree)
    return max(found, key=Block.size, default=None)


def child(b: Block, step: str) -> Block | None:
    want = _norm(step)
    return next((c for c in b.blocks() if any(_simple(s) == want for s in c.selectors)), None)


# ------------------------------------------------------------------------------------------- editing

def _line_start(text: str, i: int) -> int:
    return text.rfind("\n", 0, i) + 1


def _indent(text: str, i: int) -> str:
    ls = _line_start(text, i)
    return re.match(r"[ \t]*", text[ls:]).group()


def _hits(prop: str, decls: dict, present: list[Decl]) -> list[Decl]:
    """Declarations of `present` that `prop` replaces: itself and, for a shorthand, its longhands that the same edit
    does not set on their own (`background` -> `background-image`, not `border` -> `border-radius`)."""
    pre = FAMILIES.get(prop)
    keep = set(_KEEP_IN_FAMILY.get(prop, ())) | (set(decls) - {prop})
    return [d for d in present if d.prop == prop
            or (pre and d.prop and d.prop.startswith(pre) and d.prop not in keep)]


def _end(block: Block, d: Decl) -> int:
    """End of a declaration including the `@include widescreen { prop: …vw; }` that follows a hand-expanded px2res
    value (react.scss_decl writes the two together)."""
    i = block.children.index(d)
    nxt = block.children[i + 1] if i + 1 < len(block.children) else None
    if (isinstance(nxt, Block) and re.match(r"@include\s+widescreen\b", nxt.prelude) and nxt.decls()
            and all(x.prop == d.prop for x in nxt.children)):
        return nxt.close + 1
    return d.end


def set_decls(text: str, block: Block, decls: dict[str, str | None], render) -> tuple[str, int]:
    """Replace / add / delete declarations in `block` (one edit per call; offsets come from a fresh parse).
    decls: prop -> value (None = delete it and its longhands). render(prop, value, important) -> SCSS lines.
    Returns (new text, number of changed declarations)."""
    edits: list[tuple[int, int, str]] = []
    changed = 0
    present = block.decls()
    companions = {_end(block, d) for d in present}
    first_block = next((c for c in block.children if isinstance(c, Block) and c.close + 1 not in companions), None)
    indent = (_indent(text, present[0].start) if present else
              _indent(text, block.start) + "  " if block.start < block.open else "")
    inserts: list[str] = []
    done: set[int] = set()
    for prop, value in decls.items():
        hits = [d for d in _hits(prop, decls, present) if d.start not in done]
        own = [d for d in hits if d.prop == prop]
        slot = own[0] if own and value is not None else None
        for d in hits:
            done.add(d.start)
            if d is slot:
                continue
            end = _end(block, d)
            ls = _line_start(text, d.start)
            le = text.find("\n", end)
            le = len(text) if le < 0 else le + 1
            only = not text[ls:d.start].strip() and not text[end:le].strip()
            edits.append((ls, le, "") if only else (d.start, end, ""))
            changed += 1
        if value is None:
            continue
        important = bool(slot and "important" in slot.text)
        lines = render(prop, value, important)
        if slot is not None:
            end = _end(block, slot)
            pad = _indent(text, slot.start)
            new = ("\n" + pad).join(lines)
            if new != text[slot.start:end]:
                edits.append((slot.start, end, new))
                changed += 1
        else:
            inserts += [indent + ln for ln in lines]
            changed += 1
    if inserts:
        before = [d for d in present if first_block is None or d.start < first_block.start]
        if before:  # right after the last declaration (before a blank line / the nested rules)
            end = _end(block, before[-1])
            le = text.find("\n", end)
            at = len(text) if le < 0 else le + 1
        elif first_block is not None:
            at = _line_start(text, first_block.start)
        else:
            at = _line_start(text, block.close) if text[_line_start(text, block.close):block.close].strip() == "" \
                else block.close
        if at > block.close:  # the last declaration shares its line with the `}`
            at = block.close
        body = "\n".join(inserts) + "\n"
        if at == block.close or (at > 0 and text[at - 1] != "\n"):  # `}` / the last decl on a shared line
            body = "\n" + body
        edits.append((at, at, body))
    for s, e, new in sorted(edits, key=lambda x: -x[0]):
        text = text[:s] + new + text[e:]
    return text, changed


def create_block(text: str, parent: Block | None, selector: str, decls: dict[str, str | None], render) -> str:
    """A new block with the non-None decls at the end of `parent` (None: at the end of the file)."""
    lines = [ln for p, v in decls.items() if v is not None for ln in render(p, v, False)]
    if parent is None or parent.open < 0:
        return text.rstrip("\n") + "\n" + "\n".join([f"{selector} {{", *("  " + ln for ln in lines), "}"]) + "\n"
    pad = _indent(text, parent.start) + "  "
    ls = _line_start(text, parent.close)
    at = ls if not text[ls:parent.close].strip() else parent.close
    body = "\n".join([f"{pad}{selector} {{", *(f"{pad}  {ln}" for ln in lines), f"{pad}}}"]) + "\n"
    return text[:at] + ("\n" if at == parent.close else "") + body + text[at:]


@dataclass
class Rule:
    """Declarations for the block at `path`: path[0] is found anywhere (find_root), the next steps are nested
    selectors; a step starting with `?` is only followed when that block exists (`?.modal-title`). create=False:
    the decls go to the base block only, no new block."""
    path: list[str]
    decls: dict[str, str | None]
    create: bool = True


def resolve(tree: Block, path: list[str]) -> tuple[Block | None, Block | None, list[str]]:
    """(block, None, []) for an existing path, else (None, deepest existing block or None, missing steps). A block
    created earlier for several missing steps (`.swal2-actions .swal2-confirm`) is found again."""
    b = find_root(tree, path[0])
    if b is None:
        rest = [s for s in path if not s.startswith("?")]
        joined = find_root(tree, " ".join(rest)) if len(rest) > 1 else None
        return (joined, None, []) if joined is not None else (None, None, rest)
    for i, step in enumerate(path[1:], 1):
        c = child(b, step.lstrip("?"))
        if c is None:
            if step.startswith("?"):
                continue
            rest = [s for s in path[i:] if not s.startswith("?")]
            joined = child(b, " ".join(rest))
            return (joined, None, []) if joined is not None else (None, b, rest)
        b = c
    return b, None, []


def apply(text: str, rules: list[Rule], render) -> tuple[str, int, int]:
    """Apply the rules one by one (fresh parse each time). Returns (text, declarations changed, blocks created)."""
    changed = created = 0
    for r in rules:
        tree = parse(text)
        b, parent, missing = resolve(tree, r.path)
        if b is None:
            if not r.create or not any(v is not None for v in r.decls.values()):
                continue
            # one new block for the missing steps (`&.modal-large .close` inside .ReactModal__Content)
            text = create_block(text, parent, " ".join(missing), r.decls, render)
            created += 1
            changed += sum(v is not None for v in r.decls.values())
            continue
        text, n = set_decls(text, b, r.decls, render)
        changed += n
        if n:  # a base block left empty by the deletions goes too
            e, _, _ = resolve(parse(text), r.path)
            if e is not None and not e.children and e.start < e.open:
                ls = _line_start(text, e.start)
                le = text.find("\n", e.close)
                le = len(text) if le < 0 else le + 1
                only = not text[ls:e.start].strip() and not text[e.close + 1:le].strip()
                text = text[:ls] + text[le:] if only else text[:e.start] + text[e.close + 1:]
    return text, changed, created
