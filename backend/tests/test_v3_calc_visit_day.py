"""채팅 실측 요청의 날짜 계산(calc.visit_day). 오늘은 2026-12-03(목)으로 고정, 공휴일은 넘긴 데이터만."""

from datetime import date

import pytest

from app.calc.visit_day import When, days_of, halves_in, nearest, quick, span, why_not

TODAY = date(2026, 12, 3)  # 목요일
XMAS = date(2026, 12, 25)
HOL = {XMAS}


def d(m: int, day: int, y: int = 2026) -> date:
    return date(y, m, day)


@pytest.mark.parametrize(
    ("w", "want"),
    [
        (When("offset", days=0), [d(12, 3)]),
        (When("offset", days=1), [d(12, 4)]),
        (When("offset", days=2), [d(12, 5)]),
        (When("offset", days=14), [d(12, 17)]),
        # 그냥 '토요일'은 오늘 뒤 첫 토요일, 오늘과 같은 요일이면 다음 주
        (When("weekday", weekdays=(5,)), [d(12, 5)]),
        (When("weekday", weekdays=(3,)), [d(12, 10)]),
        # 한 주는 월요일부터
        (When("weekday", weekdays=(5,), week=0), [d(12, 5)]),
        (When("weekday", weekdays=(5,), week=1), [d(12, 12)]),
        (When("weekday", weekdays=(0,), week=2), [d(12, 14)]),
        (When("weekday", weekdays=(1,), week=0), [d(12, 1)]),  # 이번 주 화요일은 지난 날
        (When("weekday", weekdays=(5, 1), week=1), [d(12, 8), d(12, 12)]),
        (When("weekend"), [d(12, 5), d(12, 6)]),
        (When("weekend", week=1), [d(12, 12), d(12, 13)]),
        (When("week", week=1, workdays=True), [d(12, 7), d(12, 8), d(12, 9), d(12, 10), d(12, 11)]),
        (When("date", month=12, day=9), [d(12, 9)]),
        (When("date", year=2027, month=1, day=5), [d(1, 5, 2027)]),
        # 달만 말한 날짜: 한 달 안으로 지난 날은 지난 날, 더 지났으면 다음 해
        (When("date", month=11, day=20), [d(11, 20)]),
        (When("date", month=1, day=5), [d(1, 5, 2027)]),
        # 날만 말하면 이번 달, 지났으면 다음 달
        (When("date", day=10), [d(12, 10)]),
        (When("date", day=3), [d(12, 3)]),
        (When("date", day=1), [d(1, 1, 2027)]),
        # 없는 날짜
        (When("date", year=2026, month=2, day=30), []),
        (When("date", month=2, day=30), []),
    ],
)
def test_days_of_counts_the_words(w, want):
    assert days_of(w, TODAY) == want


def test_bare_weekend_on_sunday_is_next_weekend():
    assert days_of(When("weekend"), d(12, 6)) == [d(12, 12), d(12, 13)]
    assert days_of(When("weekend"), d(12, 5)) == [d(12, 5), d(12, 6)]  # 토요일엔 오늘 · 내일


def test_day_only_rolls_over_short_months():
    assert days_of(When("date", day=31), date(2027, 2, 10)) == [date(2027, 3, 31)]
    assert days_of(When("date", day=31), date(2027, 4, 10)) == [date(2027, 5, 31)]


def test_holidays_stay_for_one_day_words_and_leave_ranges():
    assert days_of(When("date", month=12, day=25), TODAY, HOL) == [XMAS]
    assert days_of(When("offset", days=22), TODAY, HOL) == [XMAS]
    assert days_of(When("weekday", weekdays=(4,), week=3), TODAY, HOL) == [XMAS]
    week = days_of(When("week", week=3), TODAY, HOL)
    assert XMAS not in week and len(week) == 6
    assert XMAS not in days_of(When("week", week=3, workdays=True), TODAY, HOL)
    every = days_of(When("any"), TODAY, HOL)
    assert XMAS not in every and len(every) == 63 - 1
    work = days_of(When("any", workdays=True), TODAY, HOL)
    assert work and all(x.weekday() < 5 for x in work) and XMAS not in work


def test_span_and_why_not():
    assert span(TODAY) == (d(12, 4), d(2, 4, 2027))
    assert why_not(d(12, 2), TODAY) == "past"
    assert why_not(TODAY, TODAY) == "today"
    assert why_not(d(12, 4), TODAY) is None
    assert why_not(d(2, 4, 2027), TODAY) is None
    assert why_not(d(2, 5, 2027), TODAY) == "far"


def test_halves_in_keeps_day_order_and_am_first():
    free = {d(12, 5): ["pm", "am"], d(12, 4): ["pm"]}
    assert halves_in(free, [d(12, 5), d(12, 4), d(12, 9)]) == [
        (d(12, 4), "pm"),
        (d(12, 5), "am"),
        (d(12, 5), "pm"),
    ]
    assert halves_in(free, [d(12, 5)], "am") == [(d(12, 5), "am")]
    assert halves_in(free, [d(12, 9)]) == []


def test_nearest_skips_holidays_and_returns_date_order():
    free = {d(12, 4): ["am"], d(12, 8): ["am", "pm"], d(12, 10): ["pm"], XMAS: ["am"]}
    assert nearest(free, d(12, 24), 2, HOL) == [(d(12, 8), "am"), (d(12, 10), "pm")]
    assert nearest(free, d(12, 24), 1) == [(XMAS, "am")]
    assert nearest(free, d(12, 4), 3, HOL, "pm") == [(d(12, 8), "pm"), (d(12, 10), "pm")]


def test_quick_picks_skip_holidays_and_repeat_no_slot():
    free = {d(12, 4): ["am", "pm"], d(12, 5): ["pm"], d(12, 8): ["am"], XMAS: ["am"]}
    # 공사 시작 희망일 1.14 − 20일 = 12.25(공휴일) → 가장 가까운 12.8 오전. 다음 주 평일도 12.8 오전이라 한 번만
    got = quick(free, TODAY, HOL, work_start=d(1, 14, 2027))
    assert got == {
        "earliest": (d(12, 4), "am"),
        "recommend": (d(12, 8), "am"),
        "weekend": (d(12, 5), "pm"),
    }
    assert "recommend" not in quick(free, TODAY, HOL)
    assert quick({XMAS: ["am"]}, TODAY, HOL) == {}
    assert quick({}, TODAY) == {}


def test_quick_weekend_takes_the_next_half_when_earliest_took_the_first():
    free = {d(12, 5): ["am", "pm"], d(12, 7): ["am"]}
    assert quick(free, TODAY) == {
        "earliest": (d(12, 5), "am"),
        "weekend": (d(12, 5), "pm"),
        "next_week": (d(12, 7), "am"),
    }
