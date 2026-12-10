"""SKU aliases and controlled merge history."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0020_product_sku_merge"
down_revision = "0019_product_descriptions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "product_sku",
        sa.Column("status", sa.String(length=8), server_default="ACTIVE", nullable=False),
    )
    op.add_column("product_sku", sa.Column("redirect_sku_id", sa.Uuid(), nullable=True))
    op.create_index(
        op.f("ix_product_sku_redirect_sku_id"), "product_sku", ["redirect_sku_id"], unique=False
    )
    op.create_foreign_key(
        op.f("fk_product_sku_company_id_product_sku"),
        "product_sku",
        "product_sku",
        ["company_id", "redirect_sku_id"],
        ["company_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_table(
        "product_alias",
        sa.Column("sku_id", sa.Uuid(), nullable=False),
        sa.Column("alias_type", sa.String(length=16), nullable=False),
        sa.Column("alias_text", sa.String(length=255), nullable=False),
        sa.Column("normalized_text", sa.String(length=255), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id", "sku_id"],
            ["product_sku.company_id", "product_sku.id"],
            name=op.f("fk_product_alias_company_id_product_sku"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["company.id"],
            name=op.f("fk_product_alias_company_id_company"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_product_alias")),
        sa.UniqueConstraint(
            "company_id",
            "sku_id",
            "alias_type",
            "normalized_text",
            name=op.f("uq_product_alias_company_id_sku_id_alias_type_normalized_text"),
        ),
    )
    op.create_table(
        "product_merge_record",
        sa.Column("source_sku_id", sa.Uuid(), nullable=False),
        sa.Column("target_sku_id", sa.Uuid(), nullable=False),
        sa.Column("preview_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("rejection_reason", sa.String(length=500), nullable=True),
        sa.Column("impact_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("impact_sha256", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("merged_at", sa.DateTime(timezone=True), nullable=True),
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
            "(status = 'COMMITTED') = (merged_at IS NOT NULL)",
            name=op.f("ck_product_merge_record_commit_pair"),
        ),
        sa.CheckConstraint(
            "(status IN ('APPROVED','COMMITTED')) = (approved_by IS NOT NULL)",
            name=op.f("ck_product_merge_record_approval_pair"),
        ),
        sa.CheckConstraint(
            "status IN ('SUBMITTED','APPROVED','REJECTED','COMMITTED')",
            name=op.f("ck_product_merge_record_status"),
        ),
        sa.CheckConstraint(
            "approved_by IS DISTINCT FROM created_by",
            name=op.f("ck_product_merge_record_separate_approver"),
        ),
        sa.CheckConstraint(
            "source_sku_id <> target_sku_id", name=op.f("ck_product_merge_record_distinct_skus")
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "source_sku_id"],
            ["product_sku.company_id", "product_sku.id"],
            name="fk_product_merge_record_source_sku",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "target_sku_id"],
            ["product_sku.company_id", "product_sku.id"],
            name="fk_product_merge_record_target_sku",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["company.id"],
            name=op.f("fk_product_merge_record_company_id_company"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_product_merge_record")),
        sa.UniqueConstraint(
            "company_id", "preview_id", name=op.f("uq_product_merge_record_company_id_preview_id")
        ),
    )
    op.create_index(
        op.f("ix_product_alias_company_id"), "product_alias", ["company_id"], unique=False
    )
    op.create_index(
        op.f("ix_product_alias_normalized_text"), "product_alias", ["normalized_text"], unique=False
    )
    op.create_index(
        op.f("ix_product_merge_record_company_id"),
        "product_merge_record",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_product_merge_record_created_at"),
        "product_merge_record",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_product_merge_record_source_sku_id"),
        "product_merge_record",
        ["source_sku_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_product_merge_record_target_sku_id"),
        "product_merge_record",
        ["target_sku_id"],
        unique=False,
    )

    op.create_check_constraint(
        op.f("ck_product_sku_distinct_redirect"),
        "product_sku",
        "redirect_sku_id IS NULL OR redirect_sku_id <> id",
    )
    op.create_check_constraint(
        op.f("ck_product_sku_merge_state"),
        "product_sku",
        "(status = 'ACTIVE' AND redirect_sku_id IS NULL) OR "
        "(status = 'MERGED' AND redirect_sku_id IS NOT NULL AND NOT is_active "
        "AND NOT allow_purchase AND NOT allow_sale)",
    )
    op.execute("""
        INSERT INTO permission (code, module, action, description, sensitivity_level)
        VALUES
          ('product.dedup.view', 'product', 'view', 'View SKU merge evidence', 'standard'),
          ('product.merge.submit', 'product', 'submit', 'Submit SKU merges', 'high'),
          ('product.merge.approve', 'product', 'approve', 'Review SKU merges', 'high'),
          ('product.merge.execute', 'product', 'execute', 'Commit approved SKU merges', 'high')
        ON CONFLICT (code) DO NOTHING
    """)
    op.execute("""
        CREATE FUNCTION guard_sku_redirect() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP <> 'INSERT' AND OLD.status = 'MERGED' THEN
                RAISE EXCEPTION 'Merged SKU is immutable' USING ERRCODE = '23514';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            IF NEW.status = 'MERGED' THEN
                PERFORM id FROM product_sku
                WHERE company_id = NEW.company_id AND id = NEW.redirect_sku_id
                  AND id <> NEW.id AND status = 'ACTIVE' AND is_active AND NOT is_deleted
                FOR NO KEY UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Redirect must point to an active SKU' USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER protect_sku_redirect BEFORE INSERT OR UPDATE OR DELETE ON product_sku
        FOR EACH ROW EXECUTE FUNCTION guard_sku_redirect()
    """)


def downgrade() -> None:
    op.execute(
        "LOCK TABLE product_sku, product_alias, product_merge_record IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM product_merge_record) OR EXISTS (SELECT FROM product_alias)
               OR EXISTS (SELECT FROM product_sku WHERE status = 'MERGED') THEN
                RAISE EXCEPTION 'SKU merge history exists. Downgrade would delete data.';
            END IF;
        END $$;
    """)
    op.execute("DROP TRIGGER protect_sku_redirect ON product_sku")
    op.execute("DROP FUNCTION guard_sku_redirect()")
    op.execute("""
        DELETE FROM role_permission WHERE permission_id IN (
            SELECT id FROM permission WHERE code IN
            ('product.dedup.view','product.merge.submit','product.merge.approve','product.merge.execute')
        )
    """)
    op.execute("""
        DELETE FROM permission WHERE code IN
        ('product.dedup.view','product.merge.submit','product.merge.approve','product.merge.execute')
    """)
    op.drop_table("product_merge_record")
    op.drop_table("product_alias")
    op.drop_constraint(op.f("ck_product_sku_merge_state"), "product_sku", type_="check")
    op.drop_constraint(op.f("ck_product_sku_distinct_redirect"), "product_sku", type_="check")
    op.drop_constraint(
        op.f("fk_product_sku_company_id_product_sku"), "product_sku", type_="foreignkey"
    )
    op.drop_index(op.f("ix_product_sku_redirect_sku_id"), table_name="product_sku")
    op.drop_column("product_sku", "redirect_sku_id")
    op.drop_column("product_sku", "status")
