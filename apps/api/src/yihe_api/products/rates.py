"""Tax and unit selection. Serialize changes on the same company row as category edits."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from yihe_api.db.models import Company
from yihe_api.errors import ErrorCode
from yihe_api.idempotency.service import FinalFailure
from yihe_api.products.models import ProductUnit, TaxVersion


def today() -> date:
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def lock_company(db: Session, company: UUID) -> None:
    db.scalar(select(Company.id).where(Company.id == company).with_for_update(key_share=True))


def ensure_unit(db: Session, company: UUID, unit: UUID | None) -> None:
    if not unit or not db.scalar(
        select(ProductUnit.id)
        .where(
            ProductUnit.company_id == company,
            ProductUnit.id == unit,
            ProductUnit.is_active,
            ~ProductUnit.is_deleted,
        )
        .with_for_update(key_share=True)
    ):
        raise FinalFailure(ErrorCode.PRODUCT_UNIT_REQUIRED)


def effective(v: TaxVersion, day: date) -> bool:
    return v.status == "PUBLISHED" and v.starts <= day and (v.ends is None or day <= v.ends)


def resolve(
    db: Session,
    company: UUID,
    rate: Decimal | None,
    code: str | None,
    inherited: UUID | None = None,
) -> TaxVersion:
    day = today()
    stmt = select(TaxVersion).where(
        TaxVersion.company_id == company,
        TaxVersion.status == "PUBLISHED",
        TaxVersion.starts <= day,
        or_(TaxVersion.ends.is_(None), TaxVersion.ends >= day),
    )
    if rate is not None:
        stmt = stmt.where(TaxVersion.rate == rate)
    if code:
        stmt = stmt.where(TaxVersion.code == code)
    elif inherited:
        stmt = stmt.where(TaxVersion.id == inherited)
    rows = list(db.scalars(stmt.limit(2).execution_options(populate_existing=True)))
    if len(rows) != 1:
        raise FinalFailure(ErrorCode.TAX_RATE_UNAVAILABLE)
    return rows[0]


class Selection:
    """Read once under the company lock. Never reuse across transactions."""

    def __init__(self, db: Session, company: UUID):
        lock_company(db, company)
        self.company = company
        self.transaction = db.get_transaction()
        self.day = today()
        self.units = {
            u.id: u
            for u in db.scalars(
                select(ProductUnit)
                .where(
                    ProductUnit.company_id == company,
                    ProductUnit.is_active,
                    ~ProductUnit.is_deleted,
                )
                .execution_options(populate_existing=True)
            )
        }
        self.versions = {
            v.id: v
            for v in db.scalars(
                select(TaxVersion)
                .where(
                    TaxVersion.company_id == company,
                    TaxVersion.status == "PUBLISHED",
                    TaxVersion.starts <= self.day,
                    or_(TaxVersion.ends.is_(None), TaxVersion.ends >= self.day),
                )
                .execution_options(populate_existing=True)
            )
        }

    def pick(
        self,
        db: Session,
        company: UUID,
        unit: UUID | None,
        rate: Decimal | None,
        code: str | None,
        inherited: UUID | None,
    ) -> TaxVersion:
        if (
            db.get_transaction() is not self.transaction
            or self.company != company
            or self.day != today()
        ):
            raise FinalFailure(ErrorCode.PRODUCT_IMPORT_SNAPSHOT_STALE)
        if unit not in self.units:
            raise FinalFailure(ErrorCode.PRODUCT_UNIT_REQUIRED)
        matches = [
            v
            for v in self.versions.values()
            if (rate is None or v.rate == rate)
            and (not code or v.code == code)
            and (not inherited or v.id == inherited)
        ]
        if len(matches) != 1:
            raise FinalFailure(ErrorCode.TAX_RATE_UNAVAILABLE)
        return matches[0]
