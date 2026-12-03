"""한 턴 (LLM 미사용 · LLM 모드 공통). agents.md 2.1 · 10.1절.

가림 · 길이 → 입구 관문 → (범위 밖 · 되묻기 · 담당 하나 · 오케스트레이터) → [LLM 모드면 글 다시 쓰기] → 출력 검사.
LLM 모드의 복합 요청은 dispatch가 조각을 함께 돌린다. 한 턴은 TURN_SECONDS까지.
DB · HTTP를 모른다: 프로젝트 사실(ProjectFacts)과 지식(KB)은 chat.service가 짧은 DB 세션으로 읽어 넘긴다.
돌려주는 waiting은 되물은 담당의 칸(다음 턴의 짧은 답을 그 담당이 받게). 저장은 chat.service가 한다.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from functools import partial

from app.agent import llm
from app.agent.schemas import FAILED_TEXT, Turn
from app.agent.v3 import (
    agent_loop,
    agent_verify,
    apps,
    changes,
    check,
    context,
    dispatch,
    hazard,
    house,
    llm_mode,
    orchestrator,
    policy,
    templates,
    visits,
)
from app.agent.v3 import gate as gate_mod
from app.agent.v3.answer import KB, T_HIGH, Part, Task, calc_box, next_card, with_whole_total
from app.agent.v3.schemas import (
    TEXT_MAX,
    AgentAnswer,
    Button,
    Choice,
    GateResult,
    ProjectFacts,
    Route,
    Trace,
    TradeCode,
    TurnContext,
    UiCard,
)
from app.agent.v3.specialists import registered
from app.agent.v3.trades import BY_CODE, trades_in
from app.config import settings

log = logging.getLogger(__name__)
TURN_SECONDS = 45  # 한 턴 마감(chat.service 잠금은 두 배)
# 범위 밖 답에서 되받을 낱말 꼴(위에서 처음 맞는 것만). 고객 글은 그대로 옮기지 않는다
OFF_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pay", re.compile(r"(할부|결제|입금|송금|계좌)")),
    ("food", re.compile(
        r"(치킨|피자|짜장면|짬뽕|탕수육|족발|보쌈|떡볶이|햄버거|야식|초밥|삼겹살)|(점심|저녁)\s*(?:뭐|메뉴)"
    )),
    ("news", re.compile(r"(날씨|미세\s*먼지|운세|야구|축구)")),
    ("play", re.compile(r"(영화|노래|게임|강아지|심심)")),
    ("money", re.compile(r"(로또|주식|코인|집값|대출|금리|적금|보험)")),
    ("move", re.compile(r"(이삿짐|이사|중고)")),
    ("goods", re.compile(
        r"(소파|러그|소품|가구\s*배치|홈\s*스타일링|프로젝터|에어컨|세탁기|건조기|냉장고|가전)"
    )),
    ("learn", re.compile(r"(학원|자격증|배[우울워])")),
)  # fmt: skip
OFF_ALIAS = {
    "심심": "말동무",
    "점심": "점심 메뉴",
    "저녁": "저녁 메뉴",
    "이삿짐": "이사",
    "중고": "중고 판매",
}
# 관문이 되묻기로 정해도 범위 밖 답으로 받을 갈래(결제 · 이사 · 배우기는 공사 질문과 겹쳐 뺌)
PLAIN_OFF = ("food", "news", "play", "money", "goods")
DO_FOR_ME = re.compile(r"대신|(?:계약서|내용증명)\s*(?:써|작성)")
REFUND = re.compile(r"환불|위약금|계약금\s*(?:돌려|반환)|계약\s*(?:해지|해제|취소)")
WORK_WORD = re.compile(r"공사|시공|인테리어|업체|견적|실측|공정|리모델링|수리|하자")
FLOOR_ASK = {"강마루": re.compile(r"마루"), "장판": re.compile(r"장판")}
# 새로 적은 사정 줄을 보여 주는 사람 말
MEMO_SHOW = ("greet", "thanks", "ok", "note")
# 문맥 해석이 없을 때 관문이 되묻기 · 범위 밖으로 정한 짧은 사람 말은 정해 둔 글로 받는다(관문 분류는 그대로)
SOCIAL_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("thanks", re.compile(r"^\s*(?:고마워|고맙|감사|땡큐)")),
    ("human", re.compile(r"상담원|상담사|(?:사람|직원)(?:이랑|하고|과|와)?\s*(?:얘기|이야기|통화|연결|바꿔)")),
    ("about", re.compile(
        r"(?:너|넌|당신|재재)(?:는|은)?\s*(?:누구|뭐야|정체|이름|사람|로봇|AI|에이아이)|사람이(?:야|에요|예요|세요|니|냐)"
        r"|^(?:진짜|혹시|너|넌)?\s*사람\s*(?:이\s*)?(?:아니|맞)"
        r"|^(?:뭐|뭘|무엇을?)\s*(?:할\s*수|해\s*줄\s*수|도와\s*줄\s*수)\s*있"
    )),
)  # fmt: skip
# 말 전체가 인사 · 맞장구면 관문이 안내로 정해도 사람 말로 받는다(자료 검색의 '모르겠어요'가 나가지 않게)
SOCIAL_WHOLE: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("greet", re.compile(r"^(?:안녕(?:하세요|하십니까)?|하이|헬로|반가워요?|반갑습니다)[\s!.~?ㅎㅋ^]*$")),
    ("ok", re.compile(
        r"^(?:ㅋ+|ㅎ+|ㅇㅋ|ㅇㅇ|오케이|네+|넵|응+|알겠어요?|알았어요?|그렇군요|그렇구나|아하)[\s!.~?ㅋㅎ]*$"
    )),
    ("about", re.compile(r"^(?:너|넌|당신|재재)(?:는|은|의)?\s*(?:누구|이름|정체)[^.!]{0,8}$")),
)  # fmt: skip
SOCIAL_MAX = 30  # 이보다 긴 글은 사람 말 한마디로 보지 않아요


@dataclass
class TurnResult:
    answer: AgentAnswer
    waiting: dict | None  # {route, trade, slot, q} — chat.service가 짧게 보관
    label: str | None  # 분류기 라벨(대화 표 intent_label 기록용)
    confidence: float | None
    source: str
    brief: tuple[str, ...] = ()  # 고객 사정 메모(chat.service가 대화에 남김)


def _echo(text: str, kinds: tuple[str, ...] | None = None) -> list[str]:
    """되받기 · 못 하는 까닭. 맞는 갈래가 없으면 빈 목록. kinds: 볼 갈래(없으면 모두)."""
    for kind, rx in OFF_KINDS:
        if (kinds is not None and kind not in kinds) or (m := rx.search(text)) is None:
            continue
        w = re.sub(r"\s+", " ", next(g for g in m.groups() if g))
        w = OFF_ALIAS.get(w, w)
        head, honest = templates.OFF_SAYS[kind]
        fill = {
            "w": w,
            "w_i": templates.josa(w, "이", "가"),
            "w_eul": templates.josa(w, "을", "를"),
            "w_igun": templates.josa(w, "이군요", "군요"),
        }
        return [x.format(**fill) for x in (head, honest) if x]
    return []


def _out(text: str, flags: list[str], facts: ProjectFacts | None) -> Part:
    """범위 밖 답: 되받기 → 못 하는 까닭 한마디 → 지금 할 일 한 줄(+ 단계별 단추)."""
    part = Part(route="out_of_scope")
    found = trades_in(text)
    choices = None
    now = True  # 지금 할 일 줄을 붙일지(갈 곳을 말한 글이면 안 붙임)
    if "legal_case" in flags:
        lines, now = [templates.OUT["legal"]], False
    elif policy.calc_request(text) and found and not BY_CODE[found[0]].calc:
        # 바닥은 강마루 · 장판 금액이 있어 바닥 담당 단추를 단다
        if found[0] == "floor":
            asks = [k for k, rx in FLOOR_ASK.items() if rx.search(text)] or list(FLOOR_ASK)
            choices = [Choice(text=f"{k} 얼마예요?", route="trade", trade="floor") for k in asks]
            lines = [templates.OUT["calc_floor"].format(names=" · ".join(asks))]
        else:
            lines = [templates.OUT["calc"].format(ko=BY_CODE[found[0]].ko)]
        now = False
    elif DO_FOR_ME.search(text):
        lines, now = [templates.SOCIAL["do_for_me"]], False
    elif REFUND.search(text):
        lines, now = [templates.OUT["refund"]], False
    elif not found and (echo := _echo(text)):  # '이사 업체'는 업체 보기로 보내지 않아요
        lines = echo
    elif "vendor_reco" in flags and all(BY_CODE[c].calc or c == "floor" for c in found):
        lines, now = [templates.OUT["vendor"]], False
        choices = [Choice(text="업체 보기", action="vendors")]
    elif found or WORK_WORD.search(text):
        lines = [templates.OUT["work"]]
    else:
        lines = [templates.OUT["service"]]
    if now:
        lines.append(templates.NOW.get(facts.stage, "") if facts else templates.NOW_NO_PROJECT)
    lines = [x for x in lines if x]
    part.add(
        templates.section(lines, route="out_of_scope"),
        "\n".join([*lines, templates.ALLOWED]),
    )
    if choices is None:
        choices = list(templates.NEXT.get(facts.stage, []) if facts else templates.NO_PROJECT_NEXT)
    part.cards.append(UiCard(kind="next_step", choices=choices))
    return part


def _social(
    kind: str,
    route: Route,
    facts: ProjectFacts | None,
    brief: tuple[str, ...] = (),
    memo: tuple[str, ...] = (),
) -> Part:
    """인사 · 불만 · 대신해 달라는 말: 정해 둔 글과 다음 할 일 단추. LLM으로 다시 쓰지 않는다.

    메모 줄은 기억하냐고 물으면 모두, 인사 · 사정 말하기에는 새로 적은 줄만 보인다. 예산 줄이면 표준견적서 합계 상자도 붙인다.
    """
    part = Part(route=route)
    lines = [templates.SOCIAL[kind]]
    shown: list[str] = []
    if kind == "recall" and brief:
        shown = list(brief)
        lines = [templates.RECALL, *shown]
    elif kind in MEMO_SHOW and (shown := [x for x in brief if x not in memo]):
        head = [] if kind == "note" else lines  # 사정만 말했으면 '기억해 둘게요'부터
        lines = [*head, templates.MEMO_KEEP, *shown]
    budget = any(x.startswith(f"{context.NOTE_KO['budget']}:") for x in shown)
    if budget and kind in context.MEMO_SOCIAL and facts and facts.standard:
        lines.append(templates.BUDGET_COMPARE)
        if box := calc_box("standard.total", facts):
            part.calc.append(box)
    if kind == "note" and shown:
        lines.append(templates.NOTE_AFTER)
    part.add(templates.section(lines, route=route), "\n".join([*lines, templates.ALLOWED]))
    nxt = templates.NEXT.get(facts.stage, []) if facts else templates.NO_PROJECT_NEXT
    part.cards.append(UiCard(kind="next_step", choices=list(nxt)))
    return part


async def _llm(part: Part, kb: KB, question: str, *, multi: bool = False) -> tuple[Part, list[str]]:
    """카드 · 조각 묶음만 다시 쓴다. 점수 높은 카드 · 정해 둔 글 · 계산 묶음은 그대로(카드 먼저)."""
    used: list[str] = []
    calc = " ".join(f"{c.label} {c.qty or ''}{c.unit} {c.amount or ''} {c.note}" for c in part.calc)
    interpreted = {code for code, _ in kb.interpretations}
    failed = {code for (code, _), result in kb.interpretations.items() if result is None}
    if part.ask and part.ask.trade in failed:
        part.ask = None
    out = []
    for sec in part.sections:
        if multi and sec.route == "guide":
            # 복합 질문 전체로 한 조각의 가이드 답을 다시 쓰면 다른 담당의 답과 충돌한다.
            out.append(sec)
            continue
        if sec.route == "trade" and sec.source == "llm":
            # 판단 루프 · 목공 하위 상담에서 검증한 답변과 출처는 다시 생성하지 않는다.
            out.append(sec)
            continue
        if sec.route == "trade" and sec.trade in interpreted:
            if sec.trade not in failed or sec.source not in ("card", "extract"):
                out.append(sec)
            continue
        tag = next((c for x in sec.sentences for c in x.cites if c.startswith("card:")), None)
        if sec.source == "card" and tag and part.scores.get(tag, 0) >= T_HIGH:
            out.append(sec)
            continue
        refs = {c for x in sec.sentences for c in x.cites if c.startswith("K")}
        evidence = {r: kb.ix.by_ref[r].chunk.text for r in refs if r in kb.ix.by_ref}
        new, dropped = await llm_mode.rewrite(
            sec, route=sec.route, question=question, evidence=evidence, calc=calc
        )
        part.dropped.extend(dropped)
        if new is not None and sec.route in llm_mode.VERSION:
            used.append(sec.route)
        out.append(new or sec)
    part.sections = out
    return part, list(dict.fromkeys(used))


type VectorLookup = Callable[[str], Awaitable[tuple[str, ...]]]


async def _app_turn(
    found: tuple[apps.App, ...],
    g: GateResult,
    ctx: TurnContext,
    facts: ProjectFacts | None,
    load: apps.VendorLookup | None,
    brief: tuple[str, ...],
    *,
    cant: bool = False,
    visit: visits.VisitLookup | None = None,
) -> TurnResult:
    """앱 일만 있는 말: 담당 · 글 다시 쓰기 없이 정해 둔 글과 업체 · 확인 카드로 답한다."""
    part = await apps.answer(found, facts, load, today=ctx.today, visit=visit)
    if cant:
        line = templates.SOCIAL["do_for_me"]
        part.add(templates.section([line], route="guide"), f"{line}\n{templates.ALLOWED}")
    trades = list(dict.fromkeys(t for a in found for t in a.trades))
    ans = AgentAnswer(
        sections=part.sections, cards=part.cards,
        trace=Trace(
            route=g.route, source=g.source, confidence=g.confidence, trades=trades,
            policy=g.policy, mode=ctx.mode, parts=[f"app:{a.kind}" for a in found],
            dropped=part.dropped,
        ),
    )  # fmt: skip
    return TurnResult(check.final(ans), None, g.label, g.confidence, g.source, brief)


def fixed_turn(
    part: Part, ctx: TurnContext, parts: list[str], brief: tuple[str, ...]
) -> TurnResult:
    """서버가 한 일의 정해 둔 글(확인 카드 [적용하기] · [취소]). 관문 · 문맥 해석 · 담당을 부르지 않는다."""
    ans = AgentAnswer(
        sections=part.sections, cards=part.cards,
        trace=Trace(route="guide", source="button", mode=ctx.mode, parts=parts, dropped=part.dropped),
    )  # fmt: skip
    return TurnResult(check.final(ans), None, None, None, "button", brief)


def _ask_tasks(asks: tuple[context.Ask, ...], task: Task, *, own: bool = False) -> list[Task]:
    """문맥 해석이 나눈 물음을 그대로 조각으로(다시 나누지 않는다). 공종이 여럿인 물음은 공종마다 같은 글로.

    own이면 공종 하나짜리 조각은 그 공종 낱말이 든 마디 + 끝 물음만(orchestrator.focus).
    """
    named = list(dict.fromkeys(t for a in asks if a.route == "trade" for t in a.trades))
    out: list[Task] = []
    for a in asks:
        flags = list(
            dict.fromkeys([*policy.policy_of(a.text), *(f for f in task.policy if f == "safety")])
        )
        trades = list(a.trades) if a.route == "trade" else []
        for code in trades or [None]:
            cut = own and code and len(trades) == 1
            text = orchestrator.focus(a.text, code, named) if cut else a.text
            out.append(
                Task(
                    text=text, route=a.route, trades=[code] if code else list(a.trades),
                    policy=flags, ctx=task.ctx, facts=task.facts, brief=task.brief,
                )
            )  # fmt: skip
    seen: set[tuple] = set()
    uniq = []
    for t in out:
        k = (t.route, tuple(t.trades), t.text)
        if k not in seen:
            seen.add(k)
            uniq.append(t)
    return uniq[: orchestrator.MAX_PARTS]


async def _interpret_before_split(
    trades: list[TradeCode], question: str, *, context: str = ""
) -> dict[TradeCode, object | None]:
    results: dict[TradeCode, object | None] = {}
    for code in dict.fromkeys(trades):
        specialist = registered().get(code)
        if specialist is None or specialist.interpret_question is None:
            continue
        try:
            results[code] = await specialist.interpret_question(question, context=context)
        except llm.LLMError:
            results[code] = None
        if len(results) == orchestrator.MAX_PARTS:
            break
    return results


async def _given(value: object | None) -> object | None:
    return value


async def _ask_trade(
    interpret: Callable[..., Awaitable[object]], question: str, context: str
) -> object | None:
    try:
        return await interpret(question, context=context)
    except Exception as e:  # noqa: BLE001 - 해석 하나가 깨져도 그 공종만 '설명을 만들지 못했어요'
        if not isinstance(e, llm.LLMError):
            log.warning("공종 해석 오류: %s", type(e).__name__)
        return None


async def _interpret(
    tasks: list[Task],
    kb: KB,
    masked: str,
    button: Button | None,
    *,
    before_split: dict[TradeCode, object | None],
) -> KB:
    # (공종, 질문)마다 마지막 차례의 값이나 물음 하나만 남기고, 물음은 함께 보낸다
    jobs: dict[tuple[str, str], Callable[[], Awaitable[object | None]]] = {}
    for task in tasks:
        if task.route != "trade" or not task.trades:
            continue
        code = task.trades[0]
        seeded = kb.interpretations.get((code, task.search_text))
        if seeded is not None:
            jobs[code, task.search_text] = partial(_given, seeded)
            continue
        if code in before_split:
            jobs[code, task.search_text] = partial(_given, before_split[code])
            continue
        specialist = registered().get(code)
        if specialist is None or specialist.interpret_question is None:
            continue
        if (
            button
            and task.slot
            and button.slot == task.slot
            and button.trade == code
            and button.value == task.value
        ):
            pick = next_card(kb, task.slot, task.value or "")
            options = next((s.options for s in BY_CODE[code].slots if s.key == task.slot), ())
            if task.value in options or (pick and pick.card is not None):
                continue
        question = masked if task.slot else task.text
        context = task.asked if task.slot else masked if masked != question else ""
        if task.brief:  # 고객 사정 메모도 공종 해석의 앞 맥락으로
            context = "\n".join([context, "고객 사정: " + " · ".join(task.brief)]).strip()
        if task.slot in ("dobae.mold", "dobae.water_mark"):
            slot = next(slot for slot in BY_CODE[code].slots if slot.key == task.slot)
            context = f"{context}\n확인 중인 질문: {slot.question}"
        if not question:
            continue
        jobs[code, task.search_text] = partial(
            _ask_trade, specialist.interpret_question, question, check.mask(context)
        )
    if not jobs:
        return kb
    got = await asyncio.gather(*(job() for job in jobs.values()))
    return replace(kb, interpretations=dict(zip(jobs, got, strict=True)))


async def _search(lookup: VectorLookup, query: str) -> tuple[str, ...]:
    try:
        return await lookup(query)
    except Exception as e:  # noqa: BLE001 - 검색 하나가 깨져도 그 검색어만 키워드 검색으로
        log.warning("자료 검색 오류: %s", type(e).__name__)
        return ()


async def _prepare_search(tasks: list[Task], kb: KB, lookup: VectorLookup) -> KB:
    wanted: dict[tuple[str, str], str] = {}  # (공종, 질문) → 검색어
    for task in tasks:
        if task.route != "trade" or not task.trades:
            continue
        code = task.trades[0]
        specialist = registered().get(code)
        if specialist is None or specialist.vector_query is None:
            continue
        pick = next_card(kb, task.slot, task.value) if task.slot and task.value else None
        if pick and (pick.card is not None or pick.again):
            continue
        question = task.search_text
        query = specialist.vector_query(question)
        if query and question:
            query = check.mask(query).strip()[:TEXT_MAX]
            if query:
                wanted[code, question] = query
    if not wanted:
        return kb
    # 같은 검색어는 한 번만, 다른 검색어끼리는 함께 보낸다
    queries = list(dict.fromkeys(wanted.values()))
    found = await asyncio.gather(*(_search(lookup, q) for q in queries))
    by_query = dict(zip(queries, found, strict=True))
    return replace(
        kb, vector_rids={**kb.vector_rids, **{k: by_query[q] for k, q in wanted.items()}}
    )


async def _prepare(
    tasks: list[Task],
    kb: KB,
    masked: str,
    button: Button | None,
    *,
    before_split: dict[TradeCode, object | None],
    lookup: VectorLookup | None,
) -> KB:
    """공종 해석과 자료 검색 준비를 함께 돌린다. 둘은 서로의 결과를 쓰지 않는다."""
    read = _interpret(tasks, kb, masked, button, before_split=before_split)
    if lookup is None:
        return await read
    got, found = await asyncio.gather(read, _prepare_search(tasks, kb, lookup))
    return replace(kb, interpretations=got.interpretations, vector_rids=found.vector_rids)


def _safety(warn: list[str], g: GateResult, ctx: TurnContext, brief: tuple[str, ...]) -> TurnResult:
    """위험 안내만 답한다. 담당 · LLM을 부르지 않고 카드 · 금액 · 되묻기도 붙이지 않는다."""
    ans = AgentAnswer(
        sections=[templates.section([*warn, templates.SAFETY_AFTER], route="guide")],
        trace=Trace(
            route=g.route, source=g.source, confidence=g.confidence, trades=g.trades,
            policy=g.policy, mode=ctx.mode, parts=["safety"],
        ),
    )  # fmt: skip
    return TurnResult(check.final(ans), None, g.label, g.confidence, g.source, brief)


async def run_turn(
    text: str,
    ctx: TurnContext,
    *,
    kb: KB,
    facts: ProjectFacts | None = None,
    waiting: dict | None = None,
    button: Button | None = None,
    load_vectors: VectorLookup | None = None,
    history: list[Turn] | None = None,
    memo: tuple[str, ...] = (),
    load_vendors: apps.VendorLookup | None = None,
    load_visit: visits.VisitLookup | None = None,
) -> TurnResult:
    until = asyncio.get_running_loop().time() + TURN_SECONDS
    masked = check.mask(text or "").strip()[:TEXT_MAX]
    if button is not None and button.slot in apps.BY_SLOT:  # 앱 일 단추는 관문 · 문맥 해석 없이
        found = (apps.from_button(apps.BY_SLOT[button.slot], button.trade, button.value),)
        g = GateResult(route="guide", confidence=None, source="button")
        return await _app_turn(found, g, ctx, facts, load_vendors, memo, visit=load_visit)
    customer = masked  # 문맥 해석이 풀어 쓰기 전의 고객 말
    ignored = gate_mod.ignore_words(facts)
    has_project = facts is not None
    w_route = waiting.get("route") if waiting else None
    read = None  # 문맥 해석. 못 하면 관문이 정한다
    if settings.agent_context and ctx.mode == "llm" and button is None and masked:
        read = await context.read(
            masked, history or [], waiting=waiting, view=ctx.view, has_project=has_project,
            memo=memo,
        )  # fmt: skip
    if read is not None and read.alone:  # 지금 위험한 말이면 문맥 해석이 앱 일로 두지 않아요
        return await _app_turn(
            read.apps, read.gate, ctx, facts, load_vendors, read.brief, cant=read.cant,
            visit=load_visit,
        )  # fmt: skip
    hurry = bool(hazard.notices(customer))  # 해석이 없으면 위험은 낱말로 봐요
    rule = read is None and button is None and not hurry
    if rule and (want := visits.asked(masked)) is not None:
        # 문맥 해석이 없어도 분명한 실측 요청 부탁은 확인 카드로(대신 못 한다고 하지 않아요)
        found = (apps.App(visits.KIND, tuple(trades_in(masked)), visit=want),)
        g = GateResult(route="guide", confidence=None, source="rule")
        return await _app_turn(found, g, ctx, facts, load_vendors, memo, visit=load_visit)
    wish = changes.asked(masked) if rule else None
    if wish is not None:
        # 문맥 해석이 없어도 분명한 공사 바꾸기 부탁은 확인 카드로(대신 못 한다고 하지 않아요)
        found = (apps.App(changes.KIND, wish.named, wish=wish),)
        g = GateResult(route="guide", confidence=None, source="rule")
        return await _app_turn(found, g, ctx, facts, load_vendors, memo)
    brief = read.brief if read is not None else memo
    social = read.social if read is not None else ""
    if read is not None:
        masked, g = read.text, read.gate
        waiting = None if social else waiting  # 인사 · 불만은 되물은 칸의 답이 아니에요
    else:
        g = gate_mod.gate(
            masked, view=ctx.view, waiting=w_route, button=button, has_project=has_project,
            ignore=ignored,
        )  # fmt: skip
        if len(masked) <= SOCIAL_MAX and button is None and g.source != "waiting":
            rules = (
                (*SOCIAL_WHOLE, *SOCIAL_RULES)
                if g.route in ("ask_back", "out_of_scope")
                else SOCIAL_WHOLE
                if g.route == "guide"
                else ()
            )
            social = next((k for k, rx in rules if rx.search(masked)), "")
    # 지금 위험한 일을 겪는 말이면 몸을 지키는 정해 둔 글만(담당 · LLM 글과 섞지 않아요).
    # 지금 겪는 일인지는 문맥 해석이 정하고, 해석을 못 했을 때만 낱말로 봐요
    warn = hazard.texts(read.danger) if read is not None else hazard.notices(customer)
    if warn:
        return _safety(warn, g, ctx, brief)
    ask_prompt = "어떤 공사나 자재에 관한 질문인지 조금 더 알려 주세요."
    before_split: dict[TradeCode, object | None] = {}
    excluded_trades: set[TradeCode] = set()
    if ctx.mode == "llm" and button is None:
        # 기다리던 칸의 답은 아래에서 해당 담당에게 원래 질문 문맥과 함께 해석시킨다.
        if (
            g.route in ("trade", "multi")
            and len(g.trades) > 1
            and read is None
            and not (g.source == "waiting" and waiting and waiting.get("slot"))
        ):
            # 문맥 해석이 이미 담당을 정했으면 공종 해석이 길을 다시 정하지 않는다
            before_split = await _interpret_before_split(g.trades, masked)
            requested: set[TradeCode] = set()
            contextual: set[TradeCode] = set()
            for interpretation in before_split.values():
                if getattr(interpretation, "lookup_text", None):
                    requested.update(getattr(interpretation, "requested_trades", ()))
                    contextual.update(getattr(interpretation, "contextual_trades", ()))
            # 다른 담당이 실제 요청으로 확인한 공종은 한쪽의 배경 판단으로 빼지 않는다.
            excluded_trades = contextual.intersection(g.trades) - requested
            remaining = [code for code in g.trades if code not in excluded_trades]
            if not remaining:
                excluded_trades.clear()
                remaining = g.trades
            route = "multi" if requested.intersection(remaining) else g.route
            g = g.model_copy(update={"route": route, "trades": remaining})
        elif (
            g.route == "guide"
            and waiting is not None
            and waiting.get("trade") == "dobae"
            and waiting.get("slot") == "dobae.mold"
        ):
            slot_question = next(
                slot.question for slot in BY_CODE["dobae"].slots if slot.key == "dobae.mold"
            )
            previous = f"{waiting.get('q', '')}\n확인 중인 질문: {slot_question}"
            before_split = await _interpret_before_split(
                ["dobae"], masked, context=check.mask(previous)
            )
            if getattr(before_split.get("dobae"), "inspection_location", False):
                g = g.model_copy(
                    update={"route": "trade", "trades": ["dobae"], "source": "waiting"}
                )
    slot = value = None
    asked = ""
    if waiting and waiting.get("slot") and (g.source == "waiting" or (button and button.slot)):
        slot = waiting["slot"]
        value = (button.value if button and button.value else masked)[:40]
        asked = waiting.get("q", "")
        if waiting.get("trade"):
            g = g.model_copy(update={"route": "trade", "trades": [waiting["trade"]]})
    task = Task(text=masked, route=g.route, trades=g.trades, policy=g.policy, ctx=ctx, facts=facts,
                slot=slot, value=value, asked=asked, brief=brief)  # fmt: skip
    if ctx.mode == "free" and task.route == "trade" and task.trades == ["dobae"]:
        from app.agent.v3.specialists.dobae.question import read_conditions

        observed = read_conditions(task.search_text)
        if observed.observed_moisture is not None or "moisture" in observed.uncertain:
            kb = replace(
                kb, interpretations={**kb.interpretations, ("dobae", task.search_text): observed}
            )
    if task.slot == "dobae.mold" and task.trades == ["dobae"]:
        from app.agent.v3.specialists.dobae.question import read_conditions

        current = read_conditions(masked)
        if current.mold is False and not re.search(
            r"물자국|습기|들뜨|젖|누수|결로|도배|시공|작업|방법|언제|어떻게|견적|가구|바탕|\?",
            masked,
        ):
            corrected = read_conditions(task.search_text)
            kb = replace(
                kb, interpretations={**kb.interpretations, ("dobae", task.search_text): corrected}
            )
    if task.slot == "dobae.water_mark" and task.trades == ["dobae"]:
        from app.agent.v3.specialists.dobae.question import water_mark_choice

        parsed = water_mark_choice(task.asked, task.value or "")
        if parsed is not None:
            kb = replace(
                kb, interpretations={**kb.interpretations, ("dobae", task.search_text): parsed}
            )
    if g.route == "multi" and read is not None and read.asks:
        tasks = _ask_tasks(read.asks, task, own=read.own)
    else:
        tasks = orchestrator.split(task) if g.route == "multi" else [task]
    if g.route == "multi" and excluded_trades:
        tasks = [
            subtask
            for subtask in tasks
            if not (subtask.route == "trade" and set(subtask.trades) & excluded_trades)
        ]
        if len(g.trades) == 1 and all(
            subtask.route == "trade" and subtask.trades == g.trades for subtask in tasks
        ):
            g = g.model_copy(update={"route": "trade"})
            task = replace(task, route="trade")
            tasks = [task]
    if ctx.mode == "llm":
        kb = await _prepare(
            tasks, kb, masked, button, before_split=before_split, lookup=load_vectors
        )
    names: list[str] = []
    looped: list[str] = []
    failed_parts = 0
    if social:
        part = _social(social, g.route, facts, brief, memo)
    elif g.route == "out_of_scope" or (
        # 관문이 되묻기로 정해도 공사와 상관없는 말이 분명하면 메뉴 대신 범위 밖 답
        g.route == "ask_back"
        and read is None
        and not trades_in(masked)
        and not WORK_WORD.search(masked)
        and _echo(masked, PLAIN_OFF)
    ):
        part = _out(masked, g.policy, facts)
    elif g.route == "ask_back":
        part = Part(route="ask_back")
        prompt = templates.ASK_BACK if g.candidates else ask_prompt
        part.add(templates.section([prompt], route="ask_back"), prompt)
        if g.candidates:
            part.cards.append(UiCard(kind="choices", title="궁금한 것", choices=g.candidates))
    elif g.route == "multi":
        if ctx.mode == "llm":
            lent = apps.LOOKUP.set(load_vendors)  # 공종 담당의 업체 찾기 도구가 쓴다
            try:
                done = await dispatch.run(task, kb, tasks, until=until)
            finally:
                apps.LOOKUP.reset(lent)
            part, names, failed_parts, looped = done.part, done.names, done.failed, done.looped
        else:
            part, names, failed_parts = orchestrator.run(task, kb, tasks=tasks)
        part = with_whole_total(part, masked, facts)
    else:
        runner = orchestrator.AGENTS[g.route]
        if ctx.mode == "llm" and g.route == "trade" and "mokgong" in task.trades:
            part = await asyncio.to_thread(runner, task, kb)
        else:
            part = runner(task, kb)
    routes: list[str] = []
    prompts: list[str] = []
    leak = ""  # 지시문 누출 검사에 쓸 지시문
    sp = registered().get(task.trades[0]) if g.route == "trade" and task.trades else None
    loop = sp is not None and sp.run_llm is not None and (sp.takes is None or sp.takes(task))
    if ctx.mode == "llm" and loop:
        # 공종 판단 루프(agent_loop). 실패하면 규칙 흐름 답 그대로(다시 쓰기 안 함)
        token = agent_loop.UNTIL.set(until)
        lent = apps.LOOKUP.set(load_vendors)
        try:
            new = await sp.run_llm(task, kb, part)
        finally:
            apps.LOOKUP.reset(lent)
            agent_loop.UNTIL.reset(token)
        if new is not None:
            part = new
            prompts = [agent_loop.VERSION, agent_verify.VERSION]
            leak = agent_loop.system(new.trade or task.trades[0])  # 바닥이 타일로 넘겼을 수 있어요
    elif ctx.mode == "llm" and not social and g.route in ("guide", "trade", "multi"):
        try:
            async with asyncio.timeout_at(until):
                part, routes = await _llm(part, kb, masked, multi=g.route == "multi")
        except TimeoutError:
            routes = []  # 마감이 지나면 다시 쓰지 않은 답 그대로
        for (code, _), result in kb.interpretations.items():
            if result is None:
                line = f"{FAILED_TEXT}."
                part.add(
                    templates.section(
                        [line], title=f"[{BY_CODE[code].ko}]", route="trade", trade=code
                    ),
                    line,
                )
        prompts = [llm_mode.VERSION[r] for r in routes]
        leak = "\n".join(llm_mode.prompt(r) for r in routes)
        if looped:
            prompts = [agent_loop.VERSION, agent_verify.VERSION, *prompts]
            leak = "\n".join([*(agent_loop.system(c) for c in dict.fromkeys(looped)), leak])
    # 담당이 업체 찾기 도구로 그 공정 업체 카드를 붙였으면 업체 목록은 한 번만
    shown = {c.trade for c in part.cards if c.kind == "vendors"}
    more = tuple(
        a
        for a in (read.apps if read is not None else ())
        if not (a.kind == "vendors" and shown and set(a.trades or shown) <= shown)
    )
    if more:  # 담당 답 뒤에 앱 일 답(다시 쓰지 않는다)
        extra = await apps.answer(more, facts, load_vendors, today=ctx.today, visit=load_visit)
        part.sections += extra.sections
        part.cards += extra.cards
        part.dropped += extra.dropped
        names = [*names, *(f"app:{a.kind}" for a in more)]
    ans = AgentAnswer(
        sections=part.sections, calc=part.calc, cards=part.cards, ask=part.ask,
        unknown=part.unknown, suggest=part.suggest[:3],
        trace=Trace(
            route=g.route, source=g.source, confidence=g.confidence, trades=g.trades, policy=g.policy,
            mode=ctx.mode, cards=list(dict.fromkeys(part.used_cards)),
            chunks=list(dict.fromkeys(part.used_chunks)), prompts=prompts, card_set=kb.cards.version,
            parts=names, failed_parts=failed_parts, dropped=part.dropped,
        ),
    )  # fmt: skip
    ans = check.final(ans, prompt=leak or None)
    interpretation = kb.interpretations.get((part.trade, task.search_text)) if part.trade else None
    vendor_request = getattr(interpretation, "vendor_request", None)
    if (
        vendor_request is None
        and ctx.mode == "llm"
        and any(
            sec.route == "trade" and sec.trade == "mokgong" and sec.source == "llm"
            for sec in part.sections
        )
    ):
        vendor_request = ()
    ans = house.shape(
        ans, task, part.trade, vendor_request=vendor_request
    )  # 결론 한 줄 · 이 집 견적서 카드 · 업체에 요청할 말
    new_wait = None
    if ans.ask is not None:
        question_context = masked
        if ans.ask.slot == "dobae.water_mark" and waiting and waiting.get("q"):
            question_context = f"{waiting['q']}\n{masked}"[-TEXT_MAX:]
        new_wait = {
            "route": "trade",
            "trade": ans.ask.trade,
            "slot": ans.ask.slot,
            "q": question_context,
        }
    return TurnResult(ans, new_wait, g.label, g.confidence, g.source, brief)
