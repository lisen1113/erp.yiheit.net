"""Capture immutable business bank details for future documents."""

import sqlalchemy as sa
from alembic import op

revision = "0018_bank_account_security"
down_revision = "0017_company_profile"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO permission (code, module, action, description, sensitivity_level)
        VALUES
          ('bank_account.key_rotation.view', 'bank_account', 'view',
           'View bank key rotation and security audit history', 'high'),
          ('bank_account.key_rotation.execute', 'bank_account', 'execute',
           'Execute bank key rotation', 'high')
        ON CONFLICT (code) DO NOTHING
    """)
    op.create_table(
        "bank_account_snapshot",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("source_bank_account_id", sa.Uuid(), nullable=False),
        sa.Column("account_name", sa.String(200), nullable=False),
        sa.Column("bank_name", sa.String(200), nullable=False),
        sa.Column("bank_branch", sa.String(200)),
        sa.Column("account_no_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("account_no_last4", sa.String(4), nullable=False),
        sa.Column("encryption_key_version", sa.String(16), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("source_version_no", sa.Integer(), nullable=False),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bank_account_snapshot")),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["company.id"],
            name=op.f("fk_bank_account_snapshot_company_id_company"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "source_bank_account_id"],
            ["company_bank_account.company_id", "company_bank_account.id"],
            name=op.f("fk_bank_account_snapshot_company_id_company_bank_account"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "currency_code = 'CNY'", name=op.f("ck_bank_account_snapshot_currency_cny")
        ),
        sa.CheckConstraint(
            "source_version_no > 0", name=op.f("ck_bank_account_snapshot_positive_source_version")
        ),
    )
    for column in ("company_id", "source_bank_account_id", "encryption_key_version"):
        op.create_index(
            op.f(f"ix_bank_account_snapshot_{column}"), "bank_account_snapshot", [column]
        )
    op.execute("""
        CREATE FUNCTION reject_bank_account_snapshot_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'UPDATE' AND NEW.encryption_key_version <> OLD.encryption_key_version
                AND (to_jsonb(NEW) - ARRAY['account_no_encrypted', 'encryption_key_version'])
                = (to_jsonb(OLD) - ARRAY['account_no_encrypted', 'encryption_key_version'])
            THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'Bank account snapshots are immutable' USING ERRCODE = '23514';
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER bank_account_snapshot_immutable
        BEFORE UPDATE OR DELETE ON bank_account_snapshot
        FOR EACH ROW EXECUTE FUNCTION reject_bank_account_snapshot_mutation()
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE bank_account_snapshot IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM bank_account_snapshot)")):
        raise RuntimeError("Cannot downgrade while bank account snapshots exist")
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM audit_log WHERE entity_type = 'bank_key_rotation')")
    ):
        raise RuntimeError("Cannot downgrade while bank key rotation history exists")
    op.execute("""
        DELETE FROM role_permission WHERE permission_id IN
          (SELECT id FROM permission WHERE code IN
            ('bank_account.key_rotation.view', 'bank_account.key_rotation.execute'))
    """)
    op.execute("""
        DELETE FROM permission WHERE code IN
          ('bank_account.key_rotation.view', 'bank_account.key_rotation.execute')
    """)
    op.drop_table("bank_account_snapshot")
    op.execute("DROP FUNCTION reject_bank_account_snapshot_mutation()")
