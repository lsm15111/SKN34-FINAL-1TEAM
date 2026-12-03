"""대화 저장 · 복원 (#86 1단계). 한 턴 순서는 협약 8절.

열기(get_for) → 최근 대화(recent) → [에이전트 실행: 여기서 하지 않음] → 저장(save_turn).
동시 요청은 기한 잠금 대신 번호표(rev)로 막는다: 시작할 때 본 rev와 저장할 때 rev가 다르면 409.
"""

import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import date
from urllib.parse import parse_qs, urlsplit

from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.schemas import HISTORY_LIMIT, Intent, IntentLabel, Turn
from app.agent.v3.check import mask
from app.agent.v3.schemas import Button
from app.chat import repository
from app.chat.models import Chat
from app.chat.schemas import (
    AiAnswer,
    AiFaqOut,
    AiMessageOut,
    AiSource,
    AiThreadDetailOut,
    AiThreadOut,
    AiTurnIn,
    AiTurnOut,
    section_out,
)
from app.shared.errors import AppError, app_error

NOT_FOUND = "대화를 찾을 수 없어요."
CONFLICT = "다른 질문이 먼저 저장됐어요. 다시 물어봐 주세요."


async def create(s: AsyncSession, user_id: uuid.UUID) -> uuid.UUID:
    """새 대화방. 만든 대화 id를 돌려준다."""
    chat = await repository.insert_chat(s, user_id)
    await s.commit()
    return chat.id


async def get_for(s: AsyncSession, user_id: uuid.UUID, chat_id: uuid.UUID) -> Chat:
    """내 대화를 연다. 남의 대화 · 없는 대화는 똑같이 404 (있는지 없는지 알려 주지 않는다)."""
    chat = await repository.get_owned(s, user_id, chat_id)
    if chat is None:
        raise AppError(404, "not_found", NOT_FOUND)
    return chat


async def recent(s: AsyncSession, chat: Chat, limit: int = HISTORY_LIMIT) -> list[Turn]:
    """에이전트에 넘길 지난 메시지. 오래된 것부터 limit줄 (ChatState.history).

    chat은 get_for()가 돌려준 것만 넘긴다. 주인 확인을 건너뛰고 id로 남의 대화를 읽지 못하게.
    """
    rows = await repository.recent_messages(s, chat.id, limit)
    return [Turn(role=m.role, text=m.text) for m in rows]


async def save_turn(
    s: AsyncSession,
    *,
    user_id: uuid.UUID,
    chat_id: uuid.UUID,
    rev: int,
    question: str,
    answer: str,
    intent: Intent | None,
    waiting: IntentLabel | None,
) -> int:
    """한 턴을 저장하고 새 rev를 돌려준다.

    rev: get_for() 때 본 번호표. 그사이 다른 질문이 먼저 저장했으면 아무것도 쓰지 않고 409.
    순서: 번호표 확인 · 올리기(대화 행 잠금) → 질문 · 답 두 줄 → commit. 한 트랜잭션이다.
    """
    turn = await repository.bump_rev(s, user_id, chat_id, rev, waiting)
    if turn is None:
        await s.rollback()
        raise AppError(409, "conflict", CONFLICT)
    repository.add_turn(s, chat_id, turn, question, answer, intent.model_dump() if intent else None)
    await s.commit()
    return turn + 1


async def add_notice(
    s: AsyncSession,
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID,
    kind: str,
    text: str,
    link: str | None,
    action_label: str | None,
    follow_prompt: str | None,
) -> uuid.UUID | None:
    """주요 일 알림 한 줄을 그 공사의 가장 최근 AI 대화에 답 줄로 남긴다(대화가 없으면 만든다).
    부르는 쪽 트랜잭션에서 쓰고 commit은 하지 않는다. 공사 주인이 아니면 쓰지 않는다(None).
    돌려주는 값: 남긴 대화 id."""
    if not await repository.owns_project(s, user_id, project_id):
        return None
    chat = await repository.latest_chat(s, user_id, project_id)
    if chat is None:
        chat = await repository.insert_chat(s, user_id, project_id)
    await repository.add_notice(
        s,
        chat.id,
        kind=kind,
        text=text,
        link=link,
        action_label=action_label,
        follow_prompt=follow_prompt,
    )
    return chat.id


# ---- v3 AI 칸 (/ai/*). 한 턴: 짧은 세션으로 열기 · 사실 읽기 → 에이전트(세션 없음) → 새 세션으로 저장 ----
AI_PER_HOUR = 60  # 사용자별 시간당 질문 수(APP_ENV=local이면 세지 않음, v2와 같음)
FAQ_PER_MIN = 60  # 로그인 전 자주 묻는 질문: IP 해시별 분당
TOO_MANY = "AI에게 너무 많이 물었어요. 잠시 뒤에 다시 해 주세요."
WAIT_TTL = 1800  # 되물은 칸은 30분 뒤 비운다(agents.md 5절)
REPLAY_TTL = 600  # 같은 client_key는 10분 동안 처음 답을 그대로 돌려준다
TURN_LOCK = 90  # 초. 한 턴 상한(45초)의 두 배: 서버가 멈춰도 그 뒤에는 풀린다
ANSWERING = "답을 만들고 있어요. 답이 나온 뒤에 다시 물어봐 주세요."
THREAD_MESSAGES = 30
# 대화 표 CHECK(0022)에 맞춘 라벨 · 출처. v3 가이드 · 복합은 v2처럼 orchestrator로 남긴다
LABEL = {
    "guide": "orchestrator",
    "multi": "orchestrator",
    "trade": "trade",
    "quote_explanation": "quote_explanation",
    "schedule": "schedule",
    "out_of_scope": "out_of_scope",
}
SOURCE = {
    "button": "button",
    "waiting": "rule",
    "rule": "rule",
    "model": "model",
    "context": "context",
}


def mode() -> str:
    """키가 있고 LLM_LIVE=true일 때만 LLM 모드. 아니면 LLM 미사용 모드(기본)."""
    from app.config import settings

    return "llm" if settings.llm_live and settings.openai_api_key.get_secret_value() else "free"


def _key(*parts: str) -> str:
    return "ai:" + hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


async def _get_json(key: str) -> dict | None:
    from app.queue import redis

    try:
        raw = await redis.get(key)
    except RedisError:
        return None
    return json.loads(raw) if raw else None


async def _set_json(key: str, value: dict | None, ttl: int) -> None:
    from app.queue import redis

    try:
        if value is None:
            await redis.delete(key)
        else:
            await redis.set(key, json.dumps(value, ensure_ascii=False), ex=ttl)
    except RedisError:
        return  # 지워져도 되는 값(되묻기 칸 · 같은 요청 되돌림)이라 Redis가 멈춰도 답은 낸다


@asynccontextmanager
async def _one_turn(user_id: uuid.UUID, body: AiTurnIn) -> AsyncIterator[None]:
    """한 대화(새 대화면 같은 client_key)의 답은 한 번에 하나만 만든다. 이미 만들고 있으면 409.

    Redis가 멈추면 자리를 잡지 않고 답을 낸다(저장은 rev가 지킨다).
    """
    from app.queue import redis

    key = _key("turn", str(user_id), str(body.chat_id or body.client_key))
    lock = redis.lock(key, timeout=TURN_LOCK, blocking=False)
    try:
        if not await lock.acquire():
            raise app_error("in_progress", ANSWERING)
    except RedisError:
        lock = None
    try:
        yield
    finally:
        if lock is not None:
            with suppress(RedisError):
                await lock.release()


def _public(ans) -> AiAnswer:
    return AiAnswer(
        lead=ans.lead,
        sections=[section_out(x) for x in ans.sections],
        calc=ans.calc,
        cards=ans.cards,
        ask=ans.ask,
        unknown=ans.unknown,
        suggest=ans.suggest,
        failed=ans.failed,
        vendor=ans.vendor,
    )


async def ai_turn(user, body: AiTurnIn, today: date) -> AiTurnOut:
    """POST /ai/turns. 남의 대화 · 남의 프로젝트 · 다른 공사의 대화는 404, 답을 만드는 중이면 409."""
    from app.config import settings
    from app.shared import ratelimit

    if settings.app_env != "local":
        await ratelimit.hit(ratelimit.key("ai-turn", str(user.id)), AI_PER_HOUR, 3600, TOO_MANY)
    async with _one_turn(user.id, body):
        return await _answer(user, body, today)


async def _change(user, body: AiTurnIn, today: date):
    """확인 카드 단추. [적용하기]만 공사를 바꾼다(project.service, 카드를 만들 때 본 rev일 때만).
    [취소]는 아무것도 쓰지 않는다. 에이전트는 부르지 않는다."""
    from app.agent.v3 import changes
    from app.agent.v3.templates import CHANGE
    from app.db import SessionLocal
    from app.project import service as project_service
    from app.project.schemas import HomeChange

    if body.button is None or body.button.slot == changes.CANCEL:
        return changes.result([CHANGE["cancelled"]])
    if body.context.project_id is None:
        return changes.result([CHANGE["no_project"]])
    got = changes.parse(body.button.value)
    if got is None:
        return changes.result([CHANGE["bad"]])
    steps, rev = got
    try:
        change = HomeChange.model_validate(changes.fields(steps))
    except ValidationError:
        return changes.result([CHANGE["bad"]])
    try:
        async with SessionLocal() as s:
            await project_service.change_home(s, user, body.context.project_id, change, today, rev)
    except AppError as exc:
        if exc.code == "invalid":  # 까닭은 서비스가 정한 한국어 문장(입력값 없음)
            where = [] if "화면" in exc.message else [CHANGE["where"]]
            return changes.result([CHANGE["invalid"], exc.message, *where])
        if exc.code in ("stale", "locked"):
            return changes.result([CHANGE[exc.code]])
        raise
    return changes.result(changes.done_lines(steps), done=True)


async def _visit(user, body: AiTurnIn):
    """실측 요청 확인 카드 단추. [실측 요청 보내기]만 실측 요청 서비스(visit.flow.request)로 보낸다
    (카드를 만들 때 본 공사 rev일 때만, 공사 행을 잠근 뒤 확인). [취소]는 아무것도 쓰지 않는다.
    상태 다툼(409) · 날짜 오류(422)는 서비스가 정한 문장으로 답하고, 남의 것(404)은 그대로 올린다."""
    from app.agent.v3 import visits
    from app.agent.v3.templates import VISIT
    from app.db import SessionLocal
    from app.project import service as project_service
    from app.shared.clock import now_utc
    from app.visit import flow as visit_flow
    from app.visit import service as visit_service
    from app.visit.schemas import VendorSlotIn, VisitCreateIn

    if body.button is None or body.button.slot == visits.CANCEL:
        return visits.result([VISIT["cancelled"]], "cancelled")
    pid = body.context.project_id
    if pid is None:
        return visits.result([VISIT["no_project"]], "failed")
    got = visits.parse(body.button.value)
    if got is None:
        return visits.result([VISIT["bad"]], "failed")
    trade, vendor_id, day, half, rev = got
    try:
        data = VisitCreateIn(
            trade=trade,
            vendor_ids=[vendor_id],
            picks=[VendorSlotIn(vendor_id=vendor_id, day=day, half=half)],
        )
    except ValidationError:
        return visits.result([VISIT["bad"]], "failed")
    now = now_utc()
    async with SessionLocal() as s:
        try:
            await project_service.get_for(s, user, pid)
            row = await project_service.lock_for_visit(s, pid)
            await s.refresh(row, ["rev"])  # 잠근 뒤 값으로 본다
            if row.rev != rev:
                return visits.result([VISIT["stale"]], "failed")
            out = await visit_flow.request(s, user, pid, data, now)
        except AppError as exc:
            visit_service.drop_later(s)
            if exc.status not in (409, 422):
                raise
            line = VISIT["day_gone"] if exc.code == "invalid" else exc.message
            return visits.result([line], "failed")
        await visit_service.flush_later(s)
    slot = visits.slot_text(day, half, visit_service.today_of(now))
    name = out.created[0].vendor_name if out.created else ""
    return visits.result([VISIT["sent"].format(vendor=name, slot=slot), VISIT["later"]], "sent")


async def _answer(user, body: AiTurnIn, today: date) -> AiTurnOut:
    from app.agent import llm
    from app.agent.v3 import changes, context, visits
    from app.agent.v3.answer import KB
    from app.agent.v3.schemas import TurnContext
    from app.agent.v3.trades import BY_CODE
    from app.agent.v3.turn import fixed_turn, run_turn
    from app.chat import tools
    from app.config import settings
    from app.db import SessionLocal
    from app.knowledge import cards
    from app.knowledge import service as knowledge

    replay_key = _key("ck", str(user.id), body.client_key)
    old = await _get_json(replay_key)
    if old is not None:
        return AiTurnOut.model_validate(old)
    rev, waiting_label = 1, None
    ai_mode = mode()
    vector_versions: list[uuid.UUID] = []
    facts = None
    history: list[Turn] = []
    memo: tuple[str, ...] = ()
    async with SessionLocal() as s:  # 짧게 열고 닫는다. 답을 만드는 동안 세션을 쥐지 않는다
        if body.chat_id is not None:
            chat = await get_for(s, user.id, body.chat_id)
            rev, waiting_label = chat.rev, chat.waiting
            # 다른 공사에 묶인 대화에는 이어 묻지 않는다(두 공사 이야기가 한 대화에 섞이지 않게)
            if body.context.project_id and chat.project_id not in (None, body.context.project_id):
                raise AppError(404, "not_found", NOT_FOUND)
            if settings.agent_context and ai_mode == "llm":
                # 질문 턴은 두 줄, 알림은 한 줄씩이라 rev가 아니라 줄 수로 창을 정한다
                n = await repository.count_messages(s, chat.id)
                history = await recent(s, chat, context.window(n))
                memo = tuple(chat.memo or ())
        if body.context.project_id is not None:
            facts = await tools.project_facts(
                s, user, body.context.project_id, today, body.context.ids
            )
        if ai_mode == "llm":
            ix, vector_versions = await knowledge.index_with_versions(s)
        else:
            ix = await knowledge.index(s)
        kb = KB(ix=ix, cards=cards.default(tuple(BY_CODE)))
    wait_key = _key("wait", str(body.chat_id)) if body.chat_id else None
    waiting = await _get_json(wait_key) if wait_key and waiting_label else None
    if waiting is None and waiting_label:
        waiting = {"route": waiting_label}
    ctx = TurnContext(
        user_id=user.id,
        chat_id=body.chat_id,
        project_id=body.context.project_id,
        view=body.context.screen,
        mode=ai_mode,  # type: ignore[arg-type]
        today=today,
    )

    async def load_vectors(question: str) -> tuple[str, ...]:
        # 임베딩을 기다리는 동안 DB 세션을 열어 두지 않는다.
        embedding = await llm.embed_query(question)
        if embedding is None:
            return ()
        try:
            async with SessionLocal() as s:
                return tuple(await knowledge.vector_rids(s, vector_versions, embedding))
        except SQLAlchemyError:
            return ()

    async def load_vendors(trade: str, sort: str = "estimate"):
        # 업체 목록 · 골라 주기 · 업체 찾기 도구가 부를 때만 짧은 세션으로 읽는다(남의 공사는 위에서 404)
        try:
            async with SessionLocal() as s:
                return await tools.vendor_facts(s, user, body.context.project_id, trade, sort)
        except SQLAlchemyError:
            return None

    async def load_visit():
        # 실측 요청 카드를 만들 때만 짧은 세션으로 읽는다(남의 공사는 위에서 404)
        try:
            async with SessionLocal() as s:
                return await tools.visit_facts(s, user, body.context.project_id, today)
        except (SQLAlchemyError, AppError):
            return None

    if body.button is not None and body.button.slot in (changes.APPLY, changes.CANCEL):
        res = fixed_turn(await _change(user, body, today), ctx, [body.button.slot], memo)
    elif body.button is not None and body.button.slot in (visits.SEND, visits.CANCEL):
        res = fixed_turn(await _visit(user, body), ctx, [body.button.slot], memo)
    else:
        res = await run_turn(
            body.text, ctx, kb=kb, facts=facts, waiting=waiting, button=body.button,
            load_vectors=load_vectors if vector_versions and ix.items else None, history=history,
            memo=memo, load_vendors=load_vendors if facts is not None else None,
            load_visit=load_visit if facts is not None else None,
        )  # fmt: skip
    ans = res.answer
    chat_id, new_rev = body.chat_id, None
    if not ans.failed:
        label = LABEL.get(ans.trace.route)
        intent = (
            {"label": label, "confidence": res.confidence, "source": SOURCE[res.source]}
            if label
            else None
        )
        # 공사 id는 위에서 project.service.get_for(세션 사용자 기준, 남의 것 404)로 확인한 것만 적는다
        pid = body.context.project_id if facts is not None else None
        async with SessionLocal() as s:
            if chat_id is None:  # 새 대화: 대화방 · 첫 턴을 한 트랜잭션으로
                chat_id = (await repository.insert_chat(s, user.id, project_id=pid)).id
            elif pid is not None:
                await repository.set_project(s, user.id, chat_id, pid)
            turn = await repository.bump_rev(
                s, user.id, chat_id, rev, "trade" if res.waiting else None
            )
            if turn is None:
                await s.rollback()
                raise AppError(409, "conflict", CONFLICT)
            repository.add_turn(s, chat_id, turn, mask(body.text), ans.plain(), intent)
            if res.brief != memo:
                await repository.set_memo(s, user.id, chat_id, list(res.brief))
            await s.commit()
        new_rev = turn + 1
        await _set_json(_key("wait", str(chat_id)), res.waiting, WAIT_TTL)
    out = AiTurnOut(
        chat_id=chat_id, rev=new_rev, mode=ctx.mode, route=ans.trace.route, answer=_public(ans)
    )
    await _set_json(replay_key, out.model_dump(mode="json"), REPLAY_TTL)
    return out


async def ai_threads(s: AsyncSession, user, project_id: uuid.UUID | None) -> list[AiThreadOut]:
    """GET /ai/threads. project_id를 주면 내 프로젝트인지 먼저 보고(남의 것 404) 그 공사 대화만 돌려준다."""
    if project_id is not None:
        from app.project import service as project_service

        await project_service.get_for(s, user, project_id)
    chats = await repository.list_chats(s, user.id, project_id=project_id)
    last = await repository.last_questions(s, [c.id for c in chats])
    return [
        AiThreadOut(chat_id=c.id, updated_at=c.updated_at, preview=last.get(c.id, "")[:40])
        for c in chats
    ]


async def ai_thread(s: AsyncSession, user, chat_id: uuid.UUID) -> AiThreadDetailOut:
    chat = await get_for(s, user.id, chat_id)
    rows = await repository.recent_messages(s, chat.id, THREAD_MESSAGES)
    return AiThreadDetailOut(
        chat_id=chat.id,
        rev=chat.rev,
        messages=[
            AiMessageOut(
                role=m.role,
                text=m.text,
                turn=m.turn,
                notice_kind=m.notice_kind,
                link=m.link,
                action_label=m.action_label,
                follow_prompt=m.follow_prompt,
                follow_button=_follow_button(m.follow_prompt, m.link),
            )
            for m in rows
        ],
    )


def _follow_button(follow: str | None, link: str | None) -> Button | None:
    """알림 줄 이어 묻기는 바로 가기 공종의 업체 목록 앱 일로 보낸다(관문 · 문맥 해석을 건너뛴다)."""
    from app.agent.v3 import apps
    from app.agent.v3.trades import BY_CODE

    trade = parse_qs(urlsplit(link or "").query).get("trade", [""])[0]
    if not follow or trade not in BY_CODE:
        return None
    return Button(route="guide", trade=trade, slot=apps.SLOT["vendors"])


async def faq(ip: str) -> list[AiFaqOut]:
    """GET /ai/faq (로그인 없음). 검증된 카드 파일만 읽는다."""
    from app.knowledge import cards
    from app.shared import ratelimit

    await ratelimit.hit(ratelimit.key("ai-faq", ip), FAQ_PER_MIN, 60, TOO_MANY)
    out = []
    for c in cards.guest_cards(cards.default()):
        out.append(
            AiFaqOut(
                id=c.id,
                question=c.keys[0],
                sentences=[x.text for x in c.answer],
                tip=c.tip.text if c.tip else "",
                sources=[AiSource(ref=x.ref, title=x.title, kind=x.kind) for x in c.sources],
                actions=c.actions,
            )
        )
    return out
