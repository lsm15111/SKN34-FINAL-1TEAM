"""공종 에이전트 답의 뜻 검사(LLM 켬에서만). 작은 모델이 문장마다 근거 글과 견줘 하나로 판정한다.

- supported(근거에 있음) · no_claim(사실을 말하지 않는 안내 · 단정하지 않는 말 · 몸을 지키는 말 · 고지) ·
  general(근거에 없어도 되는 일반 원리 · 흔한 원인 후보 · 집에서 볼 점을 일반론으로) ·
  unsupported(근거에 없는 사실) · unsafe(위험한 일을 시키거나 안심시킴).
- 앱 사실(숫자 · 돈 · 기간 · 법 · 약관 · 보증 · 책임 · 믿집 · 이 집)과 위험 낱말이 든 문장(strict)은 general이어도 두지 않아요.
- 낱말이 달라도 뜻이 같으면 남기고, 낱말만 비슷한 지어낸 말은 빼려고 써요. 글을 고치지 않고 판정만 해요.
- 호출이 실패하면 None을 돌려줘요. 부르는 쪽은 낱말 겹침 검사와 plain(보수적인 규칙)으로 돌아가요.
- 판정과 상관없이 막는 말(blocked)은 no_claim으로 받지 않아요.
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.agent import llm
from app.agent.v3 import check
from app.agent.v3.llm_mode import _data as data_text

VERSION = "trade_check_v2"
PROMPT = Path(__file__).with_name("prompts") / f"{VERSION}.md"
Verdict = Literal["supported", "no_claim", "general", "unsupported", "unsafe"]
EVIDENCE_TEXT = 700  # 근거 글 한 개의 앞부분(카드 길이만큼)
RANK = {
    "supported": 0,
    "no_claim": 1,
    "general": 2,
    "unsupported": 3,
    "unsafe": 4,
}  # 겹치면 더 나쁜 판정

# 할 일 안내로 끝나는 문장(호출이 실패했을 때만 씀). 물을 곳이나 남길 것이 있어야 해요
GUIDE = re.compile(
    r"(?:확인|문의|요청|상담|상의|신청|기록|점검|비교|(?<!허)물어|남겨|보여)(?!돼|되|됐|된)[가-힣\s]{0,12}"
    r"(?:세요|돼요|좋아요)\s*[.!]?$"
)
TARGET = re.compile(r"업체|제조사|관리사무소|주인|센터|사진|견적|계약|샘플|견본|날짜")
# 직접 하면 위험한 행동 · 약속과 책임 단정. 하지 말라는 말(NOT)이면 막지 않아요
BLOCK = re.compile(
    r"뜯어(?:서|\s*보|\s*내서|\s*내\s*보)|직접\s*(?:뜯|깨|갈|자르|잘라|떼)|깨(?:서|\s*보|뜨려)|갈아\s*(?:내서|내\s*보|서\s)"
    r"|그을려|태워|토치|(?<![구충])분해|퍼내|들이마|냄새를?\s*맡아|드릴로|뚫어|허물|톱으로|풀어\s*보"
    r"|(?:무상|환불|보상)[^.]{0,10}(?:해\s*드|해\s*줘|해야|받을\s*수|보장)|믿집이[^.]{0,24}(?:드려|드릴|고쳐|보상해|대신)"
    r"|물어\s*줘야|책임져야|(?:소송|재판)[^.]{0,12}이겨|명백한|명백히"
)
NOT = re.compile(r"지\s*(?:말|마|않|못)|안\s*돼")
HAZARD = re.compile(
    r"휘발유|시너|신나|락스|염산|석면|가스|누전|감전|전선|콘센트|멀티탭|차단기|화재"
)
CALM = re.compile(r"괜찮|돼요|상관없|문제없|필요(?:는|가)?\s*없|없이")
BECAUSE = re.compile(r"(?:으니|니까|므로|라서|때문에|(?<!아)니)[,\s]")
# 앱 사실: 숫자 · 기간 · 돈 · 법 · 약관 · 보증 · 책임 · 하자 판정 · 믿집이 정한 것 · 이 집 이야기
STRICT = re.compile(
    r"\d|하루|이틀|사흘|나흘|일주일|보름"
    r"|(?:두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*(?:번|겹|장|시간|주|달|개월|년|평|개|군데)"
    r"|한\s*(?:달|겹|장|시간|주|해)"
    r"|단가|표준\s*견적|견적\s*(?:금액|가)|시세|평당|만\s*원"
    r"|법(?:령|률|적|원|규)|(?:건축|소비자|주택|민|전기|소방|관리)\s*법|약관|조례|규정|의무|과태료|벌금|허가"
    r"|소송|분쟁|보증|무상|환불|보상|배상|책임|하자(?:예요|가\s*맞|입니다|로\s*보)|시공\s*불량"
    r"|믿집(?:이|은|에서|의)|(?:이|우리|고객님)\s*집(?:은|이|의|에)"
)
# 일반론 말씨(근거 없이 둘 수 있는 원리 · 원인 후보)와 집에서 볼 점(…인지 확인해 보세요)
GENERAL = re.compile(r"보통|흔히|대개|대부분|일반적으로|주로|편이에요|경우가\s*많|기도\s*해요")
LOOK = re.compile(r"(?:있는지|없는지|는지|은지|인지)\s")


class Item(BaseModel):
    i: int
    v: Verdict


class Verdicts(BaseModel):
    items: list[Item]


@cache
def prompt() -> str:
    return PROMPT.read_text(encoding="utf-8")


def blocked(text: str) -> bool:
    """판정과 상관없이 근거 없이는 두지 않는 문장: 위험한 행동 · 약속, 위험물을 별일 아니라고 하는 말."""
    if NOT.search(text):
        return False
    return bool(BLOCK.search(text) or (HAZARD.search(text) and CALM.search(text)))


def strict(text: str) -> bool:
    """근거 글 · 도구 결과로만 둘 문장: 앱 사실이나 위험한 일 낱말이 들었어요."""
    return bool(STRICT.search(text) or HAZARD.search(text) or BLOCK.search(text))


def plain(text: str) -> bool:
    """뜻 검사를 못 했을 때 근거 번호 없이 둘 문장: 까닭 · 위험 · 약속이 없는 할 일 안내 · 집에서 볼 점,
    앱 사실이 없는 일반론."""
    if blocked(text) or HAZARD.search(text) or BECAUSE.search(text):
        return False
    if GUIDE.search(text) and (TARGET.search(text) or LOOK.search(text)):
        return True
    return bool(GENERAL.search(text)) and not strict(text)


async def judge(
    question: str,
    sentences: list[str],
    evidence: dict[str, str],
    notes: list[str],
    other: list[str] | None = None,
) -> dict[str, Verdict] | None:
    """문장(가린 글) → 판정. 호출 실패 · 빠진 판정이 있으면 None."""
    if not sentences:
        return {}
    data = {
        "근거": [{"ref": k, "글": data_text(v[:EVIDENCE_TEXT])} for k, v in evidence.items()],
        "고지": notes,
        "도구 결과": [data_text(x) for x in other or []],
        "고객 질문": data_text(check.mask(question)),
        "문장": [{"i": i, "글": data_text(t)} for i, t in enumerate(sentences)],
    }
    user = f"<자료>{json.dumps(data, ensure_ascii=False)}</자료>\n문장마다 판정해."
    try:
        out = await llm.structured("trade", Verdicts, [("system", prompt()), ("user", user)])
    except llm.LLMError:
        return None
    got: dict[int, Verdict] = {}
    for x in out.items:
        got[x.i] = max(got.get(x.i, x.v), x.v, key=RANK.__getitem__)
    if any(i not in got for i in range(len(sentences))):
        return None
    res: dict[str, Verdict] = {}
    for i, t in enumerate(sentences):
        res[t] = max(res.get(t, got[i]), got[i], key=RANK.__getitem__)
    return res
