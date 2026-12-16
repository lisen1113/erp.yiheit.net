from uuid import uuid4

import pytest
from yihe_api.rbac.department_tree import DepartmentNode, DepartmentTree


def test_department_visibility_requires_explicit_subtree_scope():
    company, root, child, leaf, sibling = (uuid4() for _ in range(5))
    tree = DepartmentTree(
        company,
        [
            DepartmentNode(root, company, None, True),
            DepartmentNode(child, company, root, True),
            DepartmentNode(leaf, company, child, True),
            DepartmentNode(sibling, company, root, True),
            DepartmentNode(uuid4(), company, child, False),
            DepartmentNode(uuid4(), company, child, True, pending_assignment=True),
        ],
    )
    assert tree.visible_departments(child) == {child}
    assert tree.visible_departments(child, include_descendants=True) == {child, leaf}
    for invalid in (child, leaf):
        with pytest.raises(ValueError, match="DEPARTMENT_CYCLE"):
            tree.validate_move(child, invalid)
    tree.validate_move(child, sibling)


def test_inactive_pending_and_foreign_departments_fail_closed():
    company, pending, disabled, child, foreign = (uuid4() for _ in range(5))
    tree = DepartmentTree(
        company,
        [
            DepartmentNode(pending, company, None, True, pending_assignment=True),
            DepartmentNode(disabled, company, None, False),
            DepartmentNode(child, company, disabled, True),
            DepartmentNode(foreign, uuid4(), None, True),
        ],
    )
    for invalid in (pending, disabled, child, foreign):
        with pytest.raises(ValueError, match="DEPARTMENT_UNAVAILABLE"):
            tree.visible_departments(invalid, include_descendants=True)


def test_invalid_department_paths_do_not_grant_access():
    company, first, second = uuid4(), uuid4(), uuid4()
    with pytest.raises(ValueError, match="DEPARTMENT_PARENT_UNAVAILABLE"):
        DepartmentTree(company, [DepartmentNode(first, company, second, True)])
    tree = DepartmentTree(
        company,
        [
            DepartmentNode(first, company, second, True),
            DepartmentNode(second, company, first, True),
        ],
    )
    with pytest.raises(ValueError, match="DEPARTMENT_CYCLE"):
        tree.require_assignable(first)


def test_historical_department_checks_current_access_without_backfill():
    from uuid import uuid4

    from yihe_api.rbac.department_tree import historical_department

    old, new = uuid4(), uuid4()
    with pytest.raises(PermissionError):
        historical_department(old, {new})
    assert historical_department(old, {old, new}) == old
    assert historical_department(None, {new}) is None
