"""A single interpretation of JSON documents that can affect review state."""
import json
import math


def _mapping(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("nonfinite JSON number")
    return value


def loads(text):
    return json.loads(text, object_pairs_hook=_mapping, parse_constant=_finite, parse_float=_finite)
