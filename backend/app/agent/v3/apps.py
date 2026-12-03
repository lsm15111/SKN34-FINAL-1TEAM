"""앱이 하는 일의 답: 이 집 업체 목록 보기 · 담을 업체 골라 주기.

- 업체 값은 chat 도구가 짧은 DB 세션으로 읽어 넘긴다(VendorFacts). 골라 주는 차례는 계산 엔진(vendor_score.pick).
- 담기는 고객이 카드 단추를 눌러야 한다. 금액은 카드에만 두고 답 글에 쓰지 않는다.
- 정해 둔 글이라 LLM으로 다시 쓰지 않는다.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from app.agent.v3 import templates
from app.agent.v3.answer import Part
from app.agent.v3.schemas import Choice, ProjectFacts, UiCard, VendorFacts
from app.agent.v3.trades import BY_CODE

KINDS = ("vendors", "pick_vendors")
# 단추로 다시 부를 때 Button.slot에 싣는다(관문 · 문맥 해석을 건너뛴다)
SLOT = {k: f"app.{k}" for k in KINDS}
BY_SLOT = {v: k for k, v in SLOT.items()}
SHOW = 3  # 목록 카드에 보일 곳 · 담기 자리(공정마다 3곳)

type VendorLookup = Callable[[str], Awaitable[VendorFacts | None]]


@dataclass(frozen=True)
class App:
    kind: str  # KINDS
    trades: tuple[str, ...] = ()


def _say(part: Part, lines: list[str], card: UiCard | None = None) -> None:
    part.add(
        templates.section(lines, title="[업체]", route="guide"),
        "\n".join([*lines, templates.ALLOWED]),
    )
    if card is not None:
        part.cards.append(card)


def _all(trade: str) -> Choice:
    return Choice(
        text=templates.APP_ALL.format(ko=BY_CODE[trade].ko), action="vendors", trade=trade
    )


async def answer(
    apps: Sequence[App], facts: ProjectFacts | None, load: VendorLookup | None
) -> Part:
    part = Part(route="guide")
    for app in dict.fromkeys(apps):
        await _one(part, app, facts, load)
    return part


async def _one(part: Part, app: App, facts: ProjectFacts | None, load: VendorLookup | None) -> None:
    if facts is None or load is None:
        start = Choice(text="기본 정보 넣기", action="start")
        _say(part, [templates.APP["no_project"]], UiCard(kind="next_step", choices=[start]))
        return
    asked = [t for t in app.trades if t in BY_CODE]
    trades = [t for t in asked if t in facts.trades]
    if asked and not trades:
        nxt = list(templates.NEXT.get(facts.stage, []))
        _say(
            part,
            [templates.APP["not_in"].format(ko=BY_CODE[asked[0]].ko)],
            UiCard(kind="next_step", choices=nxt) if nxt else None,
        )
        return
    if not trades and len(facts.trades) == 1:
        trades = list(facts.trades)
    if not trades:
        which = "which_pick" if app.kind == "pick_vendors" else "which_list"
        choices = [
            Choice(text=f"{BY_CODE[t].ko} 업체", route="guide", trade=t, slot=SLOT[app.kind])
            for t in facts.trades
        ]
        _say(part, [templates.APP[which]], UiCard(kind="choices", choices=choices))
        return
    for t in trades:
        got = await load(t)
        if got is None:
            _say(part, [templates.APP["failed"]], UiCard(kind="next_step", choices=[_all(t)]))
        elif app.kind == "pick_vendors":
            _pick(part, got)
        else:
            _list(part, got)


def _list(part: Part, vf: VendorFacts) -> None:
    ko = BY_CODE[vf.trade].ko
    rows = vf.vendors[:SHOW]
    if not rows:
        card = UiCard(kind="next_step", choices=[_all(vf.trade)])
        _say(part, [templates.APP["none"].format(ko=ko)], card)
        return
    card = UiCard(
        kind="vendors", title=f"{ko} 업체", trade=vf.trade, vendors=rows, choices=[_all(vf.trade)]
    )
    _say(part, [templates.APP["list"].format(ko=ko)], card)


def _pick(part: Part, vf: VendorFacts) -> None:
    ko = BY_CODE[vf.trade].ko
    if vf.left <= 0:
        mine = [v for v in vf.vendors if v.shortlisted][:SHOW]
        card = UiCard(
            kind="vendors", title=f"담은 {ko} 업체", trade=vf.trade, vendors=mine,
            choices=[_all(vf.trade)],
        )  # fmt: skip
        _say(part, [templates.APP["full"].format(ko=ko)], card)
        return
    if not vf.picks:
        line = templates.APP["no_pick" if vf.vendors else "none"].format(ko=ko)
        _say(part, [line], UiCard(kind="next_step", choices=[_all(vf.trade)]))
        return
    n = len(vf.picks)
    lines = [templates.APP["pick"].format(ko=ko, labels=" · ".join(vf.labels))]
    if vf.why:
        lines.append(vf.why)
    if n == vf.left < SHOW:
        lines.append(templates.APP["pick_left"].format(left=vf.left, n=n))
    lines.append(templates.APP["pick_ask"].format(n=n))
    card = UiCard(
        kind="vendor_pick", title=f"{ko} 업체 {n}곳", trade=vf.trade, vendors=vf.picks,
        choices=[_all(vf.trade)],
    )  # fmt: skip
    _say(part, lines, card)
