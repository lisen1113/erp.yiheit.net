from types import SimpleNamespace
from uuid import uuid4

import pytest
from yihe_api.quotations.contract_flow import Decision, decide, requirements
from yihe_api.quotations.contracts import Refused


@pytest.fixture
def flow():
    maker, submitter, reviewer = uuid4(), uuid4(), uuid4()
    contract = SimpleNamespace(created_by=maker, quotation_id=uuid4())
    version = SimpleNamespace(version_no=3, created_by=maker)
    report = dict(
        risk="HIGH",
        routes=["FINANCE", "LEGAL", "MANAGEMENT"],
        required={"FINANCE": ["payment"], "LEGAL": ["law"]},
        blockers=[],
        basis="a" * 64,
    )
    events = []

    def send(action="submit", route="SUBMIT", actor=submitter, **kw):
        data = Decision(
            version_no=version.version_no,
            sequence=len(events),
            action=action,
            route=route,
            basis=report["basis"],
            comment="test",
            **kw,
        )
        status, evidence = decide(contract, version, actor, data, report, events)
        events.append(
            SimpleNamespace(status=status, evidence=evidence, requirement_hash=data.basis)
        )
        return status

    return send, report, maker, reviewer


@pytest.mark.parametrize(
    ("level", "roles", "auto", "expected"),
    [
        ("LOW", [], True, []),
        ("LOW", [], False, ["BUSINESS"]),
        ("LOW", ["FINANCE"], True, ["FINANCE"]),
        ("MEDIUM", [], True, ["BUSINESS"]),
        ("HIGH", ["LEGAL"], True, ["LEGAL", "MANAGEMENT"]),
    ],
)
def test_routes(level, roles, auto, expected):
    assert requirements(level, set(roles), auto) == set(expected)


def test_joint(flow):
    send, r, maker, other = flow
    send()
    with pytest.raises(Refused):
        send("approve", "MANAGEMENT", exception=True, acknowledge=True)
    for who in (maker,):
        with pytest.raises(Refused):
            send("approve", "LEGAL", who)
    for role in ["LEGAL", "FINANCE"]:
        assert send("approve", role, other) == "pending"
    for who in (maker, other):
        with pytest.raises(Refused):
            send("approve", "MANAGEMENT", who, acknowledge=who == maker)
    assert send("approve", "MANAGEMENT", exception=True, acknowledge=True) == "approved"


def test_unknown_auto(flow):
    send, r, _, _ = flow
    r.update(risk="LOW", routes=[], required={}, blockers=["UNKNOWN"])
    with pytest.raises(Refused):
        send()
    r["blockers"] = []
    assert send() == "approved"


def test_rejected_closed(flow):
    send, r, _, other = flow
    send()
    assert send("reject", "LEGAL", other) == "rejected"
    with pytest.raises(Refused):
        send()


def test_new_basis(flow):
    send, r, _, other = flow
    send()
    r.update(basis="b" * 64)
    with pytest.raises(Refused):
        send("approve", "LEGAL", other)


def test_medium_escalation(flow):
    send, r, _, other = flow
    r.update(risk="MEDIUM", required={}, routes=["BUSINESS"])
    send()
    with pytest.raises(Refused):
        send("approve", "MANAGEMENT", other)
    assert send("approve", "MANAGEMENT", other, exception=True, acknowledge=True) == "approved"


def test_standard_policy(monkeypatch):
    from test_clause_rules import plan, standard
    from yihe_api.quotations.contract_flow import assessed_risk, automatic_policy

    report = plan([standard()])
    assert report["risk"] is None and assessed_risk(report) == "LOW"
    assert assessed_risk(plan([standard(risk="HIGH")])) is None
    assert assessed_risk({}) is None
    company = uuid4()
    report["basis"] = {"template": "a" * 64}
    monkeypatch.setenv("ERP_CONTRACT_AUTO_LOW", str(company) + ":" + "a" * 64)
    assert automatic_policy(company, report)
    assert not automatic_policy(uuid4(), report)
    report["basis"]["template"] = "b" * 64
    assert not automatic_policy(company, report)


def test_explicit_escalation(flow):
    send, r, _, other = flow
    r.update(risk="MEDIUM", required={"FINANCE": ["account"]}, routes=["FINANCE"])
    send(escalate=True)
    assert send("approve", "FINANCE", other) == "pending"
    assert send("approve", "MANAGEMENT", other) == "approved"


def test_rejection_fits_audit_limit(flow):
    send, report, _, _ = flow
    report["blockers"] = ["UNKNOWN_RISK"] * 14
    with pytest.raises(Refused) as exc:
        send()
    assert exc.value.reason.startswith("BLOCKED:UNKNOWN_RISK")
    from yihe_api.audit.service import CONTROLLED

    assert len(exc.value.reason) <= 100 and CONTROLLED.fullmatch(exc.value.reason)
