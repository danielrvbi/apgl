"""JSON (and JSONC) -> a depth-limited graph tree with exact lines.

`parse` is a small position-tracking recursive-descent parser (stdlib `json`
reports no positions); it tolerates `//` / `/* */` comments and trailing commas
so tsconfig/opencode.jsonc-style files parse. `walk` turns the parse tree into
graph nodes following the agreed rules:

- an object is a node (`type: object, children`), recursed until `max_depth`;
- a scalar is a leaf carrying its `value`;
- a list of scalars, of lists, or of mixed items is ONE leaf carrying `items`;
- a list of objects is a node whose elements are nodes named `<list>[<field>=<v>]`
  by the first `array_key` field they carry (else `<list>[<i>]`), capped at
  `max_array_items`;
- every node carries its RFC 6901 `pointer`; `truncated` marks a depth, item-cap
  or node-budget cut so an agent knows to read the lines itself.
"""

from __future__ import annotations

import bisect
import json
import re
from dataclasses import dataclass, field

DEFAULTS = {"max_depth": 3, "arrays": "auto", "max_array_items": 50, "array_key": ["id", "name", "key"],
            "values": "scalars", "max_value_chars": 200, "max_nodes": 5000,
            "shallow": ["package-lock.json", "*.lock.json", "composer.lock"]}


class JsonError(ValueError):
    def __init__(self, msg: str, line: int):
        super().__init__(f"line {line}: {msg}")
        self.line = line


@dataclass
class JNode:
    kind: str  # object | array | string | number | boolean | null
    start: int  # 1-based lines
    end: int
    value: object = None  # scalars
    items: list = field(default_factory=list)  # object: [(key, JNode)], array: [JNode]

    def plain(self):
        if self.kind == "object":
            return {k: v.plain() for k, v in self.items}
        if self.kind == "array":
            return [v.plain() for v in self.items]
        return self.value


class _Parser:
    def __init__(self, text: str):
        self.s = text
        self.i = 0
        self.nl = [m.start() for m in re.finditer("\n", text)]

    def line(self, pos: int) -> int:
        return bisect.bisect_right(self.nl, pos - 1) + 1

    def err(self, msg: str):
        raise JsonError(msg, self.line(self.i))

    def ws(self):
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            if c in " \t\r\n﻿":
                self.i += 1
            elif s.startswith("//", self.i):
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j
            elif s.startswith("/*", self.i):
                j = s.find("*/", self.i + 2)
                if j < 0:
                    self.err("unterminated comment")
                self.i = j + 2
            else:
                break

    def value(self) -> JNode:
        self.ws()
        if self.i >= len(self.s):
            self.err("unexpected end of input")
        c = self.s[self.i]
        start = self.line(self.i)
        if c == "{":
            return self.obj(start)
        if c == "[":
            return self.arr(start)
        if c == '"':
            v = self.string()
            return JNode("string", start, self.line(self.i - 1), v)
        m = re.compile(r"-?(0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?").match(self.s, self.i)
        if m and m.end() > self.i:
            self.i = m.end()
            t = m.group(0)
            v = int(t) if m.group(2) is None and m.group(3) is None else float(t)
            return JNode("number", start, start, v)
        for lit, kind, v in (("true", "boolean", True), ("false", "boolean", False), ("null", "null", None)):
            if self.s.startswith(lit, self.i):
                self.i += len(lit)
                return JNode(kind, start, start, v)
        self.err(f"unexpected character {c!r}")

    def string(self) -> str:
        assert self.s[self.i] == '"'
        j = self.i + 1
        s = self.s
        while True:
            k = s.find('"', j)
            if k < 0:
                self.err("unterminated string")
            bs = 0
            while s[k - 1 - bs] == "\\":
                bs += 1
            if bs % 2 == 0:
                break
            j = k + 1
        raw = s[self.i:k + 1]
        self.i = k + 1
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            self.err(f"bad string: {e.msg}")

    def obj(self, start: int) -> JNode:
        self.i += 1
        items = []
        while True:
            self.ws()
            if self.i < len(self.s) and self.s[self.i] == "}":
                self.i += 1
                return JNode("object", start, self.line(self.i - 1), items=items)
            if self.i >= len(self.s) or self.s[self.i] != '"':
                self.err("expected a string key or '}'")
            key_line = self.line(self.i)
            k = self.string()
            self.ws()
            if self.i >= len(self.s) or self.s[self.i] != ":":
                self.err("expected ':'")
            self.i += 1
            v = self.value()
            v.start = min(v.start, key_line)
            items.append((k, v))
            self.ws()
            if self.i < len(self.s) and self.s[self.i] == ",":
                self.i += 1
            elif self.i < len(self.s) and self.s[self.i] == "}":
                continue
            else:
                self.err("expected ',' or '}'")

    def arr(self, start: int) -> JNode:
        self.i += 1
        items = []
        while True:
            self.ws()
            if self.i < len(self.s) and self.s[self.i] == "]":
                self.i += 1
                return JNode("array", start, self.line(self.i - 1), items=items)
            items.append(self.value())
            self.ws()
            if self.i < len(self.s) and self.s[self.i] == ",":
                self.i += 1
            elif self.i < len(self.s) and self.s[self.i] == "]":
                continue
            else:
                self.err("expected ',' or ']'")


def parse(text: str) -> JNode:
    p = _Parser(text)
    v = p.value()
    p.ws()
    if p.i != len(p.s):
        p.err("trailing data after the JSON value")
    return v


# ------------------------------------------------------------------- the walk

def esc(key: str) -> str:
    if key == "":
        return "section"
    out = re.sub(r"\s+", "-", key.strip()) or "section"
    for a, b in (("%", "%25"), (".", "%2E"), ("[", "%5B"), ("]", "%5D"), ("/", "%2F")):
        out = out.replace(a, b)
    return out


def ptr_part(key) -> str:
    return str(key).replace("~", "~0").replace("/", "~1")


@dataclass
class Out:
    name: str  # record name (ingest renders <parent scope>.<name>)
    scope: str  # parent scope the record hangs off
    parent: int | None  # index of the containing node in the output list
    start: int
    end: int
    props: dict


def _clip_items(items: list, limit: int) -> tuple[list, bool]:
    out, size = [], 2
    for it in items:
        size += len(json.dumps(it, ensure_ascii=False)) + 1
        if size > limit and out:
            return out, True
        out.append(it)
    return out, False


def walk(root: JNode, rel: str, opts: dict) -> tuple[list[Out], bool]:
    """Returns (nodes, budget_hit). `rel` is the file's repo path (the root scope)."""
    o = {**DEFAULTS, **opts}
    out: list[Out] = []
    budget_hit = False
    with_values = o["values"] != "none"
    limit = int(o["max_value_chars"])

    def leaf_props(n: JNode, props: dict) -> dict:
        props["type"] = n.kind
        if n.kind == "array":
            props["length"] = len(n.items)
            if with_values:
                items, cut = _clip_items(n.plain(), limit)
                props["items"] = items
                if cut:
                    props["items_truncated"] = True
        elif with_values:
            v = n.value
            if isinstance(v, str) and len(v) > limit:
                v, props["value_truncated"] = v[:limit], True
            props["value"] = v
        return props

    def expandable_list(n: JNode) -> bool:
        return (o["arrays"] != "leaf" and n.kind == "array" and bool(n.items)
                and all(x.kind == "object" for x in n.items))

    def emit(name, scope, parent, n, props) -> int | None:
        nonlocal budget_hit
        if len(out) >= int(o["max_nodes"]):
            budget_hit = True
            if parent is not None:
                out[parent].props["truncated"] = True
            return None
        out.append(Out(name, scope, parent, n.start, n.end, props))
        return len(out) - 1

    def visit(name: str, scope: str, parent: int | None, n: JNode, depth: int, pointer: str, key=None):
        props = {"pointer": pointer}
        if key is not None and esc(key) != key:
            props["key"] = key
        if n.kind == "object":
            props.update(type="object", children=len(n.items))
            idx = emit(name, scope, parent, n, props)
            if idx is None:
                return
            if n.items and depth >= o["max_depth"]:
                props["truncated"] = True
                return
            inner = f"{scope}.{name}"
            children(inner, idx, n, depth, pointer)
        elif expandable_list(n):
            props.update(type="array", length=len(n.items))
            idx = emit(name, scope, parent, n, props)
            if idx is None:
                return
            if depth >= o["max_depth"]:
                props["truncated"] = True
                return
            elements(name, scope, idx, n, depth, pointer)
        else:
            emit(name, scope, parent, n, leaf_props(n, props))

    def children(scope: str, idx: int | None, n: JNode, depth: int, pointer: str):
        seen: set[str] = set()
        for k, v in n.items:
            nm, i = esc(k), 0
            while nm in seen:
                i += 1
                nm = f"{esc(k)}-{i}"
            seen.add(nm)
            visit(nm, scope, idx, v, depth + 1, f"{pointer}/{ptr_part(k)}", key=k)

    def elements(list_name: str, scope: str, idx: int | None, n: JNode, depth: int, pointer: str):
        cap = int(o["max_array_items"])
        seen: dict[str, int] = {}
        for i, el in enumerate(n.items[:cap]):
            label = f"[{i}]"
            if o["arrays"] != "index":
                for f_ in o["array_key"]:
                    val = next((v.value for k, v in el.items if k == f_ and v.kind in ("string", "number")), None)
                    if val is not None:
                        label = f"[{f_}={esc(str(val))}]"
                        break
            if label in seen:
                seen[label] += 1
                label = f"{label[:-1]}#{seen[label]}]"
            else:
                seen[label] = 0
            visit(f"{list_name}{label}", scope, idx, el, depth + 1, f"{pointer}/{i}")
        if len(n.items) > cap:
            out[idx].props.update(graphed=cap, truncated=True)

    if root.kind == "object":
        children(rel, None, root, 0, "")
    elif expandable_list(root):
        elements("", rel, None, root, 0, "")
    elif root.kind == "array":
        out.append(Out("value", rel, None, root.start, root.end, leaf_props(root, {"pointer": ""})))
    return out, budget_hit
