from dataclasses import replace
from uuid import uuid4

import pytest
from yihe_api.quotations.clause_rules import Facts, Standard, analyze
from yihe_api.quotations.template_engine import Edit, Pin, Wording

WORDS = Wording(title_zh="合成测试", body_zh="合成条款")
FACTS = Facts((), False, False, False, "synthetic")


def standard(code="BASE", kind="notice", tag="common", risk="LOW", mode="CONTROLLED_TEXT", **kw):
    return (
        Pin(id=uuid4(), sha256="a" * 64),
        Standard(
            code=code,
            language="zh",
            category=kind,
            tag=tag,
            risk_level=risk,
            editable_mode=mode,
            wording=WORDS,
            **kw,
        ),
        1,
    )


def edit(**kw):
    return Edit(reason="测试修订", **kw)


def wording(value="修订条款"):
    return Wording(title_zh="合成测试", body_zh=value)


def plan(rows, changes=None, facts=FACTS, tags=None):
    return analyze(rows, tags or set(), facts, changes or {}, [])


@pytest.mark.parametrize("grade,legal", [("LOW", False), ("MEDIUM", True), ("HIGH", True)])
def test_legal_floor(grade, legal):
    p = plan([standard(risk=grade)], {"BASE": edit(wording=wording())})
    assert ("LEGAL" in p["required"]) == legal and p["required"]["BUSINESS"] == ["BASE"]
    assert p["instances"][0]["diff"] == ["body_zh"] and p["risk"] == grade
    assert p["blockers"] == ["T044_PENDING"]


def test_mixed_deterministic():
    rows = [
        standard(),
        standard("DEVICE", "warranty", "hardware"),
        standard("CLOUD", "subscription", "subscription"),
        standard("SUPPORT", "acceptance", "service"),
    ]
    tags = {"service", "subscription", "hardware"}
    p = plan(rows, tags=tags)
    assert [x["code"] for x in p["instances"]] == ["BASE", "DEVICE", "CLOUD", "SUPPORT"]
    assert p == plan(rows, tags=tags) and p["blockers"] == ["T044_PENDING"]
    assert "MISSING:service" in plan(rows[:-1], tags=tags)["blockers"]
    assert len(plan(rows)["instances"]) == 1


def test_cumulative_rules():
    rows = [standard("LAW", "law", risk="HIGH"), standard("PAY", "payment")]
    p = plan(
        rows,
        {"PAY": edit(wording=wording()), "LAW": edit(wording=wording())},
        Facts((), True, True, True, "test"),
    )
    assert set(p["required"]) == {"LEGAL", "BUSINESS", "FINANCE", "BUSINESS_OWNER", "MANAGEMENT"}
    assert set(p["required"]["FINANCE"]) == {"PAY", "TERMS_EXCEEDED", "PAYMENT_OR_ACCOUNT"}
    assert "VERIFY_STRUCTURED_TERMS:PAY" in p["blockers"]
    assert (
        "RETURN_TO_QUOTATION" in plan(rows, facts=replace(FACTS, quote_mismatch=True))["blockers"]
    )


def test_unknown_cannot_clear():
    p = plan([], facts=Facts())
    assert {
        "SPECIAL_UNKNOWN",
        "EVIDENCE_UNKNOWN",
        "FINANCE_CHANGE_UNKNOWN",
        "ABOVE_THRESHOLD_UNKNOWN",
        "OUTSIDE_TERMS_UNKNOWN",
        "MISSING:common",
    } <= set(p["blockers"])
    assert p["status"] == "DRAFT_ONLY"


@pytest.mark.parametrize("mode", ["LOCKED", "PARAMETER_ONLY"])
def test_no_free_text(mode):
    row = standard(mode=mode, parameters={"CUSTOM": wording()} if mode == "PARAMETER_ONLY" else {})
    with pytest.raises(ValueError):
        plan([row], {"BASE": edit(wording=wording())})
    if mode == "PARAMETER_ONLY":
        p = plan([row], {"BASE": edit(parameter="CUSTOM")})
        assert p["instances"][0]["parameter"] == "CUSTOM"
        with pytest.raises(ValueError):
            plan([row], {"BASE": edit(parameter="UNKNOWN")})


@pytest.mark.parametrize("value", ["{total}", "100.00", "<a>", "https://invalid.example", "{bank}"])
def test_structured_guard(value):
    with pytest.raises(ValueError):
        plan([standard()], {"BASE": edit(wording=wording(value))})


def test_required_and_ambiguous():
    row = standard()
    with pytest.raises(ValueError):
        plan([row], {"BASE": edit(selected=False)})
    with pytest.raises(ValueError):
        plan([row, row])
    with pytest.raises(ValueError):
        plan([row], {"OTHER": edit(position=1)})
    with pytest.raises(ValueError):
        Edit(reason="  ", selected=False)


def test_swap_keeps_highest():
    one, a, n = standard("OLD", "liability", risk="HIGH")
    two, b, m = standard("NEW")
    rows = [
        standard(),
        (one.model_copy(update=dict(optional=True, exclusive_group="ALT")), a, n),
        (
            two.model_copy(
                update=dict(optional=True, default_selected=False, exclusive_group="ALT")
            ),
            b,
            m,
        ),
    ]
    assert "EXCLUSIVE:ALT" in plan(rows, {"NEW": edit(selected=True)})["blockers"]
    p = plan(rows, {"OLD": edit(selected=False), "NEW": edit(selected=True)})
    assert p["risk"] == "HIGH" and p["instances"][-1]["effective_risk"] == "HIGH"
    assert "LEGAL" in p["required"]


def test_bilingual_change():
    pin, s, n = standard()
    words = Wording(title_en="Test", body_en="Test only", **WORDS.model_dump(exclude_defaults=True))
    row = (pin, s.model_copy(update=dict(language="bilingual", wording=words)), n)
    with pytest.raises(ValueError):
        plan([row], {"BASE": edit(wording=wording())})
    p = plan([row], {"BASE": edit(wording=words.model_copy(update={"body_en": "Updated"}))})
    assert p["instances"][0]["diff"] == ["body_en"]
    assert p["required"]["TRANSLATION_REVIEW"] == ["BASE"]


def test_special_and_rental():
    rows = [
        standard(),
        standard("RENT", "rental", "rental"),
        standard("DATA", "privacy", "data", "HIGH"),
    ]
    f = replace(FACTS, special=("data", "rental"))
    p = plan(rows, facts=f)
    assert "RENTAL_CONTEXT_REQUIRED" in p["blockers"] and len(p["instances"]) == 2
    assert p["required"]["LEGAL"] == ["DATA"]
    assert len(plan(rows, facts=replace(f, rental_contract=True))["instances"]) == 3
