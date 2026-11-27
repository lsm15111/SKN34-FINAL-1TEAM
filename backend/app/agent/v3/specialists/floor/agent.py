"""바닥 상담 시작점.

- 기본 모드(LLM 꺼짐): run_common(규칙 기반 기본 응답)에 실측 때 볼 것을 더해요.
- LLM 모드: turn이 규칙 기반 기본 응답을 만든 뒤 run_llm을 불러 판단 루프(agent_loop)를 돌려요.
  실패하면 None을 돌려주고, turn은 기본 응답을 폴백으로 그대로 써요.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.agent.v3.agent_loop import Result
    from app.agent.v3.answer import KB, Part, Task
    from app.agent.v3.specialists import TradeRunner


def run(task: Task, kb: KB, run_common: TradeRunner) -> Part:
    return with_survey(run_common(task, kb))


def with_survey(part: Part) -> Part:
    """'우리 집 상태' 고지(MY_HOUSE) 뒤에 실측 때 업체가 보는 것(spec.survey)을 한 문장으로 붙여요."""
    from app.agent.v3 import templates
    from app.agent.v3.schemas import Sentence
    from app.agent.v3.trades import BY_CODE

    items = ", ".join(BY_CODE["floor"].survey)
    for sec in part.sections:
        if sec.source == "template" and any(x.text == templates.MY_HOUSE for x in sec.sentences):
            text = templates.SURVEY.format(items_reul=templates.josa(items, "을", "를"))
            sec.sentences.append(Sentence(text=text))
            break
    return part


async def loop(task: Task, kb: KB, free: Part) -> Result:
    from app.agent.v3 import agent_loop
    from app.agent.v3.specialists.floor import tools

    box = agent_loop.Toolbox(
        defs=tools.defs(), call=tools.call, state=tools.State, scope=tools.scope
    )
    return await agent_loop.run(task, kb, free, box)


async def run_llm(task: Task, kb: KB, free: Part) -> Part | None:
    return (await loop(task, kb, free)).part
