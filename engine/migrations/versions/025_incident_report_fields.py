"""最小的事故报告:定位、证据与通知

告警处理前后有三个东西需要人能展开看:`location`(对到哪台机器/哪个服务)、
`evidence`(那份清单的事实与该目标最近的变更)、`notifications`(撤销或转人工后
通知了谁、有没有发出去)。它们不参与判定,但"有没有证据"是判断结论可不可信的依据,
所以单独成列,而不是塞进 verification。

Revision ID: 025
Revises: 024
"""

from alembic import op

revision = "025"
down_revision = "024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 启动时的 ensure_schema 可能已经补过这三列:迁移要幂等,否则升级会在
    # "列已存在"上失败,而库里其实已经是新形状了。
    for ddl in (
        "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS location JSON NOT NULL DEFAULT '{}'",
        "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS evidence JSON NOT NULL DEFAULT '[]'",
        "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS notifications JSON NOT NULL DEFAULT '[]'",
    ):
        op.execute(ddl)


def downgrade() -> None:
    op.drop_column("incidents", "notifications")
    op.drop_column("incidents", "evidence")
    op.drop_column("incidents", "location")
