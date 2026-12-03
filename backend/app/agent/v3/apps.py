"""앱이 하는 일의 답: 이 집 업체 목록 보기 · 담을 업체 골라 주기 · 내 공사 바꾸기 확인 카드(changes) ·
실측 요청 확인 카드(visits).

- 업체 값은 chat 도구가 짧은 DB 세션으로 읽어 넘긴다(VendorFacts). 골라 주는 차례는 계산 엔진(vendor_score.pick).
- 목록 차례(리뷰 · 별점 · 답 빠른 순 · 가견적)와 지역은 고객 말에서 정해 둔 꼴로 읽는다.
- 담기는 고객이 카드 단추를 눌러야 한다. 금액은 카드에만 두고 답 글에 쓰지 않는다.
- 업체마다 상세 화면 단추(action=vendor)를 붙인다. 정해 둔 글이라 LLM으로 다시 쓰지 않는다.
"""

import re
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from typing import get_args

from app.agent.v3 import changes, templates, visits
from app.agent.v3.answer import Part
from app.agent.v3.schemas import Choice, ProjectFacts, UiCard, VendorFact, VendorFacts, VendorSort
from app.agent.v3.trades import BY_CODE
from app.shared.regions import SGG

LISTS = ("vendors", "pick_vendors")
KINDS = (*LISTS, changes.KIND, visits.KIND)
# 단추로 다시 부를 때 Button.slot에 싣는다(관문 · 문맥 해석을 건너뛴다). 바꾸기는 확인 카드 단추로만
SLOT = {**{k: f"app.{k}" for k in LISTS}, visits.KIND: visits.SLOT}
BY_SLOT = {v: k for k, v in SLOT.items()}
SHOW = 3  # 목록 카드에 보일 곳 · 담기 자리(공정마다 3곳)
SORTS: tuple[str, ...] = get_args(VendorSort)
SORT_KO: dict[str, str] = {
    "estimate": "가견적 낮은 순",
    "reviews": "리뷰 많은 순",
    "rating": "별점 높은 순",
    "reply": "답이 빠른 순",
}
# 위에서 처음 맞는 차례. '일정 빠른 · 빨리 해 주는 곳'은 공사 날짜 자료가 없어 답이 빠른 순으로 본다
SORT_WORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("reviews", re.compile(r"(?:리뷰|후기)[^.?!]{0,8}(?:많|순)")),
    ("rating", re.compile(r"(?:별점|평점)[^.?!]{0,8}(?:높|좋|순)|(?:리뷰|후기|평|평가)[^.?!]{0,4}좋")),
    ("reply", re.compile(
        r"(?:답|응답|연락|답장|회신|일정|날짜|시작)[^.?!]{0,8}(?:빠르|빠른|빨리|급)"
        r"|빠른\s*(?:곳|데|업체)|빨리[^.?!]{0,6}(?:해\s*주|와\s*주|오는|되는)|급해"
    )),
    ("estimate", re.compile(r"싼|싸게|저렴|가성비|(?:가격|가견적|비용)[^.?!]{0,4}(?:낮|싼|적)")),
)  # fmt: skip
AREAS = frozenset(n for names in SGG.values() for n in names)
# '강남구'처럼 끝 글자까지 쓴 이름, 또는 두 글자 넘는 앞말 뒤에 '쪽 · 근처 · 지역'
_AREA_NAMES = sorted(AREAS, key=len, reverse=True)
_AREA_NEAR = re.compile(r"\s*(?:쪽|근처|지역|에\s*있는)")

type VendorLookup = Callable[[str, VendorSort], Awaitable[VendorFacts | None]]
# 공종 담당 도구(find_vendors)가 쓰는 업체 읽기. 턴이 담당을 부르는 동안만 걸어 둔다
LOOKUP: ContextVar[VendorLookup | None] = ContextVar("app_vendor_lookup", default=None)


@dataclass(frozen=True)
class App:
    kind: str  # KINDS
    trades: tuple[str, ...] = ()
    sort: VendorSort = "estimate"
    area: str = ""  # 시 · 군 · 구 이름(AREAS)
    wish: changes.Wish | None = None  # 내 공사 바꾸기: 고객 말에서 읽은 바꿀 것
    visit: visits.Wish | None = None  # 실측 요청: 고객 말 · 칩에서 읽은 것

    def value(self) -> str:
        """공정을 되물을 때 단추 값에 차례 · 지역을 싣는다."""
        return f"{self.sort}|{self.area}"


def from_button(kind: str, trade: str | None, value: str | None) -> App:
    if kind == visits.KIND:
        return App(kind, (trade,) if trade else (), visit=visits.from_value(value))
    sort, _, area = (value or "").partition("|")
    return App(
        kind,
        (trade,) if trade else (),
        sort if sort in SORTS else "estimate",  # type: ignore[arg-type]
        area if area in AREAS else "",
    )


def sort_of(text: str) -> VendorSort:
    return next((k for k, rx in SORT_WORDS if rx.search(text)), "estimate")  # type: ignore[return-value]


def area_of(text: str) -> str:
    """고객 말에 든 시 · 군 · 구 이름(긴 이름 먼저). 없으면 빈 글."""
    for name in _AREA_NAMES:
        if name in text:
            return name
    for name in _AREA_NAMES:
        stem = name[:-1]
        if len(stem) >= 2 and (i := text.find(stem)) >= 0 and _AREA_NEAR.match(text, i + len(stem)):
            return name
    return ""


def in_area(rows: list[VendorFact], area: str) -> tuple[list[VendorFact], bool]:
    """area에 있는 업체만. 그곳 업체가 없으면 (그대로, False)."""
    if not area:
        return rows, True
    got = [v for v in rows if v.sgg == area]
    return (got, True) if got else (rows, False)


def vendor_card(
    vf: VendorFacts, rows: list[VendorFact], *, kind: str = "vendors", title: str = ""
) -> UiCard:
    """업체 카드: 업체마다 상세 화면 단추 + 그 공정 업체 모두 보기."""
    details = [
        Choice(
            text=templates.APP_DETAIL.format(name=v.name),
            action="vendor",
            trade=vf.trade,
            value=str(v.vendor_id),
        )
        for v in rows
    ]
    return UiCard(
        kind=kind,  # type: ignore[arg-type]
        title=title,
        trade=vf.trade,
        vendors=rows,
        choices=[*details, _all(vf.trade)],
    )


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
    apps: Sequence[App],
    facts: ProjectFacts | None,
    load: VendorLookup | None,
    *,
    today: date | None = None,
    visit: visits.VisitLookup | None = None,
) -> Part:
    part = Part(route="guide")
    for app in dict.fromkeys(apps):
        if app.kind == visits.KIND:
            await visits.answer(part, app.visit or visits.Wish(), app.trades, facts, visit, today)
        else:
            await _one(part, app, facts, load)
    return part


async def _one(part: Part, app: App, facts: ProjectFacts | None, load: VendorLookup | None) -> None:
    if app.kind == changes.KIND:
        changes.answer(part, app.wish or changes.Wish(), app.trades, facts)
        return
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
            Choice(
                text=f"{BY_CODE[t].ko} 업체", route="guide", trade=t, slot=SLOT[app.kind],
                value=app.value(),
            )
            for t in facts.trades
        ]  # fmt: skip
        _say(part, [templates.APP[which]], UiCard(kind="choices", choices=choices))
        return
    for t in trades:
        got = await load(t, "estimate" if app.kind == "pick_vendors" else app.sort)
        if got is None:
            _say(part, [templates.APP["failed"]], UiCard(kind="next_step", choices=[_all(t)]))
        elif app.kind == "pick_vendors":
            _pick(part, got)
        else:
            _list(part, got, app.area)


def _list(part: Part, vf: VendorFacts, area: str = "") -> None:
    ko = BY_CODE[vf.trade].ko
    rows, found = in_area(vf.vendors, area)
    rows = rows[:SHOW]
    if not rows:
        card = UiCard(kind="next_step", choices=[_all(vf.trade)])
        _say(part, [templates.APP["none"].format(ko=ko)], card)
        return
    by = vf.sort != "estimate"
    lines = [
        templates.APP["list_by"].format(ko=ko, order=SORT_KO[vf.sort])
        if by
        else templates.APP["list"].format(ko=ko)
    ]
    if not found:
        lines.insert(0, templates.APP["area_none"].format(area=area, here=vf.area or "구"))
    if vf.sort == "reply":
        lines.append(templates.APP["reply_note"])
    title = f"{ko} 업체 · {SORT_KO[vf.sort]}" if by else f"{ko} 업체"
    _say(part, lines, vendor_card(vf, rows, title=title))


def _pick(part: Part, vf: VendorFacts) -> None:
    ko = BY_CODE[vf.trade].ko
    if vf.left <= 0:
        mine = [v for v in vf.vendors if v.shortlisted][:SHOW]
        _say(
            part,
            [templates.APP["full"].format(ko=ko)],
            vendor_card(vf, mine, title=f"담은 {ko} 업체"),
        )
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
    _say(part, lines, vendor_card(vf, vf.picks, kind="vendor_pick", title=f"{ko} 업체 {n}곳"))
