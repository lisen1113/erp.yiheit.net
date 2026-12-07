"""Render fixed templates from explicit SKU values."""

import hashlib
import json
from dataclasses import dataclass
from string import Formatter
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Variant = Literal["short_zh", "short_en", "detailed_zh", "detailed_en"]
VARIANTS = {"short_zh", "short_en", "detailed_zh", "detailed_en"}
FIELDS = {"brand", "series", "series_en", "model", "model_en", "sku_code", "mpn"}


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=300)
    required: bool = True


def placeholders(segment: Segment) -> list[str]:
    names = []
    for _, field, spec, conversion in Formatter().parse(segment.text):
        if field is not None:
            if not field or spec or conversion:
                raise ValueError("Unsupported placeholder")
            names.append(field)
    if not names:
        raise ValueError("A segment must refer to a structured field")
    return names


def validate_templates(
    variants: dict[Variant, list[Segment]], attributes: set[str], cpu_attribute: str | None
) -> None:
    if set(variants) != VARIANTS:
        raise ValueError("All four language and length variants are required")
    allowed = FIELDS | {f"attr.{name}" for name in attributes}
    for variant, segments in variants.items():
        if not 1 <= len(segments) <= 24 or variant.startswith("short") and len(segments) > 5:
            raise ValueError("Invalid number of description segments")
        required = set()
        for segment in segments:
            fields = set(placeholders(segment))
            if not fields <= allowed or (variant.startswith("short") and "mpn" in fields):
                raise ValueError("Unknown or unsupported description field")
            if segment.required:
                required.update(fields)
        if cpu_attribute and f"attr.{cpu_attribute}" not in required:
            raise ValueError("CPU must be an explicit required field")


def display(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return ", ".join(text for item in value if (text := display(item)))
    if isinstance(value, (bool, int, float)):
        return json.dumps(value, allow_nan=False)
    return ""


@dataclass(frozen=True)
class Rendered:
    text: str
    missing_fields: tuple[str, ...]
    input_sha256: str


def render(variant: Variant, segments: list[Segment], values: dict[str, Any]) -> Rendered:
    fragments = []
    missing = set()
    for segment in segments:
        fields = placeholders(segment)
        rendered = {field: display(values.get(field)) for field in fields}
        absent = {field for field, value in rendered.items() if not value}
        if absent:
            if segment.required:
                missing.update(absent)
            continue
        # Only validated keys are read. The formatter never traverses attributes.
        fragments.append(
            "".join(
                literal + (rendered[field] if field is not None else "")
                for literal, field, _, _ in Formatter().parse(segment.text)
            )
        )
    separator = " / " if variant.startswith("short") else "，" if variant.endswith("zh") else ", "
    digest = hashlib.sha256(
        json.dumps(
            values, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
    ).hexdigest()
    return Rendered(separator.join(fragments), tuple(sorted(missing)), digest)
