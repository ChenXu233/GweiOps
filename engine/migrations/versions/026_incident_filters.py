"""事故的三个筛选维度:严重度、负责人、环境

9.21 要求事故视图能按严重度、负责人、服务、环境与资源筛。后两个已经能从事
`location` 里读,前三个在事故行上根本没有 —— 这一支把它们补成独立列,而不是
从 signal 现推:事故收口之后 signal 不再变化,而"这条有多严重、归谁"是事故自己
的属性。

Revision ID: 026
Revises: 025
"""

from alembic import op

revision = "026"
down_revision = "025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 启动时的 ensure_schema 可能先补过,迁移要幂等。
    for ddl in (
        "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS severity VARCHAR(32) NOT NULL DEFAULT ''",
        "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS owner VARCHAR(255) NOT NULL DEFAULT ''",
        "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS environment VARCHAR(64) NOT NULL DEFAULT ''",
    ):
        op.execute(ddl)


def downgrade() -> None:
    op.drop_column("incidents", "environment")
    op.drop_column("incidents", "owner")
    op.drop_column("incidents", "severity")
