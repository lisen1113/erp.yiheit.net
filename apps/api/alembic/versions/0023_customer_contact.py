"""Customer contacts belong to the existing company-scoped customer profile."""

from alembic import op

revision = "0023_customer_contact"
down_revision = "0022_organization"


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_customer_profile_company_id_id", "customer_profile", ["company_id", "id"]
    )
    op.execute("""CREATE TABLE customer_contact (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        company_id uuid NOT NULL REFERENCES company(id) ON DELETE RESTRICT,
        customer_id uuid NOT NULL,
        name varchar(100) NOT NULL, mobile varchar(32), email varchar(200),
        name_key varchar NOT NULL, mobile_key varchar, email_key varchar,
        is_primary boolean NOT NULL DEFAULT false, is_active boolean NOT NULL DEFAULT true,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        created_by uuid NOT NULL, updated_by uuid NOT NULL, version_no integer NOT NULL DEFAULT 1,
        CONSTRAINT fk_customer_contact_company_id_customer_profile
            FOREIGN KEY(company_id,customer_id)
            REFERENCES customer_profile(company_id,id) ON DELETE RESTRICT,
        CONSTRAINT ck_customer_contact_primary_active CHECK (NOT is_primary OR is_active),
        CONSTRAINT uq_contact_email UNIQUE(company_id,customer_id,name_key,email_key),
        CONSTRAINT uq_contact_mobile UNIQUE(company_id,customer_id,name_key,mobile_key)
    )""")
    for key in ("company_id", "customer_id", "created_at"):
        op.create_index("ix_customer_contact_" + key, "customer_contact", [key])
    op.execute("""CREATE UNIQUE INDEX uq_contact_primary ON customer_contact(company_id,customer_id)
        WHERE is_primary AND is_active""")


def downgrade() -> None:
    op.execute("LOCK TABLE customer_contact IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM customer_contact) THEN
        RAISE EXCEPTION 'Export and reconcile customer contacts before downgrade';
        END IF; END $$""")
    op.drop_table("customer_contact")
    op.drop_constraint("uq_customer_profile_company_id_id", "customer_profile", type_="unique")
