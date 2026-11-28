import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    String,
    Integer,
    BigInteger,
    Text,
    DateTime,
    ForeignKey,
    JSON,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from engine.db.base import Base

# pgvector's Vector type may not be available in all environments (e.g. SQLite for testing).
# Fall back to a plain Text column so that tests can run without pgvector installed.
try:
    from pgvector.sqlalchemy import Vector
    _vector_type = Vector(1536)
except ImportError:
    from sqlalchemy import Text as _Text
    _vector_type = _Text


class Issue(Base):
    __tablename__ = "issues"
    __table_args__ = (UniqueConstraint("project_id", "number"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # 迁移 020 给这张表加了非空的租户列并挂了隔离策略;模型缺这一列,写入就必然撞非空约束。
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    github_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id"))
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    labels: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    embedding: Mapped[list[float] | None] = mapped_column(_vector_type, nullable=True)
    status: Mapped[str] = mapped_column(String(50), default="OPEN", server_default="OPEN")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now()
    )

    project: Mapped["Project"] = relationship(back_populates="issues")
    sessions: Mapped[list["AgentSession"]] = relationship(back_populates="issue")
