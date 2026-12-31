"""T040A Retain immutable evidence via column defaults."""

import sqlalchemy as sa
from alembic import op

revision = "0034_print_catalog"
down_revision = "0033_quotation_approval"


def upgrade() -> None:
    op.execute("""ALTER TABLE print_template
ADD COLUMN template_code varchar NOT NULL DEFAULT 'SALES.QUOTATION.CUSTOMER.A4',
ADD COLUMN document_type varchar NOT NULL DEFAULT 'SALES.QUOTATION',
ADD COLUMN resource_version varchar NOT NULL DEFAULT 'quote.v1',
ADD COLUMN field_policy varchar NOT NULL DEFAULT 'customer.v1',
ADD COLUMN paper_size varchar NOT NULL DEFAULT 'A4',
ADD COLUMN orientation varchar NOT NULL DEFAULT 'portrait',
ADD COLUMN is_active boolean NOT NULL DEFAULT true,
DROP CONSTRAINT uq_print_template_company_id_language_edition,
ADD CONSTRAINT uq_template_edition UNIQUE(company_id,template_code,language,edition),
ADD CONSTRAINT ck_print_template_identity CHECK
(split_part(template_code,'.',1)||'.'||split_part(template_code,'.',2)=document_type)""")


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("""SELECT EXISTS(SELECT FROM print_template WHERE NOT is_active OR
template_code <> 'SALES.QUOTATION.CUSTOMER.A4' OR
document_type <> 'SALES.QUOTATION' OR
resource_version <> 'quote.v1' OR
field_policy <> 'customer.v1' OR
paper_size <> 'A4' OR
orientation <> 'portrait')""")
    ):
        raise RuntimeError("Cannot discard registration history")
    op.execute("""ALTER TABLE print_template DROP CONSTRAINT uq_template_edition,
DROP CONSTRAINT ck_print_template_identity,
ADD CONSTRAINT uq_print_template_company_id_language_edition UNIQUE(company_id,language,edition),
DROP COLUMN is_active,
DROP COLUMN template_code,
DROP COLUMN document_type,
DROP COLUMN resource_version,
DROP COLUMN field_policy,
DROP COLUMN paper_size,
DROP COLUMN orientation""")
