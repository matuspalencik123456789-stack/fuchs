"""Pydantic / JSON schema → OpenAI strict JSON schema (M1_PLAN.md steps 5–6).

Strict structured outputs and strict function tools accept only a subset of JSON Schema
(docs read 2026-12-15, spikes/openai-api-choice-2026-12-15.md §5):

* the root is an object; every object has `additionalProperties: false` and lists **every**
  property in `required`;
* allowed keywords: type, enum, const, anyOf, $ref/$defs, properties, items, description;
  string minLength/maxLength/pattern/format (only the formats in `SUPPORTED_FORMATS`); number
  minimum/maximum/exclusive*/multipleOf; array minItems/maxItems;
* limits: ≤ 5000 object properties, ≤ 10 nesting levels, ≤ 120,000 characters of property
  names, definition names, enum and const values, ≤ 1000 enum values in total, and a string enum
  with more than 250 values ≤ 15,000 characters.

Conversion is a pure function and **fails closed**: any keyword outside the allow-list raises
`SchemaNotSupported` (agent output models are converted at worker startup, so this fails the
deploy, not a model call). Three deliberate relaxations, all re-checked by Pydantic validation of
the answer:
* annotations `title`, `default`, `examples` are dropped;
* a string `format` the provider does not support (e.g. Pydantic's `uri`) is dropped;
* `oneOf` becomes `anyOf` and `discriminator` is dropped (Pydantic discriminated unions).

Optional fields: strict mode cannot omit a key, so a property that was not required becomes
required **and nullable**. The model then sends `null` where it would have left the key out;
`drop_synthetic_nulls` removes exactly those nulls again (using the *source* schema) so that
Pydantic / the tool function applies its own default.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel

SUPPORTED_FORMATS = frozenset({"date-time", "time", "date", "duration", "email", "hostname", "ipv4", "ipv6", "uuid"})
_ANNOTATIONS = frozenset({"title", "default", "examples"})
_ALLOWED = frozenset(
    {
        "type",
        "description",
        "enum",
        "const",
        "anyOf",
        "$ref",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minItems",
        "maxItems",
    }
)
MAX_PROPERTIES = 5000
MAX_DEPTH = 10
MAX_STRING_BUDGET = 120_000
MAX_ENUM_VALUES = 1000
LARGE_ENUM = 250
LARGE_ENUM_MAX_CHARS = 15_000

JsonSchema = dict[str, Any]


class SchemaNotSupported(ValueError):
    """The schema uses a construct strict structured outputs cannot express."""


def json_schema_of(source: type[BaseModel] | Mapping[str, Any]) -> JsonSchema:
    """The source JSON schema of a Pydantic model class or an already-JSON schema dict."""
    if isinstance(source, type) and issubclass(source, BaseModel):
        return source.model_json_schema()
    if isinstance(source, Mapping):
        return copy.deepcopy(dict(source))
    raise SchemaNotSupported(f"unsupported schema source {type(source).__name__}")


def to_strict(source: type[BaseModel] | Mapping[str, Any]) -> JsonSchema:
    """Convert to a strict schema. Raises `SchemaNotSupported` (with a JSON-pointer-ish path)."""
    schema = json_schema_of(source)
    defs = schema.pop("$defs", None) or {}
    if not isinstance(defs, dict):
        raise SchemaNotSupported("$defs must be an object")
    if set(schema) == {"$ref"}:  # Pydantic's form for a recursive root model
        schema = copy.deepcopy(_resolve(schema["$ref"], defs, "#"))
    root = _convert(schema, defs, "#")
    if root.get("type") != "object":
        raise SchemaNotSupported("#: the root must be an object (not a union or scalar)")
    if defs:
        root["$defs"] = {name: _convert(body, defs, f"#/$defs/{name}") for name, body in defs.items()}
    check_limits(root)
    return root


def _resolve(ref: str, defs: Mapping[str, Any], path: str) -> Any:
    prefix = "#/$defs/"
    if not ref.startswith(prefix) or ref[len(prefix) :] not in defs:
        raise SchemaNotSupported(f"{path}: unresolvable $ref {ref!r}")
    return defs[ref[len(prefix) :]]


def _accepts_null(schema: Mapping[str, Any]) -> bool:
    kind = schema.get("type")
    if kind == "null" or (isinstance(kind, list) and "null" in kind):
        return True
    if "const" in schema and schema["const"] is None:
        return True
    if None in (schema.get("enum") or ()):
        return True
    return any(_accepts_null(branch) for branch in schema.get("anyOf") or schema.get("oneOf") or ())


def _convert(node: Any, defs: Mapping[str, Any], path: str) -> JsonSchema:
    if not isinstance(node, dict):
        raise SchemaNotSupported(f"{path}: expected a schema object, got {type(node).__name__}")
    node = {k: v for k, v in node.items() if k not in _ANNOTATIONS}
    node.pop("discriminator", None)
    if "oneOf" in node:
        if "anyOf" in node:
            raise SchemaNotSupported(f"{path}: oneOf together with anyOf")
        node["anyOf"] = node.pop("oneOf")
    if "allOf" in node and len(node["allOf"]) == 1:  # Pydantic wraps a single $ref in allOf
        (only,) = node.pop("allOf")
        node = {**only, **node}
    if "$ref" in node and len(node) > 1:
        # Strict mode documents bare $ref only; inline one level and keep the siblings (description).
        target = _resolve(node.pop("$ref"), defs, path)
        target = {k: v for k, v in target.items() if k not in _ANNOTATIONS}
        node = {**target, **node}
    unsupported = sorted(set(node) - _ALLOWED)
    if unsupported:
        raise SchemaNotSupported(f"{path}: unsupported keyword(s) {', '.join(unsupported)}")

    out: JsonSchema = {}
    for key, value in node.items():
        if key == "$ref":
            if value != "#":  # "#" = recursion to the root, always resolvable
                _resolve(value, defs, path)
            out[key] = value
        elif key == "anyOf":
            if not isinstance(value, list) or not value:
                raise SchemaNotSupported(f"{path}/anyOf: must be a non-empty list")
            out[key] = [_convert(branch, defs, f"{path}/anyOf/{i}") for i, branch in enumerate(value)]
        elif key == "items":
            if not isinstance(value, dict):
                raise SchemaNotSupported(f"{path}/items: tuple-style items are not supported")
            out[key] = _convert(value, defs, f"{path}/items")
        elif key == "format":
            if value in SUPPORTED_FORMATS:
                out[key] = value  # otherwise dropped: Pydantic still validates it
        elif key in ("properties", "required", "additionalProperties"):
            continue  # handled with the object below
        else:
            out[key] = copy.deepcopy(value)

    is_object = node.get("type") == "object" or "properties" in node
    if is_object:
        if node.get("additionalProperties", False) is not False:
            raise SchemaNotSupported(
                f"{path}: free-form objects (dict / additionalProperties) are not supported; use a model"
            )
        properties = node.get("properties") or {}
        required = set(node.get("required") or ())
        converted: JsonSchema = {}
        for name, prop in properties.items():
            child = _convert(prop, defs, f"{path}/properties/{name}")
            if name not in required and not _accepts_null(_deref(prop, defs)):
                child = _nullable(child)
            converted[name] = child
        out["type"] = "object"
        out["properties"] = converted
        out["required"] = list(converted)
        out["additionalProperties"] = False
    elif "required" in node or "additionalProperties" in node:
        raise SchemaNotSupported(f"{path}: object keywords on a non-object schema")
    return out


def _deref(schema: Any, defs: Mapping[str, Any]) -> Any:
    if isinstance(schema, dict) and "$ref" in schema and len(schema) == 1:
        return _resolve(schema["$ref"], defs, "#")
    return schema


def _nullable(schema: JsonSchema) -> JsonSchema:
    """Make a strict schema accept null, keeping its description on the outside."""
    description = schema.pop("description", None)
    kind = schema.get("type")
    if isinstance(kind, str) and set(schema) <= {
        "type",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
    }:
        result: JsonSchema = {**schema, "type": [kind, "null"]}
    else:
        result = {"anyOf": [schema, {"type": "null"}]}
    if description is not None:
        result = {"description": description, **result}
    return result


def check_limits(schema: JsonSchema) -> None:
    """Enforce the documented size limits on a converted strict schema."""
    stats = {"properties": 0, "chars": 0, "enum_values": 0}

    def walk(node: Any, depth: int, path: str) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "object" or (isinstance(node.get("type"), list) and "object" in node["type"]):
            depth += 1
            if depth > MAX_DEPTH:
                raise SchemaNotSupported(f"{path}: more than {MAX_DEPTH} levels of nesting")
        for name, child in (node.get("properties") or {}).items():
            stats["properties"] += 1
            stats["chars"] += len(name)
            walk(child, depth, f"{path}/properties/{name}")
        enum = node.get("enum")
        if enum is not None:
            stats["enum_values"] += len(enum)
            strings = [v for v in enum if isinstance(v, str)]
            stats["chars"] += sum(len(s) for s in strings)
            if len(enum) > LARGE_ENUM and sum(len(s) for s in strings) > LARGE_ENUM_MAX_CHARS:
                raise SchemaNotSupported(
                    f"{path}: an enum with more than {LARGE_ENUM} values may hold at most "
                    f"{LARGE_ENUM_MAX_CHARS} characters"
                )
        if isinstance(node.get("const"), str):
            stats["chars"] += len(node["const"])
        if "items" in node:
            walk(node["items"], depth, f"{path}/items")
        for i, branch in enumerate(node.get("anyOf") or ()):
            walk(branch, depth, f"{path}/anyOf/{i}")

    walk({k: v for k, v in schema.items() if k != "$defs"}, 0, "#")
    for name, body in (schema.get("$defs") or {}).items():
        stats["chars"] += len(name)
        walk(body, 0, f"#/$defs/{name}")  # structural depth per definition; references not followed
    if stats["properties"] > MAX_PROPERTIES:
        raise SchemaNotSupported(f"#: {stats['properties']} object properties (max {MAX_PROPERTIES})")
    if stats["chars"] > MAX_STRING_BUDGET:
        raise SchemaNotSupported(f"#: {stats['chars']} characters of names and values (max {MAX_STRING_BUDGET})")
    if stats["enum_values"] > MAX_ENUM_VALUES:
        raise SchemaNotSupported(f"#: {stats['enum_values']} enum values (max {MAX_ENUM_VALUES})")


# --------------------------------------------------------------------------- answers
def drop_synthetic_nulls(value: Any, source: Mapping[str, Any]) -> Any:
    """Remove the `null`s strict mode forced for keys the *source* schema lets callers omit.

    A key is dropped only when its value is null, it is not required in the source schema and
    the source property does not itself accept null. Everything else is left untouched (a
    wrong value is Pydantic's job to reject, not this function's)."""
    defs: Mapping[str, Any] = source.get("$defs") or {}

    def deref(schema: Any) -> Any:
        seen = 0
        while isinstance(schema, dict) and "$ref" in schema:
            ref = schema["$ref"]
            target = source if ref == "#" else defs.get(ref.removeprefix("#/$defs/"))
            if target is None or seen > 32:
                return {}
            schema = {**target, **{k: v for k, v in schema.items() if k != "$ref"}}
            seen += 1
        if isinstance(schema, dict) and "allOf" in schema and len(schema["allOf"]) == 1:
            schema = deref({**schema["allOf"][0], **{k: v for k, v in schema.items() if k != "allOf"}})
        return schema

    def walk(node: Any, schema: Any) -> Any:
        schema = deref(schema)
        if not isinstance(schema, dict):
            return node
        if isinstance(node, dict):
            obj = schema if "properties" in schema else _object_branch(node, schema, deref)
            if obj is None:
                return node
            props = obj.get("properties") or {}
            required = set(obj.get("required") or ())
            result = {}
            for key, item in node.items():
                prop = props.get(key)
                if item is None and prop is not None and key not in required and not _accepts_null(deref(prop)):
                    continue
                result[key] = walk(item, prop) if prop is not None else item
            return result
        if isinstance(node, list):
            items = schema.get("items")
            if items is None:
                branch = _first_branch(schema, deref, lambda s: s.get("type") == "array")
                items = branch.get("items") if branch else None
            return [walk(item, items) for item in node] if items is not None else node
        return node

    return walk(value, source)


def _first_branch(
    schema: Mapping[str, Any], deref: Callable[[Any], Any], predicate: Callable[[Mapping[str, Any]], bool]
) -> Mapping[str, Any] | None:
    for branch in schema.get("anyOf") or schema.get("oneOf") or ():
        branch = deref(branch)
        if isinstance(branch, dict) and predicate(branch):
            return branch
    return None


def _object_branch(node: Mapping[str, Any], schema: Mapping[str, Any], deref: Callable[[Any], Any]) -> Any:
    keys = set(node)
    return _first_branch(schema, deref, lambda s: "properties" in s and keys <= set(s["properties"]))


def strip_answer_nulls(text: str, source: Mapping[str, Any]) -> str:
    """`drop_synthetic_nulls` for a JSON answer; text that is not JSON is returned unchanged
    (the agent runtime reports it as invalid output)."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return text
    return json.dumps(drop_synthetic_nulls(value, source), ensure_ascii=False, separators=(",", ":"))
