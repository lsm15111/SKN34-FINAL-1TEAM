"""화면 알림. 다른 기능 service는 add()만 부르고 commit은 부르는 쪽이 한다.
v3: commit 뒤에 push_unread()로 안 읽은 수를 실시간 줄기에 보낸다. kind · link 목록은 notify/catalog.py.
고객이 할 일이 생기는 주요 일(catalog.CHAT_KINDS)은 그 공사 AI 대화에도 한 줄 남긴다(chat.service.add_notice)."""

import logging
import uuid

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat import service as chat_service
from app.notify import catalog
from app.notify.models import Notification
from app.notify.schemas import NotificationOut, NotificationPage
from app.realtime import service as realtime
from app.shared.clock import now_utc
from app.shared.errors import AppError

log = logging.getLogger(__name__)

PAGE = 50
# commit 뒤 push_unread가 보낼 AI 대화 알림 신호 (user_id, chat_id, project_id, kind)
AI_NOTICES = "ai_notices"


async def add(
    s: AsyncSession,
    *,
    user_id: uuid.UUID,
    kind: str,
    body: str,
    link: str,
    dedup_key: str,
    project_id: uuid.UUID | None = None,
) -> bool:
    """알림 한 줄을 쓴다. 같은 (user, dedup_key)가 이미 있으면 아무것도 하지 않는다.
    새로 썼고 공사 알림이 CHAT_KINDS면 그 공사 AI 대화에도 한 줄 남긴다(같은 트랜잭션).
    돌려주는 값: 새로 썼는지 (기한 일 처리 함수가 두 번째 실행을 알아보는 데 쓴다)."""
    res = await s.execute(
        insert(Notification)
        .values(
            user_id=user_id,
            kind=kind,
            project_id=project_id,
            body=body[:200],
            link=link,
            dedup_key=dedup_key,
        )
        .on_conflict_do_nothing(constraint="uq_notifications_user_dedup")
        .returning(Notification.id)
    )
    new = res.scalar_one_or_none() is not None
    if new and project_id is not None:
        await _chat_notice(s, user_id, project_id, kind, body, link)
    return new


async def _chat_notice(
    s: AsyncSession, user_id: uuid.UUID, project_id: uuid.UUID, kind: str, body: str, link: str
) -> None:
    """AI 대화 알림 줄. 실패해도 알림 · 본래 일은 그대로 저장되게 savepoint 안에서 쓴다."""
    line = catalog.chat_line(kind, body, link)
    if line is None:
        return
    await s.flush()  # 본래 일의 쓰기 오류는 savepoint 밖에서 그대로 올라가게
    try:
        async with s.begin_nested():
            chat_id = await chat_service.add_notice(
                s,
                user_id=user_id,
                project_id=project_id,
                kind=kind,
                text=line.text,
                link=line.link,
                action_label=line.action,
                follow_prompt=line.follow,
            )
    except SQLAlchemyError as exc:
        log.warning("AI 대화 알림 실패: %s", type(exc).__name__)
        return
    if chat_id is not None:
        s.info.setdefault(AI_NOTICES, []).append((user_id, chat_id, project_id, kind))


async def push_unread(s: AsyncSession, user_ids: list[uuid.UUID | None]) -> None:
    """commit 뒤에 부른다: 사람마다 안 읽은 알림 수를 실시간 줄기(notif {unread})로 보낸다.
    그 사람 AI 대화에 남긴 알림 줄이 있으면 ai_notice {chat_id, project_id, kind}도 보낸다."""
    who = {u for u in user_ids if u is not None}
    pending = s.info.get(AI_NOTICES, [])
    sent = [x for x in pending if x[0] in who]
    s.info[AI_NOTICES] = [x for x in pending if x[0] not in who]
    for uid in who:
        await realtime.push([uid], "notif", {"unread": await unread_count(s, uid)})
    for uid, chat_id, project_id, kind in sent:
        data = {"chat_id": str(chat_id), "project_id": str(project_id), "kind": kind}
        await realtime.push([uid], "ai_notice", data)


async def unread_count(s: AsyncSession, user_id: uuid.UUID) -> int:
    n = await s.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
    )
    return int(n or 0)


async def page(
    s: AsyncSession, user_id: uuid.UUID, project_id: uuid.UUID | None = None
) -> NotificationPage:
    q = select(Notification).where(Notification.user_id == user_id)
    if project_id is not None:
        q = q.where(Notification.project_id == project_id)
    rows = (await s.scalars(q.order_by(Notification.created_at.desc()).limit(PAGE))).all()
    items = [
        NotificationOut(
            id=n.id,
            kind=n.kind,
            project_id=n.project_id,
            body=n.body,
            link=n.link,
            created_at=n.created_at,
            read=n.read_at is not None,
        )
        for n in rows
    ]
    return NotificationPage(items=items, unread=await unread_count(s, user_id))


async def mark_read(s: AsyncSession, user_id: uuid.UUID, nid: uuid.UUID) -> None:
    """내 알림만 읽음으로. 남의 알림이면 404."""
    res = await s.execute(
        update(Notification)
        .where(Notification.id == nid, Notification.user_id == user_id)
        .values(read_at=func.coalesce(Notification.read_at, now_utc()))
    )
    if res.rowcount != 1:
        raise AppError(404, "not_found", "알림을 찾지 못했어요.")
    await s.commit()


async def mark_all_read(s: AsyncSession, user_id: uuid.UUID) -> None:
    await s.execute(
        update(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        .values(read_at=now_utc())
    )
    await s.commit()
