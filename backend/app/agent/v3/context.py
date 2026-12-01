"""문맥 해석(설정 AGENT_CONTEXT, LLM 모드에서만). 지난 대화를 보고 이번 말을 홀로 읽히는 질문으로 풀고 담당을 고른다.

- 작은 모델을 한 번 부른다. 실패 · 시간 초과 · 사람 말(인사 · 불만) · 알 수 없는 말이면 None을 돌려주고,
  turn은 지금 관문을 그대로 쓴다.
- 새 질문은 고객 말 그대로, 이어진 말만 풀어 쓴다. 풀어 쓴 글에 고객 말 · 지난 대화에 없는 숫자가 있으면 쓰지 않는다.
- 정책 표시(금액 · 하자 · 안전 …)는 고객 말과 풀어 쓴 글 둘 다에서 본다.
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
from app.agent.v3 import check, policy
from app.agent.v3.gate import NEED_PROJECT
from app.agent.v3.llm_mode import _data as data_text
from app.agent.v3.schemas import TEXT_MAX, GateResult, Route, View
from app.agent.v3.specialists import registered
from app.agent.v3.trades import BY_CODE, TRADE_CODES

VERSION = "context_v1"
PROMPT = Path(__file__).with_name("prompts") / f"{VERSION}.md"
MAX_SECONDS = 5
HISTORY = (
    40  # 읽어 올 지난 줄(고객 · 답 20번씩). 고객 말은 모두, 답은 마지막 몇 개의 앞부분만 보낸다
)
ANSWERS, ANSWER_TEXT = 3, 300
NUMBER = re.compile(r"\d+")


class Ask(BaseModel):
    text: str
    route: Literal["trade", "guide", "quote_explanation", "schedule", "out_of_scope", "ask_back"]
    trades: list[Literal[tuple(TRADE_CODES)]]  # type: ignore[valid-type]


class Reading(BaseModel):
    kind: Literal["new", "followup", "answer", "correction", "social"]
    standalone: str
    asks: list[Ask]


@dataclass(frozen=True)
class Read:
    text: str  # 담당에게 넘길 고객 말(이어진 말이면 풀어 쓴 글, 되물은 칸의 답이면 보기 이름)
    gate: GateResult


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


def _past(history: list[Turn]) -> list[dict[str, str]]:
    keep = [i for i, t in enumerate(history) if t.role == "assistant"][-ANSWERS:]
    out = []
    for i, t in enumerate(history):
        said = data_text(check.mask(t.text))
        if t.role == "user":
            out.append({"고객": said})
        elif i in keep:
            out.append({"앱": said[:ANSWER_TEXT]})
    return out


def _routed(out: Reading, has_project: bool) -> tuple[Route, list[str]] | None:
    """(길, 공종). 사람 말이거나 무엇을 묻는지 알 수 없으면 None(지금 관문이 정한다)."""
    asks = [a for a in out.asks if a.route != "ask_back"]
    asks = [a for a in asks if a.route != "out_of_scope"] or asks[:1]
    if out.kind == "social" or not asks:
        return None
    trades = list(dict.fromkeys(t for a in asks for t in a.trades))
    routes = list(dict.fromkeys(a.route for a in asks))
    if len(routes) > 1 or (len(asks) > 1 and len(trades) > 1):
        main = registered().get(trades[0]) if routes == ["trade"] else None
        if main is None or main.run_llm is None:
            return "multi", trades
        # 중심 공종에 판단 루프가 있으면 그 담당이 답하고 나머지 공종은 도구(handoff)로 맡겨요
    route: Route = routes[0]
    if route in NEED_PROJECT and not has_project:
        route = "guide"  # 내 견적 · 공정표가 없으면 가이드가 시작 순서로 안내해요(관문과 같음)
    if route in ("guide", "trade"):
        route = "trade" if trades else "guide"  # 공종이 분명하면 그 공종 담당이 답해요(관문과 같음)
    return route, [] if route == "out_of_scope" else trades


async def read(
    text: str,
    history: list[Turn],
    *,
    waiting: dict | None = None,
    view: View | None = None,
    has_project: bool = False,
) -> Read | None:
    """text는 가린 뒤의 고객 글, history는 이 대화의 지난 줄(오래된 것부터)."""
    slot = _slot(waiting)
    data = {
        "지난 대화": _past(history),
        "앱이 되물은 것": {"물음": slot.question, "보기": list(slot.options)} if slot else None,
        "보던 화면": view,
        "이번 말": data_text(text),
    }
    user = f"<자료>{json.dumps(data, ensure_ascii=False)}</자료>\n이번 말을 해석해."
    try:
        async with asyncio.timeout(MAX_SECONDS):
            out = await llm.structured("trade", Reading, [("system", prompt()), ("user", user)])
    except (llm.LLMError, TimeoutError):
        return None
    if out.kind == "answer" and slot and waiting:
        g = GateResult(
            route="trade", trades=[waiting["trade"]], policy=policy.policy_of(text),
            confidence=1.0, source="waiting",
        )  # fmt: skip
        return Read(option_of(waiting, text), g)
    got = _routed(out, has_project)
    if got is None:
        return None
    said = text if out.kind == "new" else check.mask(out.standalone).strip()[:TEXT_MAX]
    known = " ".join([text, *(t.text for t in history)])
    if not said or set(NUMBER.findall(said)) - set(NUMBER.findall(known)):
        said = text
    flags = list(dict.fromkeys([*policy.policy_of(text), *policy.policy_of(said)]))
    g = GateResult(route=got[0], trades=got[1], policy=flags, confidence=1.0, source="model")
    return Read(said, g)
