"""Customer-scoped contact operations. Never synchronize partner fields."""

from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from typing import Annotated, Literal
from unicodedata import normalize
from uuid import UUID
from zipfile import BadZipFile

from fastapi import APIRouter, Request, Response
from openpyxl import Workbook  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor
from yihe_api.auth.router import DB, authenticated
from yihe_api.db.models import Company
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Operation, Success
from yihe_api.master_data.customer_models import CustomerContact as Contact
from yihe_api.master_data.customer_models import CustomerProfile
from yihe_api.master_data.customer_router import enabled, joined, scoped
from yihe_api.master_data.customer_spreadsheet import values_from_csv, values_from_xlsx
from yihe_api.master_data.router import Idempotency, dispatch
from yihe_api.products.router import audit
from yihe_api.rbac.router import Current, current_principal

router = APIRouter(prefix="/customers/{customer_id}/contacts", tags=["customer contacts"])
HEADERS = ("name", "mobile", "email", "is_primary")


class ContactInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    mobile: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=200)

    @field_validator("name", "mobile", "email", mode="before")
    @classmethod
    def clean(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        result = normalize("NFKC", value).strip()
        if not result.isprintable():
            raise ValueError("invalid contact")
        return result or None

    @field_validator("mobile")
    @classmethod
    def phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        number = "".join(c for c in value if not c.isspace() and c not in "()-‐‑–—")
        if not number.removeprefix("+").isdecimal():
            raise ValueError("invalid phone")
        return number

    @field_validator("email")
    @classmethod
    def mail(cls, value: str | None) -> str | None:
        if value and (
            value.count("@") != 1 or not all(value.split("@")) or any(c.isspace() for c in value)
        ):
            raise ValueError("invalid email")
        return value

    def keys(self) -> tuple[str, str | None, str | None]:
        return (
            " ".join(self.name.split()).casefold(),
            self.mobile,
            self.email.casefold() if self.email else None,
        )


class ContactCreate(ContactInput):
    action: Literal["create"]
    is_primary: bool = False


class ContactEdit(ContactInput):
    action: Literal["edit"]
    id: UUID
    version_no: int = Field(ge=1)


class ContactChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["disable", "enable", "primary", "unmark"]
    id: UUID
    version_no: int = Field(ge=1)
    expected_primary_id: UUID | None = None


class ContactImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["import"]
    format: Literal["csv", "xlsx"]
    content: str = Field(max_length=2800000)


class ContactView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    customer_id: UUID
    name: str
    mobile: str | None
    email: str | None
    is_primary: bool
    is_active: bool
    version_no: int
    review_ids: list[UUID] = Field(default_factory=list)


def matches(left: Contact, right: Contact) -> tuple[bool, bool]:
    same = left.name_key == right.name_key
    shared = bool(
        (left.mobile_key and left.mobile_key == right.mobile_key)
        or (left.email_key and left.email_key == right.email_key)
    )
    return same and shared, same or shared


def authorize(
    db: Session, principal: Current, customer_id: UUID, permission: str | None = None
) -> None:
    stmt = joined(principal, "view").where(CustomerProfile.id == customer_id)
    if permission:
        stmt = stmt.where(*scoped(principal, permission)).with_for_update(of=CustomerProfile)
    pair = db.execute(stmt).one_or_none()
    if not pair or not enabled(pair[0], pair[1]):
        raise ApiError(ErrorCode.NOT_FOUND)


def contacts(db: Session, company: UUID, customer: UUID) -> list[Contact]:
    return list(
        db.scalars(
            select(Contact)
            .where(Contact.company_id == company, Contact.customer_id == customer)
            .order_by(Contact.is_primary.desc(), Contact.id)
        )
    )


@router.get("", operation_id="listCustomerContacts")
def listing(customer_id: UUID, db: DB, principal: Current, response: Response) -> list[ContactView]:
    authorize(db, principal, customer_id)
    response.headers["Cache-Control"] = "private, no-store"
    rows = contacts(db, principal.user.company_id, customer_id)
    result = []
    for row in rows:
        view = ContactView.model_validate(row)
        view.review_ids = [
            other.id for other in rows if other.id != row.id and matches(row, other)[1]
        ]
        result.append(view)
    return result


@router.get("/template", operation_id="customerContactTemplate")
def template(
    customer_id: UUID, format: Literal["csv", "xlsx"], db: DB, principal: Current
) -> Response:
    authorize(db, principal, customer_id)
    if format == "csv":
        return Response((",".join(HEADERS) + "\r\n").encode("utf-8-sig"), media_type="text/csv")
    book = Workbook(write_only=True)
    book.create_sheet("contacts").append(HEADERS)
    stream = BytesIO()
    book.save(stream)
    return Response(
        stream.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def parse(data: ContactImport) -> list[ContactCreate]:
    raw = b64decode(data.content, validate=True)
    rows = (
        values_from_csv(raw, max_rows=500)
        if data.format == "csv"
        else values_from_xlsx(raw, max_rows=500, max_columns=4, reject_external_parts=True)
    )
    if len(rows) < 2 or rows[0][1] != HEADERS:
        raise ValueError
    items = []
    for _, cells, invalid in rows[1:]:
        if invalid or not 1 <= len(cells) <= 4:
            raise ValueError
        name, mobile, email, flag = list(cells) + [None] * (4 - len(cells))
        if flag not in ("", None, 0, 1, "0", "1"):
            raise ValueError
        items.append(
            ContactCreate.model_validate(
                dict(
                    action="create",
                    name=name,
                    mobile=mobile,
                    email=email,
                    is_primary=flag in (1, "1"),
                )
            )
        )
    return items


def apply_change(
    db: Session,
    actor: Actor,
    request: Request,
    customer: UUID,
    rows: list[Contact],
    item: ContactCreate | ContactEdit | ContactChange,
) -> UUID:
    primary = next((r for r in rows if r.is_primary), None)
    if isinstance(item, ContactCreate):
        if item.is_primary and primary:
            raise FinalFailure(ErrorCode.CONFLICT)
        row = Contact(
            company_id=actor.company_id,
            customer_id=customer,
            created_by=actor.user_id,
            is_primary=item.is_primary,
            is_active=True,
            version_no=1,
        )
        db.add(row)
    else:
        found = next((r for r in rows if r.id == item.id), None)
        if found is None:
            raise ApiError(ErrorCode.NOT_FOUND)
        row = found
        if row.version_no != item.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        if not row.is_active and item.action != "enable":
            raise FinalFailure(ErrorCode.CONFLICT)
        row.version_no += 1
    if isinstance(item, ContactChange):
        if item.action in ("enable", "disable"):
            if row.is_active == (item.action == "enable"):
                raise FinalFailure(ErrorCode.CONFLICT)
            row.is_active = item.action == "enable"
            row.is_primary = False
        elif item.action == "primary":
            if item.expected_primary_id != (primary.id if primary else None):
                raise FinalFailure(ErrorCode.VERSION_CONFLICT)
            if primary and primary != row:
                primary.is_primary = False
                primary.version_no += 1
                primary.updated_by = actor.user_id
                db.flush()
                audit(
                    db,
                    request,
                    actor,
                    "customer_contact",
                    primary.id,
                    "unmark",
                    metadata={"related_id": customer},
                )
            row.is_primary = True
        else:
            row.is_primary = False
    else:
        row.name, row.mobile, row.email = item.name, item.mobile, item.email
        row.name_key, row.mobile_key, row.email_key = item.keys()
        if any(other is not row and matches(row, other)[0] for other in rows):
            raise FinalFailure(ErrorCode.CUSTOMER_CONTACT_DUPLICATE)
    row.updated_by = actor.user_id
    db.flush()
    if isinstance(item, ContactCreate):
        rows.append(row)
    audit(
        db,
        request,
        actor,
        "customer_contact",
        row.id,
        item.action,
        metadata={"related_id": customer, "is_active": row.is_active},
        reason="PRIMARY" if row.is_primary else "NON_PRIMARY",
    )
    return row.id


@router.post("", operation_id="changeCustomerContact")
def mutate(
    customer_id: UUID,
    payload: Annotated[
        ContactCreate | ContactEdit | ContactChange | ContactImport, Field(discriminator="action")
    ],
    db: DB,
    request: Request,
    key: Idempotency,
) -> Response:
    user, _ = authenticated(request, db, lock=False)
    db.get(Company, user.company_id, with_for_update=True)
    principal = current_principal(request, db)
    permission = "disable" if payload.action in ("disable", "enable") else "edit"
    authorize(db, principal, customer_id, permission)

    def work(tx: Session, actor: Actor) -> Success:
        rows = contacts(tx, actor.company_id, customer_id)
        identifier = customer_id
        try:
            items = parse(payload) if isinstance(payload, ContactImport) else [payload]
            for item in items:
                identifier = apply_change(tx, actor, request, customer_id, rows, item)
        except (ValueError, BadZipFile, KeyError, OSError, RuntimeError):
            raise FinalFailure(ErrorCode.VALIDATION_ERROR) from None
        except IntegrityError:
            raise FinalFailure(ErrorCode.CONFLICT) from None
        return Success("customer_contact", identifier)

    projection: dict[str, object] = {
        "customer_id": str(customer_id),
        "content_sha256": sha256(payload.model_dump_json().encode()).hexdigest(),
    }
    return dispatch(
        db,
        request,
        Operation(
            "customer_contact." + payload.action,
            "customer_contact",
            customer_id,
            "/api/v1/customers/{customer_id}/contacts",
        ),
        projection,
        work,
    )
