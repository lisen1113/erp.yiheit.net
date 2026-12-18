"""Company tax rate versions. Do not infer legacy tax identities."""

from alembic import op

revision = "0024_unit_tax"
down_revision = "0023_customer_contact"


def upgrade() -> None:
    op.execute("""CREATE TABLE tax_rate_version (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      company_id uuid NOT NULL REFERENCES company(id) ON DELETE RESTRICT,
      code varchar(32) NOT NULL, name varchar(100) NOT NULL,
      rate numeric(7,4) NOT NULL CHECK(rate BETWEEN 0 AND 1),
      starts date NOT NULL, ends date, status varchar(16) NOT NULL,
      approved_by uuid, approved_at timestamptz, close_by uuid, close_on date,
      close_reason varchar(200),
      reason varchar(250) NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      created_by uuid NOT NULL, updated_by uuid NOT NULL, version_no integer NOT NULL DEFAULT 1,
      CONSTRAINT uq_tax_rate_version_company_id_id UNIQUE(company_id,id),
      CHECK (ends IS NULL OR ends>=starts),
      CHECK (status IN ('DRAFT','PUBLISHED','REJECTED','CANCELLED')),
      CHECK (status <> 'PUBLISHED' OR (approved_by IS NOT NULL 
        AND approved_by<>created_by AND approved_at IS NOT NULL)),
      EXCLUDE USING gist(company_id WITH =,code WITH =,daterange(starts,ends,'[]') WITH &&)
        WHERE (status='PUBLISHED')
    )""")
    for key in ("company_id", "created_at"):
        op.create_index("ix_tax_rate_version_" + key, "tax_rate_version", [key])
    for table in ("product_category", "product_sku"):
        op.execute(f"""ALTER TABLE {table} ADD COLUMN tax_version_id uuid,
          ADD CONSTRAINT fk_{table}_company_id_tax_rate_version
          FOREIGN KEY(company_id,tax_version_id)
          REFERENCES tax_rate_version(company_id,id) ON DELETE RESTRICT""")
    op.execute("""INSERT INTO permission(code,module,action,description,sensitivity_level) VALUES
    ('tax_rate.manage','tax_rate','manage','Maintain tax rate drafts and request closure','high'),
    ('tax_rate.approve','tax_rate','approve','Finance review of tax rates','high')""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM tax_rate_version) THEN
      RAISE EXCEPTION 'Tax rate history must be retained'; END IF; END $$""")
    op.execute("DELETE FROM permission WHERE code IN ('tax_rate.manage','tax_rate.approve')")
    for table in ("product_sku", "product_category"):
        op.drop_column(table, "tax_version_id")
    op.drop_table("tax_rate_version")
