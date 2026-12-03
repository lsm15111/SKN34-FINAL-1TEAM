import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.shared.ids import uuid7


class Chat(Base):
    """대화방 하나. 고객 한 명이 여러 개 가질 수 있다.

    rev: 저장할 때마다 1씩 오르는 번호표. 질문을 시작할 때 본 번호와 저장할 때 번호가 다르면
    다른 질문이 먼저 저장된 것이라 늦은 쪽은 쓰지 않는다(409). 기한 잠금 대신 쓴다.
    """

    __tablename__ = "chats"
    __table_args__ = (
        CheckConstraint("rev >= 1", name="rev"),
        CheckConstraint("cardinality(memo) <= 8", name="memo"),
        CheckConstraint(
            "waiting is null or waiting in ('orchestrator', 'trade', 'quote_explanation', 'schedule')",
            name="waiting",
        ),
        # 공사별 대화 목록(0034, B5 부탁): 같은 사람 · 같은 공사를 최근 순으로 거꾸로 읽는다
        Index("ix_chats_user_project", "user_id", "project_id", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # v3 (0034): AI 대화를 공사에 묶는다(없으면 공사 밖 가이드 대화). 공사가 지워지면 대화도 지운다
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE")
    )
    rev: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    waiting: Mapped[str | None] = mapped_column(String(30))  # 고객 답을 기다리는 담당
    # v3 (0045): 고객 말로 확인한 사정 메모. 지난 대화가 잘려도 남는다
    memo: Mapped[list[str]] = mapped_column(ARRAY(String(80)), default=list, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChatMessage(Base):
    """주고받은 말 한 줄. 한 번 저장할 때 고객 질문 · 답 두 줄이 같은 turn으로 쌓인다.

    관문 결과(라벨 · 신뢰도 · 출처)는 고객 질문 줄에만 남긴다. 의도 분류 재평가 재료.
    신뢰도는 분류기가 잰 값만 적고, 문맥 해석(context)처럼 재지 않은 길은 비운다.
    알림 줄(notice_kind)은 답 줄 하나만 제 turn으로 쌓인다(chat.service.add_notice).
    """

    __tablename__ = "chat_messages"
    __table_args__ = (
        # 같은 턴을 두 번 저장하지 않는다
        UniqueConstraint("chat_id", "turn", "role", name="uq_chat_messages_chat_turn_role"),
        CheckConstraint("turn >= 1", name="turn"),
        CheckConstraint("role in ('user', 'assistant')", name="role"),
        CheckConstraint(
            "intent_label is null or intent_label in"
            " ('orchestrator', 'trade', 'quote_explanation', 'schedule', 'out_of_scope')",
            name="intent_label",
        ),
        CheckConstraint(
            "intent_confidence is null or intent_confidence between 0 and 1",
            name="intent_confidence",
        ),
        CheckConstraint(
            "intent_source is null or intent_source in ('rule', 'model', 'jev', 'button', 'context')",
            name="intent_source",
        ),
        CheckConstraint(
            "notice_kind is null or (role = 'assistant' and notice_kind ~ '^[a-z_]+$')",
            name="notice_kind",
        ),
        # 바로 가기는 앱 안 경로만('//' 다른 사이트 주소 막기), 단추 글과 함께
        CheckConstraint("link is null or link ~ '^/[^/]'", name="link"),
        CheckConstraint("(link is null) = (action_label is null)", name="link_label"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    chat_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    turn: Mapped[int] = mapped_column(Integer)  # 저장할 때의 rev. 오래된 것부터 정렬하는 기준
    role: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text)
    intent_label: Mapped[str | None] = mapped_column(String(30))
    intent_confidence: Mapped[float | None] = mapped_column(Float)
    intent_source: Mapped[str | None] = mapped_column(String(10))
    # v3 (0047): 주요 일 알림 줄(notify.catalog.CHAT_KINDS). 글 · 단추는 코드가 정한 것만
    notice_kind: Mapped[str | None] = mapped_column(String(30))
    link: Mapped[str | None] = mapped_column(String(300))
    action_label: Mapped[str | None] = mapped_column(String(30))
    follow_prompt: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
