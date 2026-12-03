"""AI 대화에 주요 일 알림 줄 남기기

Revision ID: 0047_chat_notice
Revises: 0046_intent_source_context
Create Date: 2026-12-04

- chat_messages.notice_kind: 알림 줄이면 알림 kind(답 줄에만)
- chat_messages.link · action_label: 바로 가기 경로(앱 안 경로만)와 단추 글, 함께 있거나 함께 없어요
- chat_messages.follow_prompt: 누르면 AI에 바로 묻는 말
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0047_chat_notice"
down_revision: str | Sequence[str] | None = "0046_intent_source_context"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECKS = {
    "notice_kind": "notice_kind is null or (role = 'assistant' and notice_kind ~ '^[a-z_]+$')",
    "link": "link is null or link ~ '^/[^/]'",
    "link_label": "(link is null) = (action_label is null)",
}


def upgrade() -> None:
    op.add_column("chat_messages", sa.Column("notice_kind", sa.String(length=30), nullable=True))
    op.add_column("chat_messages", sa.Column("link", sa.String(length=300), nullable=True))
    op.add_column("chat_messages", sa.Column("action_label", sa.String(length=30), nullable=True))
    op.add_column("chat_messages", sa.Column("follow_prompt", sa.String(length=100), nullable=True))
    for name, sql in CHECKS.items():
        op.create_check_constraint(name, "chat_messages", sql)


def downgrade() -> None:
    op.execute("DELETE FROM chat_messages WHERE notice_kind IS NOT NULL")
    for name in CHECKS:
        op.drop_constraint(op.f(f"ck_chat_messages_{name}"), "chat_messages", type_="check")
    op.drop_column("chat_messages", "follow_prompt")
    op.drop_column("chat_messages", "action_label")
    op.drop_column("chat_messages", "link")
    op.drop_column("chat_messages", "notice_kind")
