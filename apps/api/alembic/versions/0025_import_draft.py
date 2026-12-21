"""Retain warning drafts until independently reviewed."""

import sqlalchemy as sa
from alembic import op

revision = "0025_import_draft"
down_revision = "0024_unit_tax"


def upgrade() -> None:
    op.add_column(
        "product_sku",
        sa.Column("import_draft", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_check_constraint(
        op.f("ck_product_sku_draft_inactive"), "product_sku", "NOT import_draft OR NOT is_active"
    )


def downgrade() -> None:
    op.execute("LOCK TABLE product_sku IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM product_sku WHERE import_draft)")):
        raise RuntimeError("Cannot discard pending SKU review")
    op.drop_constraint(op.f("ck_product_sku_draft_inactive"), "product_sku", type_="check")
    op.drop_column("product_sku", "import_draft")
