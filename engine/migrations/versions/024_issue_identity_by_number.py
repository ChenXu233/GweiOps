"""议题身份改用 (仓库, 议题号)

来源列出来的议题不一定带平台侧数字 id:`sync_issues` 只能拿 0 占位,而
`(project_id, github_id)` 的唯一约束会让同一个仓库的第二条议题直接撞键 ——
接入一个已经有好几条议题的仓库必然失败。

仓库内唯一的是议题号,`_find_issue` 与接入同步也都按议题号认身份,这里把约束
对齐到同一件事。

Revision ID: 024
Revises: 023
"""

from alembic import op

revision = "024"
down_revision = "023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('ALTER TABLE "issues" DROP CONSTRAINT IF EXISTS "uq_issues_project_id"')
    op.create_unique_constraint(
        "uq_issues_project_number", "issues", ["project_id", "number"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_issues_project_number", "issues", type_="unique")
    op.create_unique_constraint(
        "uq_issues_project_id", "issues", ["project_id", "github_id"]
    )
