"""议题不再必挂项目

断开一个仓库时,那条仓库行会删掉;议题与账本留着 —— 账是发生过的事。但议题的
\`project_id\` 原来是 NOT NULL,删仓库就会撞约束,断开直接 500。议题属于"哪段代码"
由仓库全名与 topic 记着,项目只是它上面的分组,允许为空。

Revision ID: 027
Revises: 026
"""

from alembic import op

revision = "027"
down_revision = "026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("issues", "project_id", nullable=True)


def downgrade() -> None:
    op.alter_column("issues", "project_id", nullable=False)
