"""Versioned SKU description templates and append-only snapshots."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0019_product_descriptions"
down_revision = "0018_bank_account_security"
branch_labels = None
depends_on = None

TEMPLATE = "product_description_template"
SNAPSHOT = "product_description_snapshot"


def upgrade() -> None:
    op.create_table(
        TEMPLATE,
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column(
            "company_id",
            sa.Uuid(),
            sa.ForeignKey("company.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column("category_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("variants", JSONB(), nullable=False),
        sa.Column("cpu_attribute", sa.String(64)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("published_by", sa.Uuid()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("company_id", "id"),
        sa.UniqueConstraint("company_id", "category_id", "revision"),
        sa.ForeignKeyConstraint(
            ["company_id", "category_id"],
            ["product_category.company_id", "product_category.id"],
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("revision > 0 AND version_no > 0", name="positive_versions"),
    )
    op.create_table(
        SNAPSHOT,
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column(
            "company_id",
            sa.Uuid(),
            sa.ForeignKey("company.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column("sku_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("template_id", sa.Uuid(), nullable=False),
        sa.Column("template_revision", sa.Integer(), nullable=False),
        sa.Column("manufacturer_part_no", sa.String(128)),
        sa.Column("language", sa.String(2), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        sa.Column(
            "captured_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "sku_id"],
            ["product_sku.company_id", "product_sku.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "template_id"],
            ["product_description_template.company_id", "product_description_template.id"],
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("language IN ('zh', 'en')", name="language"),
        sa.CheckConstraint("kind IN ('short', 'detailed')", name="kind"),
        sa.CheckConstraint("template_revision > 0", name="template_revision"),
    )
    op.execute("""
        CREATE FUNCTION reject_description_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Published descriptions are immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER protect_description_snapshot
        BEFORE UPDATE OR DELETE ON product_description_snapshot
        FOR EACH ROW EXECUTE FUNCTION reject_description_mutation()
    """)
    op.execute("""
        CREATE TRIGGER protect_published_description_template
        BEFORE UPDATE OR DELETE ON product_description_template
        FOR EACH ROW WHEN (OLD.published_at IS NOT NULL)
        EXECUTE FUNCTION reject_description_mutation()
    """)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE product_description_template, product_description_snapshot
        IN ACCESS EXCLUSIVE MODE
    """)
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM product_description_snapshot)
               OR EXISTS (SELECT FROM product_description_template) THEN
                RAISE EXCEPTION 'Description history exists. Downgrade would delete data.';
            END IF;
        END $$;
    """)
    op.drop_table(SNAPSHOT)
    op.drop_table(TEMPLATE)
    op.execute("DROP FUNCTION reject_description_mutation()")
