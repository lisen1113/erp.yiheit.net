"""Company organization maintenance and governed responsibility transfers."""

from base64 import b64decode
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from typing import Literal
from uuid import UUID
from zipfile import BadZipFile

from fastapi import APIRouter, Request, Response
from openpyxl import Workbook  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import literal, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor
from yihe_api.auth.models import Department, DepartmentGrant, Employee, User
from yihe_api.auth.router import DB, available, revoke_all
from yihe_api.db.models import Company
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.customer_models import CustomerProfile
from yihe_api.master_data.customer_spreadsheet import values_from_csv, values_from_xlsx
from yihe_api.master_data.router import Idempotency
from yihe_api.master_data.supplier_models import SupplierProfile
from yihe_api.pricing.models import ProductOwnerAssignment
from yihe_api.products.router import audit, execute
from yihe_api.rbac.models import Permission, Role, RolePermission, UserRole
from yihe_api.rbac.policy import ROLE_MANAGE, Scope, company_tree, scope_filters
from yihe_api.rbac.router import Current, locked_principal

router = APIRouter(prefix="/organization", tags=["organization"])
PATH = "/api/v1/organization"
MANAGE = "organization.manage"
SUBTREE = "organization.subtree"
HANDOVER = "organization.handover"


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: UUID | None = None
    version_no: int = Field(default=0, ge=0)
    is_active: bool = True


class DepartmentInput(Record):
    preview: str | None = None
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=100)
    parent_id: UUID | None = None
    manager_id: UUID | None = None


class EmployeeInput(Record):
    employee_no: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=100)
    department_id: UUID
    mobile: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=254)
    is_salesperson: bool = False


class GrantInput(Record):
    user_id: UUID
    department_id: UUID
    permission: Literal[
        "customer.view",
        "customer.edit",
        "customer.create",
        "customer.disable",
        "supplier.view",
        "supplier.edit",
        "supplier.create",
        "supplier.disable",
    ]


class Transfer(BaseModel):
    kind: Literal["customer", "supplier"]
    id: UUID
    version_no: int = Field(ge=1)
    employee_id: UUID
    reason: str = Field(min_length=1, max_length=200)


def lock_company(db: Session, company: UUID) -> None:
    db.scalar(select(Company.id).where(Company.id == company).with_for_update())


def eligible(db: Session, company: UUID, employee_id: UUID) -> Employee:
    person = db.scalar(
        select(Employee).where(
            Employee.company_id == company, Employee.id == employee_id, Employee.is_active.is_(True)
        )
    )
    if person is None:
        raise FinalFailure(ErrorCode.VALIDATION_ERROR)
    company_tree(db, company).require_assignable(person.department_id)
    return person


def revoke(db: Session, person: Employee, actor: Actor, request: Request) -> None:
    user = db.scalar(
        select(User)
        .where(User.company_id == actor.company_id, User.employee_id == person.id)
        .with_for_update()
    )
    if not user:
        return
    if user.id == actor.user_id:
        raise ApiError(ErrorCode.FORBIDDEN)
    user.status = "disabled"
    user.version_no += 1
    user.updated_by = actor.user_id
    now = datetime.now(UTC)
    revoke_all(db, user, now)
    for membership in db.scalars(
        select(UserRole)
        .where(
            UserRole.company_id == actor.company_id,
            UserRole.user_id == user.id,
            UserRole.revoked_at.is_(None),
        )
        .with_for_update()
    ):
        membership.revoked_at = now
        membership.revoked_by = actor.user_id
        membership.version_no += 1
        audit(
            db,
            request,
            actor,
            "user_role",
            membership.id,
            "revoked",
            metadata={"role_id": membership.role_id},
        )
    for assignment in db.scalars(
        select(ProductOwnerAssignment)
        .where(
            ProductOwnerAssignment.company_id == actor.company_id,
            ProductOwnerAssignment.product_owner_user_id == user.id,
            ProductOwnerAssignment.is_active.is_(True),
        )
        .with_for_update()
    ):
        assignment.is_active = False
        assignment.version_no += 1
        assignment.updated_by = actor.user_id
        audit(db, request, actor, "product_owner_assignment", assignment.id, "revoked")
    audit(db, request, actor, "app_user", user.id, "disabled")


def move_impact(
    db: Session, company: UUID, department: UUID, parent: UUID | None
) -> dict[str, object]:
    tree = company_tree(db, company)
    tree.validate_move(department, parent)
    moved = tree.visible_departments(department, include_descendants=True)

    def ancestors(start: UUID | None) -> set[UUID]:
        result: set[UUID] = set()
        while start:
            result.add(start)
            start = tree.nodes[start].parent_id
        return result

    before = ancestors(tree.nodes[department].parent_id)
    after = ancestors(parent)
    grants = list(
        db.scalars(
            select(DepartmentGrant)
            .where(DepartmentGrant.company_id == company, DepartmentGrant.is_active.is_(True))
            .order_by(DepartmentGrant.id)
        )
    )
    affected = list(
        db.scalars(
            select(Employee.id)
            .where(Employee.company_id == company, Employee.department_id.in_(moved))
            .order_by(Employee.id)
        )
    )
    facts = (
        company,
        department,
        parent,
        sorted(moved),
        sorted(before),
        sorted(after),
        affected,
        [(g.id, g.version_no) for g in grants],
    )
    return {
        "preview": sha256(repr(facts).encode()).hexdigest(),
        "departments": len(moved),
        "employees": len(affected),
        "gained_grants": [g.id for g in grants if g.department_id in after - before],
        "lost_grants": [g.id for g in grants if g.department_id in before - after],
    }


@router.get("/move-preview", operation_id="previewOrganizationMove")
def preview_move(
    db: DB, principal: Current, department: UUID, parent: UUID | None = None
) -> dict[str, object]:
    principal.require(MANAGE, company=True)
    try:
        return move_impact(db, principal.user.company_id, department, parent)
    except ValueError:
        raise ApiError(ErrorCode.VALIDATION_ERROR) from None


def save(
    db: Session, actor: Actor, request: Request, data: DepartmentInput | EmployeeInput | GrantInput
) -> UUID:
    company = actor.company_id
    tree = company_tree(db, company)
    values = data.model_dump(exclude={"id", "version_no", "preview"})
    row: Department | Employee | DepartmentGrant
    existing: Department | Employee | DepartmentGrant | None
    if isinstance(data, DepartmentInput):
        existing = db.scalar(
            select(Department).where(Department.company_id == company, Department.id == data.id)
        )
        if existing and existing.pending_assignment:
            raise ApiError(ErrorCode.FORBIDDEN)
        if existing and not existing.is_active and data.parent_id != existing.parent_id:
            raise FinalFailure(ErrorCode.CONFLICT)
        if existing and existing.is_active:
            tree.validate_move(existing.id, data.parent_id)
            if existing.parent_id != data.parent_id:
                impact = move_impact(db, company, existing.id, data.parent_id)
                if data.preview != impact["preview"]:
                    raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        elif data.parent_id:
            tree.require_assignable(data.parent_id)
        if data.manager_id:
            eligible(db, company, data.manager_id)
        if (
            existing
            and not data.is_active
            and (
                tree.children.get(existing.id)
                or db.scalar(
                    select(Employee.id)
                    .where(
                        Employee.company_id == company,
                        Employee.department_id == existing.id,
                        Employee.is_active.is_(True),
                    )
                    .limit(1)
                )
            )
        ):
            raise FinalFailure(ErrorCode.CONFLICT)
        values["code"] = data.code.upper()
        row = existing or Department()
    elif isinstance(data, EmployeeInput):
        existing = db.scalar(
            select(Employee).where(Employee.company_id == company, Employee.id == data.id)
        )
        if data.is_active or not existing or existing.department_id != data.department_id:
            tree.require_assignable(data.department_id)
        if (
            existing
            and existing.id == actor.employee_id
            and (not data.is_active or data.department_id != existing.department_id)
        ):
            raise ApiError(ErrorCode.FORBIDDEN)
        if existing and existing.is_active and not data.is_active:
            revoke(db, existing, actor, request)
            for dept in db.scalars(
                select(Department).where(
                    Department.company_id == company, Department.manager_id == existing.id
                )
            ):
                dept.manager_id = None
                dept.updated_by = actor.user_id
                dept.version_no += 1
                audit(db, request, actor, "department", dept.id, "manager_removed")
        if existing and (not data.is_active or existing.department_id != data.department_id):
            user_id = db.scalar(
                select(User.id).where(User.employee_id == existing.id, User.company_id == company)
            )
            for grant in db.scalars(
                select(DepartmentGrant).where(
                    DepartmentGrant.company_id == company,
                    DepartmentGrant.user_id == user_id,
                    DepartmentGrant.is_active.is_(True),
                )
            ):
                grant.is_active = False
                grant.version_no += 1
                grant.updated_by = actor.user_id
                audit(db, request, actor, "department_grant", grant.id, "revoked")
        values["employee_no"] = (
            data.employee_no
            if existing and existing.employee_no == data.employee_no
            else data.employee_no.upper()
        )
        row = existing or Employee()
    else:
        if data.user_id == actor.user_id:
            raise ApiError(ErrorCode.FORBIDDEN)
        target = db.scalar(
            select(User).where(
                User.id == data.user_id, User.company_id == company, User.status == "active"
            )
        )
        if (
            not target
            or eligible(db, company, target.employee_id).department_id != data.department_id
        ):
            raise ApiError(ErrorCode.FORBIDDEN)
        existing = db.scalar(
            select(DepartmentGrant).where(
                DepartmentGrant.company_id == company, DepartmentGrant.id == data.id
            )
        )
        if existing and (existing.user_id, existing.department_id, existing.permission) != (
            data.user_id,
            data.department_id,
            data.permission,
        ):
            raise FinalFailure(ErrorCode.CONFLICT)
        row = existing or DepartmentGrant()
    if data.id and not existing:
        raise ApiError(ErrorCode.NOT_FOUND)
    if data.version_no != (existing.version_no if existing else 0):
        raise FinalFailure(ErrorCode.VERSION_CONFLICT)
    if not existing:
        row.company_id = company
        row.created_by = actor.user_id
        db.add(row)
    for key, value in values.items():
        setattr(row, key, value)
    row.updated_by = actor.user_id
    row.version_no = data.version_no + 1
    db.flush()
    metadata: dict[str, object] = {"is_active": row.is_active}
    if isinstance(row, Employee):
        metadata["related_id"] = row.department_id
    elif isinstance(row, Department) and row.parent_id:
        metadata["related_id"] = row.parent_id
    elif isinstance(row, DepartmentGrant):
        metadata["related_id"] = row.user_id
    audit(
        db,
        request,
        actor,
        row.__tablename__,
        row.id,
        "updated" if existing else "created",
        metadata=metadata,
    )
    return row.id


@router.post("/records", operation_id="saveOrganizationRecord")
def maintain(
    payload: DepartmentInput | EmployeeInput | GrantInput,
    db: DB,
    principal: Current,
    request: Request,
    key: Idempotency,
) -> Response:
    principal = locked_principal(
        request, db, SUBTREE if isinstance(payload, GrantInput) else MANAGE
    )
    if isinstance(payload, GrantInput):
        principal.require(SUBTREE, company=True)
        principal.require(ROLE_MANAGE, company=True)
    else:
        principal.require(MANAGE, company=True)

    def work(tx: Session, actor: Actor) -> Success:
        lock_company(tx, actor.company_id)
        try:
            # The company lock protects the scope read and the resulting move.
            if payload.id and isinstance(payload, EmployeeInput):
                previous = tx.scalar(
                    select(Employee.department_id).where(
                        Employee.company_id == actor.company_id, Employee.id == payload.id
                    )
                )
                if previous and any(
                    payload.department_id in visible and previous not in visible
                    for visible in principal.departments.values()
                ):
                    raise ApiError(ErrorCode.FORBIDDEN)
            if payload.id and isinstance(payload, DepartmentInput) and payload.parent_id:
                # A plain department scope never grows through a parent change.
                # Only an explicit subtree grant can gain the moved branch.
                for code, visible in principal.departments.items():
                    if (
                        payload.parent_id in visible
                        and payload.id not in visible
                        and tx.scalar(
                            select(DepartmentGrant.id).where(
                                DepartmentGrant.company_id == actor.company_id,
                                DepartmentGrant.user_id == actor.user_id,
                                DepartmentGrant.department_id.in_(visible),
                                DepartmentGrant.permission == code,
                                DepartmentGrant.is_active.is_(True),
                            )
                        )
                    ):
                        raise ApiError(ErrorCode.FORBIDDEN)
            identifier = save(tx, actor, request, payload)
        except ValueError:
            raise FinalFailure(ErrorCode.VALIDATION_ERROR) from None
        except IntegrityError:
            raise FinalFailure(ErrorCode.CONFLICT) from None
        return Success("organization", identifier)

    return execute(
        db,
        request,
        "save",
        "organization",
        PATH + "/records",
        payload.model_dump(mode="json"),
        work,
        payload.id,
    )


@router.get("/records", operation_id="listOrganizationRecords")
def records(db: DB, principal: Current, response: Response) -> dict[str, list[dict[str, object]]]:
    manage = Scope.COMPANY in principal.grants.get(MANAGE, set())
    subtree = all(
        Scope.COMPANY in principal.grants.get(code, set()) for code in (SUBTREE, ROLE_MANAGE)
    )
    handover = Scope.COMPANY in principal.grants.get(HANDOVER, set())
    if not (manage or subtree or handover):
        principal.require(MANAGE, company=True)
    response.headers["Cache-Control"] = "private, no-store"
    company = principal.user.company_id
    result: dict[str, list[dict[str, object]]] = {}
    result["capabilities"] = [{"manage": manage, "subtree": subtree, "handover": handover}]
    for table in (Employee, Department, DepartmentGrant):
        if (table is DepartmentGrant and not subtree) or (
            table is Department and not (manage or subtree)
        ):
            result[table.__tablename__] = []
            continue
        query = select(table.__table__).where(table.company_id == company)
        if table is Employee and not manage:
            query = select(
                Employee.id,
                Employee.name,
                Employee.employee_no,
                Employee.department_id,
                Employee.is_active,
            ).where(Employee.company_id == company)
            if not subtree:
                from sqlalchemy import and_, or_

                limits = [
                    and_(
                        *scope_filters(
                            principal, code, Employee.company_id, owner_employee=Employee.id
                        )
                    )
                    for code in ("customer.edit", "supplier.edit")
                    if principal.grants.get(code)
                ]
                if not limits:
                    result["employee"] = []
                    continue
                query = query.where(or_(*limits))
        result[table.__tablename__] = [
            dict(row) for row in db.execute(query.order_by(table.id)).mappings()
        ]
    return result


@router.get("/handover", operation_id="listPendingOrganizationTransfers")
def pending_transfers(
    db: DB, principal: Current, employee: UUID | None = None
) -> list[dict[str, object]]:
    principal.require(HANDOVER, company=True)
    result: list[dict[str, object]] = []
    for kind, table, owner in (
        ("customer", CustomerProfile, CustomerProfile.salesperson_id),
        ("supplier", SupplierProfile, SupplierProfile.buyer_id),
    ):
        if not principal.grants.get(kind + ".edit"):
            continue
        criteria = scope_filters(principal, kind + ".edit", table.company_id, owner_employee=owner)
        rows = db.execute(
            select(table.id, table.version_no, owner)
            .join(Employee, Employee.id == owner)
            .where(
                *criteria,
                table.is_deleted.is_(False),
                Employee.company_id == principal.user.company_id,
                Employee.id == employee if employee else Employee.is_active.is_(False),
            )
        )
        result.extend(
            {"kind": kind, "id": identifier, "version_no": version, "employee_id": person}
            for identifier, version, person in rows
        )
    return result


def require_recipient(db: Session, employee: Employee, kind: str) -> None:
    """The recipient must be entitled to read their own assigned records.

    The caller already checked company, employee and department eligibility.
    No session is minted and the recipient must still authenticate normally.
    """
    company = employee.company_id
    user = db.scalar(
        select(User)
        .where(User.company_id == company, User.employee_id == employee.id)
        .with_for_update()
    )
    now = datetime.now(UTC)
    if user is None or not available(db, user, now):
        raise ApiError(ErrorCode.FORBIDDEN)
    permission: UUID | None = db.scalar(
        select(Role.id)
        .join(UserRole, UserRole.role_id == Role.id)
        .join(RolePermission, RolePermission.role_id == Role.id)
        .join(Permission, Permission.id == RolePermission.permission_id)
        .where(
            Role.company_id == company,
            UserRole.company_id == company,
            UserRole.user_id == user.id,
            Role.is_active.is_(True),
            Role.is_deleted.is_(False),
            UserRole.revoked_at.is_(None),
            UserRole.valid_from <= now,
            or_(UserRole.valid_until.is_(None), UserRole.valid_until > now),
            Permission.code == kind + ".view",
            Permission.is_active.is_(True),
            or_(
                literal(user.mfa_enabled),
                (Role.requires_mfa.is_(False) & (Permission.sensitivity_level == "standard")),
            ),
        )
        .limit(1)
    )
    if permission is None:
        raise ApiError(ErrorCode.FORBIDDEN)


@router.post("/handover", operation_id="transferOrganizationResponsibility")
def transfer(payload: Transfer, db: DB, request: Request, key: Idempotency) -> Response:
    principal = locked_principal(request, db, HANDOVER)
    code = payload.kind + ".edit"
    principal.require(code)

    def work(tx: Session, actor: Actor) -> Success:
        try:
            target = eligible(tx, actor.company_id, payload.employee_id)
        except ValueError:
            raise FinalFailure(ErrorCode.VALIDATION_ERROR) from None
        if not payload.reason.strip() or not payload.reason.strip().isprintable():
            raise FinalFailure(ErrorCode.VALIDATION_ERROR)
        if target.id == actor.employee_id:
            raise ApiError(ErrorCode.FORBIDDEN)
        if not tx.scalar(
            select(Employee.id).where(
                Employee.id == target.id,
                *scope_filters(principal, code, Employee.company_id, owner_employee=Employee.id),
            )
        ):
            raise ApiError(ErrorCode.FORBIDDEN)
        require_recipient(tx, target, payload.kind)
        profile: CustomerProfile | SupplierProfile | None
        if payload.kind == "customer":
            profile = tx.scalar(
                select(CustomerProfile)
                .where(
                    CustomerProfile.id == payload.id,
                    CustomerProfile.is_deleted.is_(False),
                    *scope_filters(
                        principal,
                        code,
                        CustomerProfile.company_id,
                        owner_employee=CustomerProfile.salesperson_id,
                    ),
                )
                .with_for_update()
            )
        else:
            profile = tx.scalar(
                select(SupplierProfile)
                .where(
                    SupplierProfile.id == payload.id,
                    SupplierProfile.is_deleted.is_(False),
                    *scope_filters(
                        principal,
                        code,
                        SupplierProfile.company_id,
                        owner_employee=SupplierProfile.buyer_id,
                    ),
                )
                .with_for_update()
            )
        if profile is None:
            raise ApiError(ErrorCode.NOT_FOUND)
        if profile.version_no != payload.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        if isinstance(profile, CustomerProfile):
            old = profile.salesperson_id
            profile.salesperson_id = target.id
        else:
            old = profile.buyer_id
            profile.buyer_id = target.id
        if old == target.id:
            raise FinalFailure(ErrorCode.CONFLICT)
        profile.version_no += 1
        profile.updated_by = actor.user_id
        audit(
            tx,
            request,
            actor,
            payload.kind,
            profile.id,
            "transferred",
            metadata={
                "employee_id": old,
                "related_id": target.id,
                "handover_reason": payload.reason.strip(),
            },
            reason="RESPONSIBILITY_HANDOVER",
        )
        return Success(payload.kind, profile.id)

    return execute(
        db,
        request,
        "transfer",
        "organization",
        PATH + "/handover",
        payload.model_dump(mode="json"),
        work,
        payload.id,
    )


HEADERS = {
    "department": ("code", "name", "parent_code"),
    "employee": ("employee_no", "name", "department_code", "mobile", "email", "is_salesperson"),
}


@router.get("/template", operation_id="organizationTemplate")
def template(
    kind: Literal["employee", "department"], format: Literal["csv", "xlsx"], principal: Current
) -> Response:
    principal.require(MANAGE, company=True)
    if format == "csv":
        return Response(
            (",".join(HEADERS[kind]) + "\r\n").encode("utf-8-sig"), media_type="text/csv"
        )
    workbook = Workbook(write_only=True)
    workbook.create_sheet(kind).append(HEADERS[kind])
    stream = BytesIO()
    workbook.save(stream)
    return Response(
        stream.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


class OrganizationImport(BaseModel):
    kind: Literal["employee", "department"]
    format: Literal["csv", "xlsx"]
    content: str = Field(max_length=2_800_000)


@router.post("/import", operation_id="importOrganization")
def import_records(
    payload: OrganizationImport, db: DB, request: Request, key: Idempotency
) -> Response:
    locked_principal(request, db, MANAGE)
    columns = HEADERS[payload.kind]
    try:
        data = b64decode(payload.content, validate=True)
        rows = (
            values_from_csv(data, max_rows=500)
            if payload.format == "csv"
            else values_from_xlsx(
                data, max_rows=500, max_columns=len(columns), reject_external_parts=True
            )
        )
        if (
            len(rows) < 2
            or rows[0][1] != columns
            or any(row[2] or len(row[1]) > len(columns) for row in rows)
        ):
            raise ValueError
    except (ValueError, BadZipFile, KeyError, RuntimeError, OSError):
        raise ApiError(ErrorCode.VALIDATION_ERROR) from None

    def work(tx: Session, actor: Actor) -> Success:
        lock_company(tx, actor.company_id)
        departments = {
            d.code: d.id
            for d in tx.scalars(select(Department).where(Department.company_id == actor.company_id))
        }
        last = actor.company_id
        try:
            for _, cells, _ in rows[1:]:
                if any(value is not None and not isinstance(value, str) for value in cells):
                    raise ValueError
                values = [str(value or "").strip() for value in cells] + [""] * (
                    len(columns) - len(cells)
                )
                code, name, dept = values[:3]
                if payload.kind == "department":
                    last = save(
                        tx,
                        actor,
                        request,
                        DepartmentInput(
                            code=code,
                            name=name,
                            parent_id=departments[dept.upper()] if dept else None,
                        ),
                    )
                    departments[code.upper()] = last
                else:
                    if values[5] not in ("", "0", "1"):
                        raise ValueError
                    last = save(
                        tx,
                        actor,
                        request,
                        EmployeeInput(
                            employee_no=code,
                            name=name,
                            department_id=departments[dept.upper()],
                            mobile=values[3] or None,
                            email=values[4] or None,
                            is_salesperson=values[5] == "1",
                        ),
                    )
        except (KeyError, ValueError):
            raise FinalFailure(ErrorCode.VALIDATION_ERROR) from None
        except IntegrityError:
            raise FinalFailure(ErrorCode.CONFLICT) from None
        return Success("organization", last)

    return execute(
        db,
        request,
        "import",
        "organization",
        PATH + "/import",
        {"kind": payload.kind, "format": payload.format, "file_sha256": sha256(data).hexdigest()},
        work,
    )
