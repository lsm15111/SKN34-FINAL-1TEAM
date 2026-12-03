"""문맥 해석(설정 AGENT_CONTEXT, LLM 사용일 때만). 지난 대화를 보고 이번 말을 홀로 읽히는 질문으로 풀고 담당을 고른다.

- 작은 모델을 한 번 부른다. 실패 · 시간 초과 · 알 수 없는 말이면 None이고 turn은 관문을 쓴다.
- 풀어 쓴 글에 고객 말 · 지난 대화에 없는 숫자가 있으면 쓰지 않는다.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.agent import llm
from app.agent.schemas import Turn
from app.agent.v3 import changes, check, policy, visits
from app.agent.v3.apps import KINDS as APP_KINDS
from app.agent.v3.apps import App, area_of, sort_of
from app.agent.v3.gate import NEED_PROJECT, parts_of
from app.agent.v3.llm_mode import _data as data_text
from app.agent.v3.schemas import TEXT_MAX, GateResult, PolicyFlag, Route, View
from app.agent.v3.trades import BY_CODE, TRADE_CODES, trades_in
from app.knowledge import bm25

VERSION = "context_v8"
PROMPT = Path(__file__).with_name("prompts") / f"{VERSION}.md"
MAX_SECONDS = 8  # 작은 모델이 느리면 3~6초. 넘으면 관문이 정한다
# 지난 줄 상한. 고객 말은 모두, 답은 마지막 ANSWERS개만 ANSWER_TEXT자 · 그 앞은 ANSWER_HEAD자
HISTORY = 100
# 한 줄씩 밀면 턴마다 앞부분이 바뀌어 캐시가 안 맞아서 STEP줄씩 묶어 뺀다
STEP = 20
ANSWERS, ANSWER_TEXT, ANSWER_HEAD = 3, 300, 100
NUMBER = re.compile(r"\d+")
THOUSANDS = re.compile(r"(?<=\d),(?=\d{3})")
Social = Literal[
    "none", "greet", "thanks", "ok", "about", "human", "complaint", "upset", "note", "recall"
]  # fmt: skip
MEMO_SOCIAL = ("note", "recall")  # 금액 낱말이 있어도 메모로 답하는 사람 말
# 고객이 지금 겪는 위험(hazard.KEYS와 같음). 예방 · 설치 같은 정보 질문은 고르지 않는다
Danger = Literal["gas", "electric", "fuel", "collapse", "co", "asbestos", "fire"]


class Ask(BaseModel):
    text: str
    route: Literal[
        "trade", "guide", "quote_explanation", "schedule", "do_for_me", "out_of_scope", "ask_back",
        "vendors", "pick_vendors", "change_project", "request_visit",
    ]  # fmt: skip
    trades: list[Literal[tuple(TRADE_CODES)]]  # type: ignore[valid-type]


NoteKind = Literal["family", "pet", "budget", "home", "choice", "neighbor"]
NOTE_KO: dict[str, str] = {
    "family": "식구", "pet": "반려동물", "budget": "예산", "home": "집",
    "choice": "고른 것", "neighbor": "이웃",
}  # fmt: skip
NOTES, NOTE_TEXT = 8, 60  # 메모 줄 수(chats CHECK와 같음) · 한 줄 글자 수
KO_NOTE = {v: k for k, v in NOTE_KO.items()}


class Note(BaseModel):
    kind: NoteKind
    text: str
    quote: str  # 고객 말 그대로(코드가 고객 말에 있는지 본다)


class Reading(BaseModel):
    kind: Literal["new", "followup", "answer", "correction", "social"]
    social: Social
    danger: list[Danger]
    standalone: str
    asks: list[Ask]
    brief: list[Note]


@dataclass(frozen=True)
class Read:
    text: str  # 담당에게 넘길 말(이어진 말이면 풀어 쓴 글, 되물은 칸의 답이면 보기 이름)
    gate: GateResult
    social: str = ""  # templates.SOCIAL 이름. 빈 글이면 담당이 답한다
    asks: tuple[Ask, ...] = ()  # multi일 때 나눠 답할 물음. 다시 나누지 않는다
    brief: tuple[str, ...] = ()  # 고객 사정 메모(고객 말로 확인한 줄만)
    own: bool = False  # asks가 고객 말 그대로인지(새 질문)
    danger: tuple[str, ...] = ()  # 지금 겪는 위험. 있으면 안전 글만 답한다
    apps: tuple[App, ...] = ()  # 앱이 하는 일(업체 목록 · 골라 주기 · 내 공사 바꾸기)
    cant: bool = False  # 앱 일과 함께 대신 못 하는 부탁(연락 · 결제 등)도 했는지
    alone: bool = False  # 앱 일만 있는 말(담당을 부르지 않는다)


@cache
def prompt() -> str:
    names = ", ".join(f"{c}={BY_CODE[c].ko}" for c in TRADE_CODES)
    return PROMPT.read_text(encoding="utf-8").replace("{trades}", names)


def _slot(waiting: dict | None):
    spec = BY_CODE.get((waiting or {}).get("trade") or "")
    return next((s for s in spec.slots if s.key == waiting.get("slot")), None) if spec else None


def option_of(waiting: dict, text: str) -> str:
    """되물음에 글로 답하면 보기 이름으로 맞춘다('장판이요' → '장판'). 맞는 보기가 없으면 그대로."""
    slot = _slot(waiting)
    hits = [o for o in (slot.options if slot else ()) if o in text]
    return max(hits, key=len) if hits else text


def window(n: int) -> int:
    """지난 줄이 n개일 때 읽어 올 줄 수."""
    return n if n <= HISTORY else n - -(-(n - HISTORY) // STEP) * STEP


def _memo_in(memo: tuple[str, ...]) -> list[dict[str, str]]:
    """메모 줄을 모델이 그대로 옮길 수 있게 brief 모양으로."""
    out = []
    for line in memo:
        ko, _, text = line.partition(": ")
        if ko in KO_NOTE and text:
            out.append({"kind": KO_NOTE[ko], "text": text})
    return out


def _past(history: list[Turn]) -> tuple[list[dict[str, str]], int]:
    """(보낼 지난 줄, 다음 턴에도 똑같을 앞 줄 수)."""
    keep = [i for i, t in enumerate(history) if t.role == "assistant"][-ANSWERS:]
    out = []
    for i, t in enumerate(history):
        said = data_text(check.mask(t.text))
        if t.role == "user":
            out.append({"고객": said})
        else:  # 오래된 답도 첫머리는 보낸다('처음에 추천해 준 거'를 알아듣게)
            out.append({"앱": said[: ANSWER_TEXT if i in keep else ANSWER_HEAD]})
    return out, keep[0] if len(keep) == ANSWERS else len(out)


def _pieces(data: dict, same: int) -> list[tuple[str, bool]]:
    """자료 글을 조각으로 나눈다(이으면 '<자료>{json}</자료>\\n이번 말을 해석해.'와 같다).

    앞 same줄 끝마다 캐시 끊는 자리를 둔다. 프롬프트 캐시는 앞부분이 글자 하나까지 같아야 맞는다.
    """
    rest = json.dumps({k: v for k, v in data.items() if k != "지난 대화"}, ensure_ascii=False)
    pieces = [('<자료>{"지난 대화": [', False)]
    pieces += [
        ((", " if i else "") + json.dumps(x, ensure_ascii=False), i < same)
        for i, x in enumerate(data["지난 대화"])
    ]
    pieces.append(("], " + rest[1:] + "</자료>\n이번 말을 해석해.", False))
    return pieces


def _route_of(ask: Ask, has_project: bool) -> Route:
    route: Route = ask.route  # type: ignore[assignment]
    if route in NEED_PROJECT and not has_project:
        route = "guide"  # 관문과 같게: 견적 · 공정표가 없으면 가이드
    if route in ("guide", "trade"):
        route = "trade" if ask.trades else "guide"  # 관문과 같게: 공종이 분명하면 그 공종 담당
    return route


def _routed(
    out: Reading, has_project: bool, flags: list[PolicyFlag]
) -> tuple[Route, list[str], list[Ask]] | None:
    """(길, 공종, 나눠 답할 물음). 사람 말이거나 알 수 없으면 None(관문이 정한다).

    물음마다 길이 다르거나 공종이 둘 이상이면 multi.
    """
    asks = [a for a in out.asks if a.route not in ("ask_back", "do_for_me")]
    # '가스가 새는데 대신 신고해 주세요'는 공종 담당이 할 일부터 말해요
    if not asks and "safety" in flags:
        asks = [a.model_copy(update={"route": "trade"}) for a in out.asks if a.route == "do_for_me"]
    asks = [a for a in asks if a.route != "out_of_scope"] or asks[:1]
    if out.kind == "social" or not asks:
        return None
    asks = [a.model_copy(update={"route": _route_of(a, has_project)}) for a in asks]
    trades = list(dict.fromkeys(t for a in asks for t in a.trades))
    routes = list(dict.fromkeys(a.route for a in asks))
    if len(routes) > 1 or len({t for a in asks if a.route == "trade" for t in a.trades}) > 1:
        return "multi", trades, asks
    route: Route = routes[0]  # type: ignore[assignment]
    return route, [] if route == "out_of_scope" else trades, []


def _fixed(out: Reading, flags: list[PolicyFlag]) -> str:
    """정해 둔 글로 답할 말이면 그 이름. 물은 것이 있거나(정책 표시) 위험한 일이면 담당이 답하게 빈 글."""
    if out.kind == "social" and out.social in MEMO_SOCIAL:
        return "" if "safety" in flags else out.social
    if out.kind == "social":
        return "" if out.social == "none" or flags else out.social
    if out.asks and all(a.route == "do_for_me" for a in out.asks) and "safety" not in flags:
        return "do_for_me"
    return ""


async def read(
    text: str,
    history: list[Turn],
    *,
    waiting: dict | None = None,
    view: View | None = None,
    has_project: bool = False,
    memo: tuple[str, ...] = (),
) -> Read | None:
    """text는 가린 뒤의 고객 글, history는 지난 줄(오래된 것부터), memo는 앞 턴까지의 고객 사정.

    자료 순서(지난 대화 → 메모 → 이번 말)를 바꾸면 캐시가 안 맞는다.
    """
    slot = _slot(waiting)
    past, same = _past(history)
    data = {
        "지난 대화": past,
        "고객 사정 메모": _memo_in(memo),
        "앱이 되물은 것": {"물음": slot.question, "보기": list(slot.options)} if slot else None,
        "보던 화면": view,
        "이번 말": data_text(text),
    }
    user = _pieces(data, same)
    try:
        async with asyncio.timeout(MAX_SECONDS):
            out = await llm.structured("trade", Reading, [("system", prompt()), ("user", user)])
    except (llm.LLMError, TimeoutError):
        return None
    flags = policy.policy_of(text)
    # 인사와 함께 한 사정도 메모에 남긴다
    brief = _brief(out.brief, [text, *(t.text for t in history if t.role == "user")], memo)
    if out.danger:  # 길 · 물음과 상관없이 안전 글만 답한다
        g = GateResult(route="guide", policy=flags, confidence=None, source="context")
        return Read(text, g, brief=brief, danger=tuple(dict.fromkeys(out.danger)))
    fixed = _fixed(out, flags)
    if fixed == "do_for_me" and (want := visits.asked(text)) is not None:
        # 실측 요청 · 공사 정보 바꾸기는 대신 해 주는 일이 아니에요: 확인 카드로
        g = GateResult(route="guide", policy=flags, confidence=None, source="context")
        apps = (App(visits.KIND, tuple(trades_in(text)), visit=want),)
        return Read(text, g, brief=brief, apps=apps, alone=True)
    if fixed == "do_for_me" and (wish := changes.asked(text)) is not None:
        g = GateResult(route="guide", policy=flags, confidence=None, source="context")
        apps = (App(changes.KIND, wish.named, wish=wish),)
        return Read(text, g, brief=brief, apps=apps, alone=True)
    if fixed:
        route: Route = "out_of_scope" if fixed == "do_for_me" else "guide"
        g = GateResult(route=route, policy=flags, confidence=None, source="context")
        return Read(text, g, fixed, brief=brief)
    if out.kind == "answer" and slot and waiting:
        g = GateResult(
            route="trade", trades=[waiting["trade"]], policy=flags,
            confidence=None, source="waiting",
        )  # fmt: skip
        return Read(option_of(waiting, text), g, brief=brief)
    # 업체 차례 · 지역 · 바꿀 공사 칸 · 실측 날짜 말은 고객 말에서 정해 둔 꼴로만 읽는다.
    # 실측 요청의 업체 이름은 풀어 쓴 글에서도 찾는다(담은 업체 이름과 맞을 때만 쓴다)
    apps = tuple(
        App(a.route, tuple(a.trades), wish=changes.wish_of(text))
        if a.route == changes.KIND
        else App(a.route, tuple(a.trades), visit=visits.wish_of(text, check.mask(out.standalone)))
        if a.route == visits.KIND
        else App(a.route, tuple(a.trades), sort=sort_of(text), area=area_of(text))
        for a in out.asks
        if a.route in APP_KINDS
    )
    rest = [a for a in out.asks if a.route not in APP_KINDS]
    if apps and all(a.route in ("ask_back", "do_for_me") for a in rest):
        cant = "safety" not in flags and any(a.route == "do_for_me" for a in rest)
        g = GateResult(route="guide", policy=flags, confidence=None, source="context")
        return Read(text, g, brief=brief, apps=apps, cant=cant, alone=True)
    got = _routed(out.model_copy(update={"asks": rest}), has_project, flags)
    if got is None:
        return None
    said = text if out.kind == "new" else check.mask(out.standalone).strip()[:TEXT_MAX]
    known = " ".join([text, *(t.text for t in history)])
    if not said or _made_up(said, known):
        said = text
    own = out.kind == "new"
    if own:  # 새 질문은 고객 말로(풀어 쓴 글은 담당 검색과 어긋남)
        asks = tuple(_own_words(got[2], text))
    else:
        asks = tuple(a.model_copy(update={"text": _ask_text(a.text, said, known)}) for a in got[2])
    flags = list(dict.fromkeys([*flags, *policy.policy_of(said)]))
    g = GateResult(route=got[0], trades=got[1], policy=flags, confidence=None, source="context")
    return Read(said, g, asks=asks, brief=brief, own=own and bool(asks), apps=apps)


def _squash(x: str) -> str:
    return re.sub(r"\s+", "", x or "")


def _line(kind: str, text: str) -> str:
    return f"{NOTE_KO[kind]}: {data_text(text)[:NOTE_TEXT]}"


def _brief(notes: list[Note], said: list[str], memo: tuple[str, ...] = ()) -> tuple[str, ...]:
    """고객 사정 메모. 인용이 고객 말이나 앞 메모 줄에 그대로 있는 것만 쓰고, 고객 말에 없는 숫자는 인용 글로 바꾼다.

    모델이 어떤 갈래를 내지 않으면 앞 메모의 그 갈래 줄을 그대로 둔다.
    """
    customer = check.mask(" ".join(said))
    whole = _squash(customer)
    out: list[str] = []
    for n in notes[:NOTES]:
        text = check.mask(n.text or "").strip()
        if text and (line := _line(n.kind, text)) in memo:  # 처음 적을 때 고객 말로 확인한 줄
            pass
        else:
            quote = check.mask(n.quote or "").strip()
            if not quote or _squash(quote) not in whole:
                continue
            text = text or quote
            line = _line(n.kind, quote if _made_up(text, customer) else text)
        if line not in out:
            out.append(line)
    kinds = {x.partition(":")[0] for x in out}
    out += [x for x in memo if x.partition(":")[0] not in kinds and x not in out]
    return tuple(out[:NOTES])


def _numbers(text: str) -> set[str]:
    return set(NUMBER.findall(THOUSANDS.sub("", text)))  # '1,500'과 '1500'은 같은 숫자


def _made_up(said: str, known: str) -> bool:
    """고객 말 · 지난 대화에 없는 숫자가 있으면 지어낸 것으로 본다."""
    return bool(_numbers(said) - _numbers(known))


def _ask_text(text: str, said: str, known: str) -> str:
    """나눈 물음 글. 비었거나 지어낸 숫자가 있으면 이번 말 전체(said)로 답하게 한다."""
    t = check.mask(text or "").strip()[:TEXT_MAX]
    return said if not t or _made_up(t, known) else t


def _own_words(asks: list[Ask], text: str) -> list[Ask]:
    """새 질문의 나눈 물음마다 고객이 쓴 마디를 넘긴다. 풀어 쓴 글은 마디를 고르는 데만 쓴다.

    마디가 하나뿐이거나 맞는 마디가 없으면 고객 말 전체.
    """
    pieces = parts_of(text) if len(asks) > 1 else []
    out = []
    for a in asks:
        best = max(pieces, key=lambda p: _near(p, a), default=None)
        said = best if best is not None and _near(best, a) > (0, 0) else text
        out.append(a.model_copy(update={"text": said}))
    return out


def _near(piece: str, ask: Ask) -> tuple[int, int]:
    named = sum(1 for t in ask.trades if BY_CODE[t].pattern.search(piece))
    return named, len(set(bm25.grams(piece)) & set(bm25.grams(ask.text)))
