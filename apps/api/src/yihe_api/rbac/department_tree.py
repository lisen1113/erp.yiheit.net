"""Company-scoped department hierarchy checks for T027."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class DepartmentNode:
    id: UUID
    company_id: UUID
    parent_id: UUID | None
    is_active: bool
    pending_assignment: bool = False


class DepartmentTree:
    def __init__(self, company_id: UUID, rows: Iterable[DepartmentNode]) -> None:
        self.nodes = {row.id: row for row in rows if row.company_id == company_id}
        self.children: dict[UUID, list[UUID]] = defaultdict(list)
        for node in self.nodes.values():
            if node.parent_id is not None:
                if node.parent_id not in self.nodes:
                    raise ValueError("DEPARTMENT_PARENT_UNAVAILABLE")
                self.children[node.parent_id].append(node.id)

    def require_assignable(self, department_id: UUID) -> None:
        current: UUID | None = department_id
        visited: set[UUID] = set()
        while current is not None:
            if current in visited:
                raise ValueError("DEPARTMENT_CYCLE")
            visited.add(current)
            node = self.nodes.get(current)
            if node is None or not node.is_active or node.pending_assignment:
                raise ValueError("DEPARTMENT_UNAVAILABLE")
            current = node.parent_id

    def visible_departments(
        self, employee_department_id: UUID, *, include_descendants: bool = False
    ) -> set[UUID]:
        """The caller must resolve subtree permission for this company and action."""
        self.require_assignable(employee_department_id)
        visible = {employee_department_id}
        if include_descendants:
            pending = [employee_department_id]
            while pending:
                for child in self.children[pending.pop()]:
                    node = self.nodes[child]
                    if node.is_active and not node.pending_assignment and child not in visible:
                        visible.add(child)
                        pending.append(child)
        return visible

    def validate_move(self, department_id: UUID, parent_id: UUID | None) -> None:
        self.require_assignable(department_id)
        if parent_id is None:
            return
        self.require_assignable(parent_id)
        current: UUID | None = parent_id
        while current is not None:
            if current == department_id:
                raise ValueError("DEPARTMENT_CYCLE")
            current = self.nodes[current].parent_id


def historical_department(original: UUID | None, visible: set[UUID]) -> UUID | None:
    """Only call after company and action checks. None means unverified provenance."""
    if original is not None and original not in visible:
        raise PermissionError("DEPARTMENT_ACCESS_DENIED")
    return original
