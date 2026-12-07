"""Structured descriptions across independently configured product categories."""

import pytest
from yihe_api.product_descriptions.engine import Segment, Variant, render, validate_templates


@pytest.mark.parametrize(
    ("model", "mpn", "attributes", "short_fields", "detail_fields"),
    [
        (
            "Surface Laptop Ultra",
            "EP2-56981",
            {"cpu": "NVIDIA RTX Spark™ N1X", "ram": "24GB", "ssd": "512GB", "color": "Platinum"},
            "cpu ram ssd color",
            "cpu ram ssd color",
        ),
        (
            "Surface Pro fixture",
            "SYN-PRO",
            {"cpu": "CPU A", "screen": "13 in"},
            "cpu",
            "cpu screen",
        ),
        (
            "Surface accessory fixture",
            "SYN-DOCK",
            {"interface": "USB-C", "compatibility": "Test device", "color": "Black"},
            "interface color",
            "interface compatibility color",
        ),
        (
            "Lenovo commercial PC fixture",
            "SYN-PC",
            {"cpu": "CPU B", "ram": "16GB", "ssd": "1TB", "os": "Test OS"},
            "cpu ram ssd",
            "cpu ram ssd os",
        ),
        (
            "Rack server fixture",
            "SYN-SERVER",
            {"cpu": "CPU C", "cpu_count": 2, "ram": "64GB", "raid": "RAID 1", "nic": "10GbE"},
            "cpu ram",
            "cpu cpu_count ram raid nic",
        ),
        ("NVIDIA product fixture", "SYN-GPU", {"gpu": "GPU A"}, "gpu", "gpu"),
        (
            "Microsoft 365 fixture",
            None,
            {"license": "Per user", "term": "12 months", "billing": "Monthly"},
            "license term",
            "license term billing",
        ),
        (
            "Technical service fixture",
            None,
            {"scope": "Setup", "period": "One day"},
            "scope",
            "scope period",
        ),
    ],
)
def test_bilingual_category_descriptions(model, mpn, attributes, short_fields, detail_fields):
    variants: dict[Variant, list[Segment]] = {
        "short_zh": [Segment(text="{model}")],
        "short_en": [Segment(text="{model_en}")],
        "detailed_zh": [Segment(text="型号：{model}")],
        "detailed_en": [Segment(text="Model: {model_en}")],
    }
    for kind, fields in (("short", short_fields), ("detailed", detail_fields)):
        for variant, segments in variants.items():
            if variant.startswith(kind):
                segments.extend(Segment(text=f"{{attr.{field}}}") for field in fields.split())
                if kind == "detailed":
                    label = "原厂料号" if variant.endswith("zh") else "MPN"
                    segments.append(Segment(text=f"{label} {{mpn}}", required=bool(mpn)))
    cpu = "cpu" if "cpu" in attributes else None
    validate_templates(variants, set(attributes), cpu)
    values = {"model": f"{model} 样例", "model_en": model, "mpn": mpn}
    values.update({f"attr.{key}": val for key, val in attributes.items()})
    for variant, segments in variants.items():
        rendered = render(variant, segments, values)
        assert rendered == render(variant, segments, dict(reversed(list(values.items()))))
        assert not rendered.missing_fields
        assert model in rendered.text
        if mpn:
            assert (mpn in rendered.text) == variant.startswith("detailed")
        if cpu:
            assert attributes["cpu"] in rendered.text
    if cpu:
        del values["attr.cpu"]
        rendered = render("short_en", variants["short_en"], values)
        assert rendered.missing_fields == ("attr.cpu",)
        assert attributes["cpu"] not in rendered.text


@pytest.mark.parametrize(
    "placeholder", ["{unknown}", "{model[0]}", "{model!r}", "{model:>3}", "literal"]
)
def test_reject_unstructured_placeholder(placeholder):
    with pytest.raises(ValueError):
        validate_templates(
            {
                "short_zh": [Segment(text=placeholder)],
                "short_en": [Segment(text="{model_en}")],
                "detailed_zh": [Segment(text="{model}")],
                "detailed_en": [Segment(text="{model_en}")],
            },
            set(),
            None,
        )
