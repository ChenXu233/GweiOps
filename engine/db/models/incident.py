import uuid  # noqa: F401  (保持与其它模型的导入风格一致)
from sqlalchemy import JSON, Boolean, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from engine.db.base import Base


class Incident(Base):
    """一次事故:开始写一行,收尾改写同一行。

    账本回答"哪几处被改了",事故回答"这一次到底发生了什么、结论是什么"。
    两者共用 incident_id,但不是一个东西:报告没有句柄、没有窗口、撤不了。

    status 留着 open 是有用的:事故开了没收口,说明那一场卡住了——
    早上该看到的是"卡住",不是"什么都没发生"。
    """

    __tablename__ = "incidents"
    __table_args__ = (Index("ix_incidents_tenant", "tenant", "started_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    signal_source: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    signal_title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # 这一场对应的话题(owner/repo#number)。PR 与 issue 在评论这件事上本来就是一回事,
    # 有了它,下一次评论才知道该接着哪个分支改。
    topic: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    started_at: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    finished_at: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    counts: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    steps: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # 这一轮改了哪些文件:平台从工作区算出来,{"path", "added", "removed", "status"}。
    diff: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # 这一轮本来打算做什么。一个候选都没落下时,轮次上能说清的只有它。
    intent: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # PR 与平台独立检查的证据;status=passed 且 pr.created=true 才算已核验。
    verification: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    exhausted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 告警处理前的定位与证据,以及撤销/转人工后的通知:报告的可展开部分。
    # 筛选用的三个维度:多严重、谁负责、在哪个环境。它们开事故时就定下来,
    # 之后不随结论变化 —— 不然"筛出严重的那几条"会因为收口而变。
    severity: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    owner: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    environment: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    location: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    evidence: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    notifications: Mapped[list] = mapped_column(JSON, nullable=False, default=list)


__all__ = ["Incident"]
