"""A fast yes for records that pass a schema.

compile_schema() turns the part of JSON Schema 2020-12 the record schema uses
into plain functions. The result only ever answers "this is valid". When it
says no, or meets a value or keyword it does not cover, the caller runs the
full validator, which decides and writes the message. tests/test_quickcheck.py
holds the two to the same answer.
"""
from __future__ import annotations

import re


class Unsupported(ValueError):
    """The schema uses something this compiler does not cover."""


_ANNOTATIONS = {"$schema", "$id", "$defs", "$comment", "title", "description", "default"}
# plain() admits no float, so every number checked here is an int.
_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int, "number": int,
          "null": type(None)}
_SCALARS = (str, int, bool, type(None))


def plain(value) -> bool:
    """Whether value is a tree of exact JSON types with no float, no key that
    is not text and no container met twice. Only such a value is checked
    here, so Python and JSON Schema agree about types and equality."""
    pending, seen = [value], set()
    while pending:
        v = pending.pop()
        kind = type(v)
        if kind is dict or kind is list:
            if id(v) in seen:
                return False
            seen.add(id(v))
            if kind is dict:
                for k in v:
                    if type(k) is not str:
                        return False
                pending.extend(v.values())
            else:
                pending.extend(v)
        elif kind not in _SCALARS:
            return False
    return True


def _same(value):
    """JSON equality with a scalar: true is not 1."""
    if type(value) not in _SCALARS:
        raise Unsupported("const or enum with a container or a float")
    kind = type(value)
    return lambda v: type(v) is kind and v == value


def _unique(items) -> bool:
    if any(type(v) not in _SCALARS for v in items):
        # Containers compare by value, where Python also holds 1 == True.
        return len({_frozen(v) for v in items}) == len(items)
    return len({(type(v), v) for v in items}) == len(items)


def _frozen(v):
    if type(v) is dict:
        return dict, frozenset((k, _frozen(x)) for k, x in v.items())
    if type(v) is list:
        return list, tuple(_frozen(x) for x in v)
    return type(v), v


def compile_schema(schema, root):
    """A function of one plain() value: True only when it satisfies schema.
    References resolve inside root. Raises Unsupported."""
    known = {}

    def resolve(ref):
        ref = ref.removeprefix(root["$id"])
        if ref in known:
            return lambda v: known[ref](v)
        if ref not in ("", "#") and not ref.startswith("#/"):
            raise Unsupported("a reference outside the schema")
        node = root
        for step in ref.split("/")[1:]:
            node = node[step]
        known[ref] = None  # Set below. A schema may refer back to itself.
        known[ref] = build(node)
        return known[ref]

    def every(checks):
        if len(checks) == 1:
            return checks[0]

        def run(v):
            for check in checks:
                if not check(v):
                    return False
            return True
        return run

    def build(node):
        if node is True or node is False:
            return lambda v: node
        rest = {k: v for k, v in node.items() if k not in _ANNOTATIONS}
        checks = [KEYWORDS[k](v, node) for k, v in rest.items() if k in KEYWORDS]
        if set(rest) - set(KEYWORDS) - {"then", "else"}:
            raise Unsupported("an unknown keyword")
        if ("then" in rest or "else" in rest) and "if" not in rest:
            raise Unsupported("then or else without if")
        return every(checks) if checks else lambda v: True

    def on(kind, test):
        """A keyword says nothing about a value of another type."""
        return lambda v: type(v) is not kind or test(v)

    def type_(names, _):
        kinds = tuple(_TYPES[n] for n in ([names] if isinstance(names, str) else names) if n in _TYPES)
        if len(kinds) != (1 if isinstance(names, str) else len(names)):
            raise Unsupported("a type")
        return lambda v: type(v) in kinds

    def enum(values, _):
        tests = [_same(x) for x in values]
        return lambda v: any(t(v) for t in tests)

    def properties(props, _):
        built = [(name, build(sub)) for name, sub in props.items()]

        def run(v):
            for name, check in built:
                if name in v and not check(v[name]):
                    return False
            return True
        return on(dict, run)

    def additional(sub, node):
        if sub is not False or "patternProperties" in node:
            raise Unsupported("additionalProperties")
        allowed = frozenset(node.get("properties") or ())
        return on(dict, lambda v: v.keys() <= allowed)

    def required(names, _):
        names = frozenset(names)
        return on(dict, lambda v: v.keys() >= names)

    def items(sub, _):
        check = build(sub)
        return on(list, lambda v: all(check(x) for x in v))

    def contains(sub, node):
        if "minContains" in node or "maxContains" in node:
            raise Unsupported("minContains or maxContains")
        check = build(sub)
        return on(list, lambda v: any(check(x) for x in v))

    def all_of(subs, _):
        return every([build(s) for s in subs])

    def any_of(subs, _):
        checks = [build(s) for s in subs]
        return lambda v: any(c(v) for c in checks)

    def not_(sub, _):
        check = build(sub)
        return lambda v: not check(v)

    def if_(sub, node):
        test, then, other = build(sub), build(node.get("then", True)), build(node.get("else", True))
        return lambda v: then(v) if test(v) else other(v)

    def pattern(text, _):
        search = re.compile(text).search
        return on(str, lambda v: search(v) is not None)

    def unique(wanted, _):
        return on(list, _unique) if wanted else lambda v: True

    def limit(kind, test):
        def make(bound, _):
            if type(bound) is not int:
                raise Unsupported("a limit that is not an integer")
            return on(kind, lambda v: test(v, bound))
        return make

    KEYWORDS = {
        "$ref": lambda ref, _: resolve(ref), "type": type_, "const": lambda c, _: _same(c), "enum": enum,
        "properties": properties, "additionalProperties": additional, "required": required,
        "items": items, "contains": contains, "uniqueItems": unique,
        "allOf": all_of, "anyOf": any_of, "not": not_, "if": if_, "pattern": pattern,
        "minLength": limit(str, lambda v, n: len(v) >= n), "maxLength": limit(str, lambda v, n: len(v) <= n),
        "minItems": limit(list, lambda v, n: len(v) >= n), "maxItems": limit(list, lambda v, n: len(v) <= n),
        "minProperties": limit(dict, lambda v, n: len(v) >= n),
        "maxProperties": limit(dict, lambda v, n: len(v) <= n),
        "minimum": limit(int, lambda v, n: v >= n), "maximum": limit(int, lambda v, n: v <= n),
        "exclusiveMinimum": limit(int, lambda v, n: v > n), "exclusiveMaximum": limit(int, lambda v, n: v < n),
    }
    return build(schema)
