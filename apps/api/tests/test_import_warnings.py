from yihe_api.product_categories.schema import validate_schema
from yihe_api.products.imports import warnings_for


def test_recommended_and_length_warnings() -> None:
    schema = validate_schema(
        {"type": "object", "properties": {"count": {"type": "integer"}}, "recommended": ["count"]}
    )
    assert not warnings_for("名" * 179, "English", {"count": 0}, schema)
    assert len(warnings_for("名" * 180, None, {}, schema)) == 3
