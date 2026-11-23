"""可追踪的管理员协作请求及租户隔离。

Revision ID: 022
Revises: 021
"""

from alembic import op

from engine.db.tenancy import POLICY_NAME, isolated_tables

revision = "022"
down_revision = "021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS admin_requests (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            goal varchar(127) NOT NULL,
            step varchar(127) NOT NULL,
            permission varchar(127) NOT NULL,
            status varchar(31) NOT NULL DEFAULT 'pending',
            payload jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_admin_requests_tenant_status "
        "ON admin_requests (tenant_id, status, created_at)"
    )
    using = isolated_tables()["admin_requests"]
    op.execute("ALTER TABLE admin_requests ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE admin_requests FORCE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY IF EXISTS {POLICY_NAME} ON admin_requests")
    op.execute(
        f"CREATE POLICY {POLICY_NAME} ON admin_requests "
        f"USING ({using}) WITH CHECK ({using})"
    )
    op.execute(
        "INSERT INTO tenancy_policy_manifest (table_name) "
        "VALUES ('admin_requests') ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute(f"DROP POLICY IF EXISTS {POLICY_NAME} ON admin_requests")
    op.execute("DROP TABLE IF EXISTS admin_requests")
    op.execute("DELETE FROM tenancy_policy_manifest WHERE table_name = 'admin_requests'")
