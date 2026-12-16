"""Organization and controlled department scope."""

from alembic import op

revision = "0022_organization"
down_revision = "0021_price_versions"


def upgrade() -> None:
    for table, fields in (
        (
            "department",
            """
            code varchar(32) NOT NULL, name varchar(100) NOT NULL,
            parent_id uuid, manager_id uuid, pending_assignment boolean NOT NULL DEFAULT false,
            CONSTRAINT uq_department_company_id_id UNIQUE(company_id,id),
            CONSTRAINT uq_department_company_id_code UNIQUE(company_id,code),
            CONSTRAINT fk_department_parent FOREIGN KEY(company_id,parent_id)
                REFERENCES department(company_id,id)
        """,
        ),
        (
            "department_grant",
            """
            department_id uuid NOT NULL, user_id uuid NOT NULL, permission varchar(80) NOT NULL,
            CONSTRAINT uq_department_grant_company_id_user_id_department_id_permission
            UNIQUE(company_id,user_id,department_id,permission),
            CONSTRAINT fk_dg_department FOREIGN KEY(company_id,department_id)
                REFERENCES department(company_id,id),
            CONSTRAINT fk_dg_user FOREIGN KEY(company_id,user_id) REFERENCES app_user(company_id,id)
        """,
        ),
    ):
        op.execute(f"""CREATE TABLE {table} (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            company_id uuid NOT NULL REFERENCES company(id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            created_by uuid NOT NULL, updated_by uuid NOT NULL,
            version_no integer NOT NULL DEFAULT 1,
            is_active boolean NOT NULL DEFAULT true, {fields})""")
        for column in ("company_id", "created_at"):
            op.create_index(f"ix_{table}_{column}", table, [column])
    op.create_index("ix_department_is_active", "department", ["is_active"])
    op.execute("""ALTER TABLE department ADD CONSTRAINT fk_department_manager
        FOREIGN KEY(company_id,manager_id) REFERENCES employee(company_id,id)""")
    op.execute("""INSERT INTO department
        (company_id,code,name,pending_assignment,created_by,updated_by)
        SELECT DISTINCT ON(company_id) company_id,'UNASSIGNED','待分配',true,created_by,created_by
        FROM employee ORDER BY company_id,id""")
    op.execute("""ALTER TABLE employee ADD COLUMN department_id uuid,
        ADD COLUMN is_salesperson boolean NOT NULL DEFAULT false""")
    op.execute("""UPDATE employee e SET department_id=d.id FROM department d
        WHERE e.company_id=d.company_id AND d.pending_assignment""")
    op.execute("""ALTER TABLE employee ALTER COLUMN department_id SET NOT NULL,
        ADD CONSTRAINT fk_employee_department FOREIGN KEY(company_id,department_id)
        REFERENCES department(company_id,id)""")
    op.create_index("ix_employee_is_salesperson", "employee", ["is_salesperson"])
    op.execute("""INSERT INTO permission(code,module,action,description,sensitivity_level)
        SELECT 'organization.' || action,'organization',action,action,'high'
        FROM unnest(ARRAY['manage','subtree','handover']) AS actions(action)
        ON CONFLICT(code) DO NOTHING""")

    # Same system-template provenance as 0017. Do not elevate custom or
    # restricted administrators, even if the role name matches.
    op.execute("""INSERT INTO role_permission (role_id, permission_id, granted_by)
        SELECT r.id, p.id, r.created_by
        FROM role r JOIN app_user creator ON creator.id=r.created_by
            AND creator.company_id=r.company_id
        CROSS JOIN permission p
        WHERE r.is_system AND r.code='SYSTEM_ADMIN' AND NOT r.is_deleted
          AND r.is_active AND r.requires_mfa AND r.data_scope='company'
          AND p.code IN ('organization.manage','organization.subtree','organization.handover')
          AND (SELECT count(*) FROM role_permission rp JOIN permission existing
               ON existing.id=rp.permission_id WHERE rp.role_id=r.id AND existing.is_active
               AND existing.code IN ('system.user.manage','system.role.manage'))=2
        ON CONFLICT DO NOTHING""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM department WHERE NOT pending_assignment)
           OR EXISTS (SELECT FROM department_grant)
           OR EXISTS (SELECT FROM employee WHERE is_salesperson)
           OR EXISTS (SELECT FROM role_permission r JOIN permission p ON p.id=r.permission_id
                      WHERE p.code IN ('organization.manage','organization.subtree',
                                       'organization.handover'))
        THEN RAISE EXCEPTION 'Organization data prevents downgrade'; END IF;
    END $$""")
    op.execute("""DELETE FROM permission WHERE code IN
        ('organization.manage','organization.subtree','organization.handover')""")
    op.drop_table("department_grant")
    op.drop_constraint("fk_employee_department", "employee", type_="foreignkey")
    op.drop_column("employee", "department_id")
    op.drop_column("employee", "is_salesperson")
    op.drop_table("department")
