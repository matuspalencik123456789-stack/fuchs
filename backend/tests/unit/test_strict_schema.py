"""Pydantic / JSON schema → OpenAI strict schema (M1_PLAN.md steps 5–6, spike §5).

Rules under test come from the structured-outputs guide (read 2026-12-15); see strict_schema.py.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Literal

import pytest
from pydantic import BaseModel, Field, HttpUrl, RootModel

from adpilot.ai.agents import all_agents, check_output_schemas
from adpilot.ai.agents.demo_brief import ClientBrief
from adpilot.ai.model_router.strict_schema import (
    SUPPORTED_FORMATS,
    SchemaNotSupported,
    drop_synthetic_nulls,
    strip_answer_nulls,
    to_strict,
)

GOLDEN = Path(__file__).parents[1] / "fixtures" / "ai" / "openai"


def assert_strict(schema: Any, path: str = "#") -> None:
    """Structural invariants every converted schema must satisfy."""
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            assert schema["additionalProperties"] is False, path
            assert schema["required"] == list(schema["properties"]), path
        assert not {"title", "default", "allOf", "oneOf", "discriminator"} & set(schema), path
        if "format" in schema:
            assert schema["format"] in SUPPORTED_FORMATS, path
        for key, value in schema.items():
            assert_strict(value, f"{path}/{key}")
    elif isinstance(schema, list):
        for i, value in enumerate(schema):
            assert_strict(value, f"{path}/{i}")


class Address(BaseModel):
    city: str
    postcode: str | None = None


class Contact(BaseModel):
    """A contact."""

    name: str = Field(description="Full name")
    limit: int = 5
    website: HttpUrl | None = None
    kind: Literal["lead", "client"] = "lead"
    since: date | None = None
    home: Address = Field(description="Where they live")
    other: Address | None = None
    tags: list[str] = []
    children: list[Contact] = []


# --------------------------------------------------------------------------- conversion
def test_client_brief_matches_golden() -> None:
    expected = json.loads((GOLDEN / "schema_client_brief.json").read_text())
    assert to_strict(ClientBrief) == expected


def test_every_agent_output_model_converts() -> None:
    assert all_agents(), "the agent catalog is empty"
    for agent in all_agents():
        assert_strict(to_strict(agent.output_model))
    check_output_schemas()  # what worker startup runs


def test_optional_fields_become_required_and_nullable() -> None:
    schema = to_strict(Contact)
    assert_strict(schema)
    props = schema["properties"]
    assert schema["required"] == list(Contact.model_fields)
    assert props["name"] == {"description": "Full name", "type": "string"}  # required stays as is
    assert props["limit"] == {"type": ["integer", "null"]}
    assert props["kind"] == {"anyOf": [{"enum": ["lead", "client"], "type": "string"}, {"type": "null"}]}
    assert props["since"] == {"anyOf": [{"format": "date", "type": "string"}, {"type": "null"}]}
    assert props["other"] == {"anyOf": [{"$ref": "#/$defs/Address"}, {"type": "null"}]}
    assert props["tags"] == {"anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}]}
    # Already nullable in the source: not wrapped twice.
    assert props["website"]["anyOf"][1] == {"type": "null"} and len(props["website"]["anyOf"]) == 2


def test_unsupported_format_is_dropped_supported_kept() -> None:
    props = to_strict(Contact)["properties"]
    assert "format" not in props["website"]["anyOf"][0]  # Pydantic's "uri": not in the provider's list
    assert props["since"]["anyOf"][0]["format"] == "date"


def test_ref_with_description_is_inlined_bare_ref_kept() -> None:
    props = to_strict(Contact)["properties"]
    assert props["home"]["description"] == "Where they live"
    assert props["home"]["type"] == "object" and "$ref" not in props["home"]
    assert props["home"]["properties"]["postcode"] == {"anyOf": [{"type": "string"}, {"type": "null"}]}


def test_recursive_model_keeps_definitions() -> None:
    schema = to_strict(Contact)
    assert schema["type"] == "object"
    assert schema["properties"]["children"]["anyOf"][0]["items"] == {"$ref": "#/$defs/Contact"}
    assert set(schema["$defs"]) == {"Address", "Contact"}
    assert_strict(schema["$defs"])


def test_discriminated_union_becomes_any_of() -> None:
    class Cat(BaseModel):
        kind: Literal["cat"]
        lives: int

    class Dog(BaseModel):
        kind: Literal["dog"]
        good: bool

    class Pet(BaseModel):
        pet: Cat | Dog = Field(discriminator="kind")

    schema = to_strict(Pet)
    assert_strict(schema)
    assert [b["$ref"] for b in schema["properties"]["pet"]["anyOf"]] == ["#/$defs/Cat", "#/$defs/Dog"]


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            {"type": "object", "properties": {"m": {"type": "object", "additionalProperties": {"type": "integer"}}}},
            "free-form objects",
        ),
        (
            {"type": "object", "properties": {"t": {"type": "array", "prefixItems": [{"type": "string"}]}}},
            "prefixItems",
        ),
        ({"type": "object", "properties": {"s": {"type": "array", "uniqueItems": True, "items": {}}}}, "uniqueItems"),
        ({"type": "object", "properties": {"x": {"not": {"type": "string"}}}}, "not"),
        ({"type": "object", "properties": {"x": {"allOf": [{"type": "string"}, {"minLength": 1}]}}}, "allOf"),
        ({"type": "object", "properties": {"x": {"$ref": "#/$defs/Missing"}}}, "unresolvable"),
        ({"type": "string"}, "root must be an object"),
        ({"anyOf": [{"type": "object", "properties": {}}, {"type": "null"}]}, "root must be an object"),
    ],
)
def test_unsupported_constructs_fail_closed(source: dict[str, Any], message: str) -> None:
    with pytest.raises(SchemaNotSupported, match=message):
        to_strict(source)


def test_pydantic_constructs_that_strict_mode_cannot_express() -> None:
    class Free(BaseModel):
        scores: dict[str, int]

    class Tags(BaseModel):
        tags: set[str]

    class Root(RootModel[list[int]]):
        pass

    for model in (Free, Tags, Root):
        with pytest.raises(SchemaNotSupported):
            to_strict(model)


def test_nesting_depth_limit() -> None:
    def nested(depth: int) -> dict[str, Any]:
        node: dict[str, Any] = {"type": "object", "properties": {"leaf": {"type": "string"}}}
        for _ in range(depth - 1):
            node = {"type": "object", "properties": {"child": node}}
        return node

    to_strict(nested(10))
    with pytest.raises(SchemaNotSupported, match="levels of nesting"):
        to_strict(nested(11))


def test_size_limits() -> None:
    many = {"type": "object", "properties": {f"p{i}": {"type": "integer"} for i in range(5001)}}
    with pytest.raises(SchemaNotSupported, match="object properties"):
        to_strict(many)
    enums = {"type": "object", "properties": {"e": {"type": "string", "enum": [f"v{i}" for i in range(1001)]}}}
    with pytest.raises(SchemaNotSupported, match="enum values"):
        to_strict(enums)
    long_enum = {
        "type": "object",
        "properties": {"e": {"type": "string", "enum": [f"{i:03d}" + "x" * 60 for i in range(251)]}},
    }
    with pytest.raises(SchemaNotSupported, match="250 values"):
        to_strict(long_enum)
    names = {"type": "object", "properties": {f"{i:04d}" + "n" * 60: {"type": "integer"} for i in range(1900)}}
    with pytest.raises(SchemaNotSupported, match="characters"):
        to_strict(names)


# --------------------------------------------------------------------------- answers
def test_synthetic_nulls_are_removed_so_defaults_apply() -> None:
    answer = {
        "name": "Ada",
        "limit": None,
        "website": None,
        "kind": None,
        "since": None,
        "home": {"city": "Brno", "postcode": None},
        "other": None,
        "tags": None,
        "children": [
            {
                "name": "Bo",
                "limit": 2,
                "website": None,
                "kind": "client",
                "since": None,
                "home": {"city": "Kosice", "postcode": "04001"},
                "other": None,
                "tags": None,
                "children": None,
            }
        ],
    }
    cleaned = drop_synthetic_nulls(answer, Contact.model_json_schema())
    # Keys whose source type accepts null keep it; the others go so Pydantic applies the default.
    assert cleaned == {
        "name": "Ada",
        "website": None,
        "since": None,
        "home": {"city": "Brno", "postcode": None},
        "other": None,
        "children": [
            {
                "name": "Bo",
                "limit": 2,
                "website": None,
                "kind": "client",
                "since": None,
                "home": {"city": "Kosice", "postcode": "04001"},
                "other": None,
            }
        ],
    }
    contact = Contact.model_validate(cleaned)
    assert (contact.limit, contact.kind, contact.tags) == (5, "lead", [])
    assert contact.children[0].children == []


def test_required_nulls_are_left_for_validation_to_reject() -> None:
    cleaned = drop_synthetic_nulls({"name": None, "home": None}, Contact.model_json_schema())
    assert cleaned == {"name": None, "home": None}


def test_strip_answer_nulls_leaves_non_json_untouched() -> None:
    assert strip_answer_nulls("not json", ClientBrief.model_json_schema()) == "not json"
    assert strip_answer_nulls('{"a": 1}', {"type": "object", "properties": {}}) == '{"a":1}'
