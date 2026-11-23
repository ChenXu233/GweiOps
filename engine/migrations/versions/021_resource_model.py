"""通用资源与关系;项目/仓库保留兼容回填并纳入 RLS。

Revision ID: 021
Revises: 020
"""

from alembic import op

from engine.db.tenancy import POLICY_NAME, isolated_tables

revision = "021"
down_revision = "020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS resources (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            kind varchar(63) NOT NULL,
            key varchar(255) NOT NULL,
            slug varchar(255) NOT NULL,
            name varchar(255) NOT NULL,
            attributes jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_resources_tenant_kind_key UNIQUE (tenant_id, kind, key),
            CONSTRAINT uq_resources_tenant_kind_slug UNIQUE (tenant_id, kind, slug)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS resource_relations (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            from_resource_id uuid NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
            to_resource_id uuid NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
            kind varchar(63) NOT NULL,
            attributes jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_resource_relations_edge UNIQUE (
                from_resource_id, to_resource_id, kind
            )
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_resources_tenant_kind ON resources (tenant_id, kind)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_resource_relations_to "
        "ON resource_relations (to_resource_id, kind)"
    )
    op.execute(
        """
        INSERT INTO resources (id, tenant_id, kind, key, slug, name, attributes, created_at)
        SELECT id, tenant_id,
               CASE WHEN parent_id IS NULL THEN 'project' ELSE 'repository' END,
               CASE WHEN parent_id IS NULL THEN slug ELSE source || ':' || name END,
               slug, name, COALESCE(config, '{}'::jsonb), created_at
        FROM projects
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO resource_relations (
            id, tenant_id, from_resource_id, to_resource_id, kind, attributes, created_at
        )
        SELECT md5(parent.id::text || ':' || child.id::text || ':contains')::uuid,
               child.tenant_id, parent.id, child.id, 'contains', '{}'::jsonb, child.created_at
        FROM projects child
        JOIN projects parent ON parent.id = child.parent_id
        ON CONFLICT DO NOTHING
        """
    )
    for table in ("resources", "resource_relations"):
        using = isolated_tables()[table]
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
        op.execute(f'DROP POLICY IF EXISTS {POLICY_NAME} ON "{table}"')
        op.execute(
            f'CREATE POLICY {POLICY_NAME} ON "{table}" '
            f"USING ({using}) WITH CHECK ({using})"
        )
        op.execute(
            "INSERT INTO tenancy_policy_manifest (table_name) "
            f"VALUES ('{table}') ON CONFLICT DO NOTHING"
        )


def downgrade() -> None:
    for table in ("resource_relations", "resources"):
        op.execute(f'DROP POLICY IF EXISTS {POLICY_NAME} ON "{table}"')
        op.execute(f'DROP TABLE IF EXISTS "{table}"')
        op.execute(f"DELETE FROM tenancy_policy_manifest WHERE table_name = '{table}'")
