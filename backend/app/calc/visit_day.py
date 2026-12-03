"""채팅 실측 요청의 날짜. DB · HTTP · 시계를 모른다: 오늘은 인자로, 공휴일은 데이터로 받는다.

- 고객 날짜 말은 에이전트가 정해 둔 꼴(When)로 읽어 넘기고, 날짜는 여기서만 센다.
- 한 주는 월요일부터. '이번 주 토요일'은 이 주의 토요일, 그냥 '토요일'은 오늘 뒤 첫 토요일.
- 실측은 내일부터 SPAN_MAX일 안에서 잡는다(요청 희망 기간과 같다).
- 한 날을 가리키는 말(내일 · 12월 6일 · 토요일)은 공휴일도 그대로 두고, 기간 말(주말 · 다음 주 · 아무 때나)과
  평일은 공휴일을 뺀다. 되물을 때 빠른 선택도 공휴일은 고르지 않는다.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from app.calc import slots
from app.calc.slots import HALVES, SPAN_MAX, Half

Kind = Literal["offset", "date", "weekday", "weekend", "week", "any"]
Why = Literal["past", "today", "far"]
RANGES = ("weekend", "week", "any")
PAST_DAYS = 31  # 이만큼 안 지난 날짜(12월 1일)는 지난 날, 더 지났으면(1월 5일) 다음 해로 본다
QUICK = ("earliest", "recommend", "weekend", "next_week")
type Free = Mapping[date, Collection[Half]]  # 날 → 빈 반나절
type Slot = tuple[date, Half]


@dataclass(frozen=True)
class When:
    """고객 날짜 말의 꼴."""

    kind: Kind
    days: int = 0  # offset: 오늘에서 며칠 뒤(내일 1 · 모레 2)
    year: int = 0  # date: 0이면 가까운 쪽
    month: int = 0  # date: 0이면 이번 달 · 다음 달 중 오늘부터
    day: int = 0
    weekdays: tuple[int, ...] = ()  # weekday: 월 0 ~ 일 6
    week: int | None = None  # 이번 주 0 · 다음 주 1 · 다다음 주 2. None이면 오늘 뒤 첫
    workdays: bool = False  # 평일만(주말 · 공휴일 빼기)
    first: bool = False  # 가장 빠른 날


def span(today: date) -> tuple[date, date]:
    """실측을 잡을 수 있는 날: 내일 ~ 내일 + SPAN_MAX일."""
    start = today + timedelta(days=1)
    return start, start + timedelta(days=SPAN_MAX)


def _monday(today: date, week: int) -> date:
    return today - timedelta(days=today.weekday()) + timedelta(weeks=week)


def _make(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _date(w: When, today: date) -> date | None:
    if w.year:
        return _make(w.year, w.month, w.day)
    if w.month:
        d = _make(today.year, w.month, w.day)
        if d is not None and d < today - timedelta(days=PAST_DAYS):
            d = _make(today.year + 1, w.month, w.day)
        return d
    y, m = today.year, today.month
    for _ in range(2):  # 이번 달에 지났거나 없는 날이면 다음 달
        d = _make(y, m, w.day)
        if d is not None and d >= today:
            return d
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return None


def _weekday(today: date, wd: int, week: int | None) -> date:
    if week is None:
        return today + timedelta(days=(wd - today.weekday() - 1) % 7 + 1)
    return _monday(today, week) + timedelta(days=wd)


def days_of(w: When, today: date, holidays: Collection[date] = ()) -> list[date]:
    """날짜 말이 가리키는 날(이른 순). 지난 날 · 먼 날도 그대로 둔다(까닭은 why_not)."""
    if w.kind == "offset":
        out = [today + timedelta(days=w.days)]
    elif w.kind == "date":
        d = _date(w, today)
        out = [d] if d is not None else []
    elif w.kind == "weekday":
        out = [_weekday(today, x, w.week) for x in w.weekdays]
    elif w.kind == "any":
        start, end = span(today)
        out = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    else:  # weekend · week. 그냥 '주말'은 이번 주말(일요일이면 다음 주말)
        week = w.week if w.week is not None else int(w.kind == "weekend" and today.weekday() == 6)
        first = _monday(today, week) + timedelta(days=5 if w.kind == "weekend" else 0)
        out = [first + timedelta(days=n) for n in range(2 if w.kind == "weekend" else 7)]
    if w.workdays:
        out = [d for d in out if d.weekday() < 5]
    if w.workdays or w.kind in RANGES:
        out = [d for d in out if d not in holidays]
    return sorted(set(out))


def why_not(day: date, today: date) -> Why | None:
    """실측을 잡을 수 없는 까닭: past 지난 날 · today 오늘 · far 너무 먼 날. 잡을 수 있으면 None."""
    start, end = span(today)
    if day < today:
        return "past"
    if day < start:
        return "today"
    return "far" if day > end else None


def halves_in(free: Free, days: Collection[date], half: Half | None = None) -> list[Slot]:
    """days 가운데 빈 반나절(이른 날 · 오전 먼저). half를 주면 그 반나절만."""
    return [
        (d, h)
        for d in sorted(set(days))
        for h in HALVES
        if h in free.get(d, ()) and half in (None, h)
    ]


def nearest(
    free: Free, around: date, n: int, holidays: Collection[date] = (), half: Half | None = None
) -> list[Slot]:
    """around에 가까운 빈 반나절 n개를 날 순으로(가깝기가 같으면 이른 날 · 오전 먼저). 공휴일은 뺀다."""
    got = halves_in({d: hs for d, hs in free.items() if d not in holidays}, free, half)
    got.sort(key=lambda x: (abs((x[0] - around).days), x[0], HALVES.index(x[1])))
    return sorted(got[:n], key=lambda x: (x[0], HALVES.index(x[1])))


def quick(
    free: Free, today: date, holidays: Collection[date] = (), work_start: date | None = None
) -> dict[str, Slot]:
    """날짜를 말하지 않았을 때 빠른 선택. 공휴일은 고르지 않고 같은 반나절은 한 번만.

    earliest 가장 이른 빈 반나절 · recommend 공사 시작 희망일 − 20일에 가장 가까운 것(slots.recommend) ·
    weekend 이번 주말(일요일이면 다음 주말) · next_week 다음 주 평일. 주말 · 다음 주는 앞에서 고른 반나절을
    건너뛴 가장 이른 것.
    """
    open_ = {d: hs for d, hs in free.items() if d not in holidays and hs}
    out: dict[str, Slot] = {}

    def put(key: str, got: list[Slot]) -> None:
        """앞 칩이 고른 반나절은 건너뛰고 다음 빈 반나절."""
        if x := next((x for x in got if x not in out.values()), None):
            out[key] = x

    put("earliest", halves_in(open_, open_)[:1])
    if work_start is not None:
        days = [
            slots.DayOpen(d, int("am" in hs), int("pm" in hs)) for d, hs in sorted(open_.items())
        ]
        p = slots.recommend(work_start, days)
        put("recommend", [(p.day, p.half)] if p else [])
    for key, w in (
        ("weekend", When("weekend")),
        ("next_week", When("week", week=1, workdays=True)),
    ):
        put(key, halves_in(open_, days_of(w, today, holidays)))
    return out
