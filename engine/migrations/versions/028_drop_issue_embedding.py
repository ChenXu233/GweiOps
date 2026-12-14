"""删掉 issues.embedding:这一列从来没有被写过

它从 001 就在表上,但全仓没有一处 `Issue(... embedding=...)`,也没有一处读它。
判重需要向量时按当下算(一次批量调用),不需要为每条议题常备一列 —— 那会变成
"每条议题都付一次向量调用",而判重今天还不是主链路上必走的一步。

留着这一列的代价不是几字节:它让人以为平台已经存了语义索引,于是"为什么判重
不走数据库的近邻查询"会成为一个问题。没有那一列,答案就在代码里:向量是现算的。

`vector` 扩展本身留着不动。001 里那句 `CREATE EXTENSION` 是已经跑过的历史,而
托管 Postgres 上应用角色不一定有权限 DROP EXTENSION —— 为一个没人用的扩展让
升级失败,不值。

Revision ID: 028
Revises: 027
"""

from alembic import op

revision = "028"
down_revision = "027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE issues DROP COLUMN IF EXISTS embedding")


def downgrade() -> None:
    # 退回的是"列在、值为空"的那一版。原来的值从来没写过,没什么可恢复。
    op.execute("ALTER TABLE issues ADD COLUMN IF NOT EXISTS embedding text")
