"""불 · 가스 질문의 정해 둔 안전 글. 어느 길로 답하든(규칙 · LLM · 되묻기 · 여러 공종 · 범위 밖) 답 맨 앞에 둔다.

LLM 판정 · 검사와 상관없이 코드가 붙여요. 다른 글은 바꾸지 않아요.
"""

import re

from app.agent.v3 import templates
from app.agent.v3.schemas import AgentAnswer

_FUEL = r"(?:휘발유|시너|신나|등유|경유(?!\s*난로)|희석제|LPG|부탄\s*가스)"
DANGER = re.compile(
    rf"{_FUEL}.{{0,14}}(?:흘|쏟|엎|부었|떨어|누출|냄새|새(?:요|는|고|어|나|서)|샜|샌)"
    rf"|(?:흘린|쏟은|엎지른|엎질러진|엎은|새는|샌)\s*{_FUEL}"
    r"|(?:도시\s*)?가스(?!\s*(?:보일러|레인지|렌지|비))\s*(?:가|는|도)?\s*(?:새(?:요|는|고|어|나)|샌|샜|샙|누출|냄새)"
)
TEXT = (
    "먼저 창문을 열어 환기하고 불 · 전기 스위치 · 보일러를 켜지 마세요. "
    "냄새가 심하거나 불이 날 것 같으면 밖으로 나가 119에 신고하세요."
)


def first(ans: AgentAnswer, question: str) -> AgentAnswer:
    if not DANGER.search(question or ""):
        return ans
    sec = templates.section([TEXT], route=ans.trace.route)
    return ans.model_copy(update={"sections": [sec, *ans.sections], "failed": False})
