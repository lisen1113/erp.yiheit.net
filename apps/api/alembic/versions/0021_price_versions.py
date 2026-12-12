"""Add company SKU price lists and price versions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0021_price_versions"
down_revision = "0020_product_sku_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.add_column(
        "customer_profile",
        sa.Column("is_channel_customer", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "price_list",
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.Column("version_no", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["company.id"],
            name=op.f("fk_price_list_company_id_company"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_list")),
        sa.UniqueConstraint("company_id", "code", name=op.f("uq_price_list_company_id_code")),
        sa.UniqueConstraint("company_id", "id", name=op.f("uq_price_list_company_id_id")),
    )
    op.create_table(
        "price_version",
        sa.Column("price_list_id", sa.Uuid(), nullable=False),
        sa.Column("sku_id", sa.Uuid(), nullable=False),
        sa.Column("price_type", sa.String(length=16), nullable=False),
        sa.Column(
            "applicability_scope", sa.String(length=16), server_default="COMPANY", nullable=False
        ),
        sa.Column("price_version", sa.Integer(), nullable=False),
        sa.Column("currency_code", sa.String(length=3), server_default="CNY", nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("expiry_date", sa.Date(), nullable=True),
        sa.Column("unit_price_excl_tax", sa.Numeric(precision=18, scale=2), nullable=True),
        sa.Column("tax_rate", sa.Numeric(precision=7, scale=4), nullable=True),
        sa.Column("approval_status", sa.String(length=16), server_default="DRAFT", nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("price_source", sa.String(length=32), nullable=False),
        sa.Column("historical", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("historical_reason", sa.String(length=500), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.Column("version_no", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.CheckConstraint(
            "(approval_status = 'DRAFT' AND approved_by IS NULL AND approved_at IS NULL) OR "
            "(approval_status = 'PUBLISHED' AND approved_by IS NOT NULL "
            "AND approved_at IS NOT NULL)",
            name=op.f("ck_price_version_approval_state"),
        ),
        sa.CheckConstraint(
            "applicability_scope = 'COMPANY'", name=op.f("ck_price_version_company_scope")
        ),
        sa.CheckConstraint("currency_code = 'CNY'", name=op.f("ck_price_version_cny_only")),
        sa.CheckConstraint(
            "price_type = 'MIN_FLOOR' OR unit_price_excl_tax IS NOT NULL",
            name=op.f("ck_price_version_required_amount"),
        ),
        sa.CheckConstraint(
            "price_type IN ('GUIDE_RETAIL', 'CHANNEL', 'MIN_FLOOR')",
            name=op.f("ck_price_version_price_type"),
        ),
        sa.CheckConstraint(
            "unit_price_excl_tax >= 0 OR "
            "(price_type = 'MIN_FLOOR' AND unit_price_excl_tax IS NULL)",
            name=op.f("ck_price_version_price_amount"),
        ),
        sa.CheckConstraint(
            "NOT historical OR (expiry_date IS NOT NULL AND historical_reason IS NOT NULL)",
            name=op.f("ck_price_version_historical_evidence"),
        ),
        sa.CheckConstraint(
            "expiry_date IS NULL OR expiry_date >= effective_date",
            name=op.f("ck_price_version_valid_dates"),
        ),
        sa.CheckConstraint(
            "price_version > 0", name=op.f("ck_price_version_positive_price_version")
        ),
        sa.CheckConstraint("tax_rate BETWEEN 0 AND 1", name=op.f("ck_price_version_tax_rate")),
        sa.ForeignKeyConstraint(
            ["company_id", "price_list_id"],
            ["price_list.company_id", "price_list.id"],
            name=op.f("fk_price_version_company_id_price_list"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "sku_id"],
            ["product_sku.company_id", "product_sku.id"],
            name=op.f("fk_price_version_company_id_product_sku"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["company.id"],
            name=op.f("fk_price_version_company_id_company"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_version")),
        sa.UniqueConstraint(
            "company_id",
            "sku_id",
            "price_type",
            "applicability_scope",
            "price_version",
            name=op.f(
                "uq_price_version_company_id_sku_id_price_type_applicability_scope_price_version"
            ),
        ),
    )
    op.create_index(op.f("ix_price_list_company_id"), "price_list", ["company_id"], unique=False)
    op.create_index(op.f("ix_price_list_created_at"), "price_list", ["created_at"], unique=False)
    op.create_index(
        op.f("ix_price_version_company_id"), "price_version", ["company_id"], unique=False
    )
    op.create_index(
        op.f("ix_price_version_created_at"), "price_version", ["created_at"], unique=False
    )
    op.create_index(op.f("ix_price_version_sku_id"), "price_version", ["sku_id"], unique=False)
    op.execute("""
        ALTER TABLE price_version ADD CONSTRAINT excl_price_version_effective_period
        EXCLUDE USING gist (
            company_id WITH =, sku_id WITH =, price_type WITH =, applicability_scope WITH =,
            daterange(effective_date, expiry_date, '[]') WITH &&
        ) WHERE (approval_status = 'PUBLISHED')
    """)

    op.create_table(
        "price_snapshot",
        sa.Column("sku_id", sa.Uuid(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decision", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id", "sku_id"],
            ["product_sku.company_id", "product_sku.id"],
            name=op.f("fk_price_snapshot_company_id_product_sku"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["company.id"],
            name=op.f("fk_price_snapshot_company_id_company"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_snapshot")),
    )
    op.create_table(
        "product_owner_assignment",
        sa.Column("sku_id", sa.Uuid(), nullable=False),
        sa.Column("product_owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.Column("version_no", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name=op.f("ck_product_owner_assignment_dates"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "sku_id"],
            ["product_sku.company_id", "product_sku.id"],
            name=op.f("fk_product_owner_assignment_company_id_product_sku"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["company.id"],
            name=op.f("fk_product_owner_assignment_company_id_company"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_product_owner_assignment")),
    )
    op.create_index(
        op.f("ix_price_snapshot_company_id"), "price_snapshot", ["company_id"], unique=False
    )
    op.create_index(op.f("ix_price_snapshot_sku_id"), "price_snapshot", ["sku_id"], unique=False)
    op.create_index(
        op.f("ix_product_owner_assignment_company_id"),
        "product_owner_assignment",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_product_owner_assignment_created_at"),
        "product_owner_assignment",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_product_owner_assignment_sku_id"),
        "product_owner_assignment",
        ["sku_id"],
        unique=False,
    )
    op.execute("""
        CREATE FUNCTION protect_published_price_version()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'UPDATE'
                AND (to_jsonb(OLD) - ARRAY['expiry_date', 'updated_by', 'updated_at', 'version_no'])
                    = (to_jsonb(NEW)
                       - ARRAY['expiry_date', 'updated_by', 'updated_at', 'version_no'])
                AND NEW.expiry_date IS NOT NULL
                AND NEW.expiry_date >= (now() AT TIME ZONE 'Asia/Shanghai')::date - 1
                AND (OLD.expiry_date IS NULL OR NEW.expiry_date < OLD.expiry_date)
                AND NOT OLD.historical
            THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'Published price version is immutable' USING ERRCODE = '23514';
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER protect_published_price BEFORE UPDATE OR DELETE ON price_version
        FOR EACH ROW WHEN (OLD.approval_status = 'PUBLISHED')
        EXECUTE FUNCTION protect_published_price_version();
    """)
    op.execute("""
        CREATE FUNCTION reject_price_snapshot_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Price snapshots are immutable' USING ERRCODE = '23514';
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER protect_price_snapshot BEFORE UPDATE OR DELETE ON price_snapshot
        FOR EACH ROW EXECUTE FUNCTION reject_price_snapshot_mutation()
    """)


def downgrade() -> None:
    op.execute(
        "LOCK TABLE price_version, price_list, price_snapshot, product_owner_assignment "
        "IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM price_version) OR EXISTS (SELECT FROM price_list)
              OR EXISTS (SELECT FROM price_snapshot)
              OR EXISTS (SELECT FROM product_owner_assignment) THEN
                RAISE EXCEPTION 'Price history exists. Downgrade would delete data.';
            END IF;
        END $$;
    """)
    op.drop_table("price_snapshot")
    op.execute("DROP FUNCTION reject_price_snapshot_mutation()")
    op.drop_table("product_owner_assignment")
    op.drop_table("price_version")
    op.execute("DROP FUNCTION protect_published_price_version()")
    op.drop_table("price_list")
    op.drop_column("customer_profile", "is_channel_customer")
