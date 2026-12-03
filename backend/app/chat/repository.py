"""대화 표 읽기 · 쓰기. commit은 하지 않는다 (service가 한다)."""

import uuid

from sqlalchemy import exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat.models import Chat, ChatMessage
from app.project.models import Project


async def insert_chat(
    s: AsyncSession, user_id: uuid.UUID, project_id: uuid.UUID | None = None
) -> Chat:
    """project_id는 service가 세션 기준으로 본인 공사인지 확인한 값만 넘긴다."""
    chat = Chat(user_id=user_id, project_id=project_id)
    s.add(chat)
    await s.flush()  # id · rev를 바로 쓰려고 DB에 먼저 보낸다
    return chat


async def get_owned(s: AsyncSession, user_id: uuid.UUID, chat_id: uuid.UUID) -> Chat | None:
    """내 대화만 꺼낸다. 남의 것과 없는 것을 구별하지 않는다(둘 다 None)."""
    return await s.scalar(select(Chat).where(Chat.id == chat_id, Chat.user_id == user_id))


async def recent_messages(s: AsyncSession, chat_id: uuid.UUID, limit: int) -> list[ChatMessage]:
    """최근 limit줄을 오래된 것부터. 같은 턴이면 고객 질문이 답보다 먼저다."""
    rows = await s.scalars(
        select(ChatMessage)
        .where(ChatMessage.chat_id == chat_id)
        # 최근 것부터 limit줄을 자른 뒤 뒤집는다. 같은 턴 안에서는 답(assistant)이 먼저 오게 정렬
        .order_by(ChatMessage.turn.desc(), (ChatMessage.role == "assistant").desc())
        .limit(limit)
    )
    return list(reversed(rows.all()))


async def count_messages(s: AsyncSession, chat_id: uuid.UUID) -> int:
    return int(
        await s.scalar(
            select(func.count()).select_from(ChatMessage).where(ChatMessage.chat_id == chat_id)
        )
        or 0
    )


async def bump_rev(
    s: AsyncSession, user_id: uuid.UUID, chat_id: uuid.UUID, rev: int, waiting: str | None
) -> int | None:
    """번호표를 1 올리고 waiting을 덮어쓴다. 돌려주는 값: 이번 턴 번호(올리기 전 rev).

    시작할 때 본 rev 뒤로 다른 질문이 먼저 저장됐으면 아무것도 바꾸지 않고 None.
    그사이 알림 줄만 쌓였으면(알림마다 rev 1) 지금 번호로 이어 저장한다.
    대화 행을 잠그고 보므로, 두 요청이 동시에 와도 한쪽만 이 번호로 저장한다.
    """
    cur = await s.scalar(
        select(Chat.rev).where(Chat.id == chat_id, Chat.user_id == user_id).with_for_update()
    )
    if cur is None or cur < rev:
        return None
    if cur > rev:
        notices = await s.scalar(
            select(func.count())
            .select_from(ChatMessage)
            .where(
                ChatMessage.chat_id == chat_id,
                ChatMessage.turn >= rev,
                ChatMessage.notice_kind.is_not(None),
            )
        )
        if notices != cur - rev:
            return None
    await s.execute(
        update(Chat)
        .where(Chat.id == chat_id)
        .values(rev=cur + 1, waiting=waiting, updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    return cur


async def owns_project(s: AsyncSession, user_id: uuid.UUID, project_id: uuid.UUID) -> bool:
    """공사 주인인지(공사 표는 읽기만)."""
    q = exists().where(Project.id == project_id, Project.owner_id == user_id)
    return bool(await s.scalar(select(q)))


async def latest_chat(s: AsyncSession, user_id: uuid.UUID, project_id: uuid.UUID) -> Chat | None:
    return await s.scalar(
        select(Chat)
        .where(Chat.user_id == user_id, Chat.project_id == project_id)
        .order_by(Chat.updated_at.desc())
        .limit(1)
    )


async def add_notice(
    s: AsyncSession,
    chat_id: uuid.UUID,
    *,
    kind: str,
    text: str,
    link: str | None,
    action_label: str | None,
    follow_prompt: str | None,
) -> int:
    """알림 줄 하나. 번호표를 1 올리고(원자적 UPDATE) 올리기 전 번호를 이 줄의 turn으로 쓴다
    (질문 턴도 올리기 전 번호를 쓰므로 다음 질문 줄과 겹치지 않는다). 돌려주는 값: turn."""
    rev = await s.scalar(
        update(Chat)
        .where(Chat.id == chat_id)
        .values(rev=Chat.rev + 1, updated_at=func.now())
        .returning(Chat.rev)
        .execution_options(synchronize_session=False)
    )
    turn = int(rev) - 1
    s.add(
        ChatMessage(
            chat_id=chat_id,
            turn=turn,
            role="assistant",
            text=text,
            notice_kind=kind,
            link=link,
            action_label=action_label,
            follow_prompt=follow_prompt,
        )
    )
    await s.flush()
    return turn


async def set_memo(
    s: AsyncSession, user_id: uuid.UUID, chat_id: uuid.UUID, memo: list[str]
) -> None:
    """고객 사정 메모를 바꾼다. bump_rev와 같은 트랜잭션에서 부른다."""
    await s.execute(
        update(Chat).where(Chat.id == chat_id, Chat.user_id == user_id).values(memo=memo)
    )


def add_turn(
    s: AsyncSession,
    chat_id: uuid.UUID,
    turn: int,
    question: str,
    answer: str,
    intent: dict | None,
) -> None:
    """한 턴의 고객 질문 · 답 두 줄. intent: {label, confidence, source} 또는 None."""
    s.add_all(
        [
            ChatMessage(
                chat_id=chat_id,
                turn=turn,
                role="user",
                text=question,
                intent_label=intent and intent["label"],
                intent_confidence=intent and intent["confidence"],
                intent_source=intent and intent["source"],
            ),
            ChatMessage(chat_id=chat_id, turn=turn, role="assistant", text=answer),
        ]
    )


async def set_project(
    s: AsyncSession, user_id: uuid.UUID, chat_id: uuid.UUID, project_id: uuid.UUID
) -> None:
    """공사 칸이 빈 내 대화에만 공사를 적는다(이미 다른 공사에 묶인 대화는 옮기지 않는다)."""
    await s.execute(
        update(Chat)
        .where(Chat.id == chat_id, Chat.user_id == user_id, Chat.project_id.is_(None))
        .values(project_id=project_id)
    )


async def list_chats(
    s: AsyncSession, user_id: uuid.UUID, limit: int = 20, project_id: uuid.UUID | None = None
) -> list[Chat]:
    """내 대화방 최근 것부터. project_id를 주면 그 공사 대화만."""
    q = select(Chat).where(Chat.user_id == user_id)
    if project_id is not None:
        q = q.where(Chat.project_id == project_id)
    rows = await s.scalars(q.order_by(Chat.updated_at.desc()).limit(limit))
    return list(rows.all())


async def last_questions(s: AsyncSession, chat_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """대화방마다 마지막 고객 질문(미리 보기)."""
    if not chat_ids:
        return {}
    last = (
        select(ChatMessage.chat_id, func.max(ChatMessage.turn).label("turn"))
        .where(ChatMessage.chat_id.in_(chat_ids), ChatMessage.role == "user")
        .group_by(ChatMessage.chat_id)
        .subquery()
    )
    rows = await s.execute(
        select(ChatMessage.chat_id, ChatMessage.text)
        .join(last, (ChatMessage.chat_id == last.c.chat_id) & (ChatMessage.turn == last.c.turn))
        .where(ChatMessage.role == "user")
    )
    return {r.chat_id: r.text for r in rows}
