"""채팅 확인 카드로 내 공사 바꾸기 (`POST /ai/turns`): 카드만으로는 안 바뀌고 [적용하기]를 눌러야 바뀐다.
취소 · 그사이 바뀜(409 stale) · 잠김 · v2 공사 · 위조 값 · 남의 공사 404 · 동시에 두 번. LLM 미사용 모드, LLM 호출 없음.
"""

import uuid
from decimal import Decimal

import pytest
from conftest import query
from helpers import signup, use
from v3_kb import repo_index

from app.agent.v3.templates import CHANGE
from tests.test_v3_ai_api import _at_once, _project, ask, done
from tests.test_v3_project_home import HOME


@pytest.fixture(autouse=True)
def repo_knowledge(monkeypatch):
    from app.knowledge import service as knowledge

    async def index(_s):
        return repo_index()

    monkeypatch.setattr(knowledge, "index", index)


def project(api, **over) -> str:
    r = api.post("/projects", json={**HOME, **over})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def here(pid: str) -> dict:
    return {"screen": "standard", "project_id": pid}


def card(api, pid: str, text: str, chat_id=None) -> tuple[dict, dict | None]:
    out = done(ask(api, text, context=here(pid), chat_id=chat_id))
    return out, next((c for c in out["answer"]["cards"] if c["kind"] == "confirm"), None)


def press(api, pid: str, choice: dict, chat_id=None):
    button = {k: choice[k] for k in ("route", "slot", "value")}
    return ask(api, choice["text"], context=here(pid), chat_id=chat_id, button=button)


def said(out: dict) -> list[str]:
    return [t for s in out["answer"]["sections"] for t in s["sentences"]]


def rev(api, pid: str) -> int:
    return api.get(f"/projects/{pid}").json()["rev"]


def test_card_changes_nothing_until_apply_is_pressed(api):
    use(api, signup(api))
    pid = project(api)
    out, c = card(api, pid, "내 공사 평수 32평으로 바꿔 줘")
    assert out["route"] == "guide" and rev(api, pid) == 1
    assert [r["cells"] for r in c["table"]["rows"]] == [
        ["면적", "69.4㎡ · 공급", "105.8㎡ · 공급(32평)"]
    ]
    apply, cancel = c["choices"]
    got = done(press(api, pid, cancel, out["chat_id"]))
    assert said(got) == [CHANGE["cancelled"]] and rev(api, pid) == 1
    got = done(press(api, pid, apply, out["chat_id"]))
    assert said(got) == [CHANGE["applied"], "면적: 105.8㎡ · 공급"]
    assert [x["action"] for x in got["answer"]["cards"][0]["choices"]] == ["standard", "plan"]
    p = api.get(f"/projects/{pid}").json()
    assert (p["rev"], Decimal(str(p["home"]["area_m2"])), p["home"]["area_basis"]) == (
        2,
        Decimal("105.8"),
        "supply",
    )
    assert api.get(f"/projects/{pid}/standard").json()["project_rev"] == 2  # 새로 계산해요
    # 같은 카드를 다시 누르면 그사이 바뀐 공사라 바꾸지 않아요
    again = done(press(api, pid, apply, got["chat_id"]))
    assert said(again) == [CHANGE["stale"]] and rev(api, pid) == 2
    texts = [r["text"] for r in query("select text from chat_messages order by created_at, id")]
    assert "적용하기" in texts and CHANGE["applied"] in "\n".join(texts)


def test_pressed_wallpaper_is_what_the_new_trade_gets(api):
    use(api, signup(api))
    pid = project(api, dobae=False, grade=None, floor="maru")
    out, c = card(api, pid, "도배 공정 추가해 줘")
    assert [x["text"] for x in c["choices"]] == ["실크로 적용하기", "합지로 적용하기", "취소"]
    silk = c["choices"][0]
    assert said(done(press(api, pid, silk, out["chat_id"])))[-1] == "도배 벽지: 실크"
    home = api.get(f"/projects/{pid}").json()["home"]
    assert (home["dobae"], home["grade"], home["floor"]) == (True, "basic", "maru")


def test_drop_and_add_keep_the_other_trade_as_it_was(api):
    use(api, signup(api))
    pid = project(api, floor="maru")
    out, c = card(api, pid, "마루 빼고 목공 몰딩 추가해 줘")
    done(press(api, pid, c["choices"][0], out["chat_id"]))
    home = api.get(f"/projects/{pid}").json()["home"]
    assert (home["floor"], home["mokgong"], home["grade"]) == (None, ["molding"], "basic")


def test_partial_floor_keeps_its_spaces_or_clears_them_when_dropped(api):
    use(api, signup(api))
    part = {"floor": "maru", "floor_scope": "partial", "floor_spaces": ["living", "kitchen"]}
    pid = project(api, **part)
    out, c = card(api, pid, "강마루를 데코타일로 바꿔 줘")
    done(press(api, pid, c["choices"][0], out["chat_id"]))
    home = api.get(f"/projects/{pid}").json()["home"]
    assert (home["floor"], home["floor_scope"], sorted(home["floor_spaces"])) == (
        "deco",
        "partial",
        ["kitchen", "living"],
    )
    out, c = card(api, pid, "마루 빼 줘")
    got = done(press(api, pid, c["choices"][0], out["chat_id"]))
    assert said(got)[0] == CHANGE["applied"]
    home = api.get(f"/projects/{pid}").json()["home"]
    assert (home["floor"], home["floor_scope"], home["floor_spaces"]) == (None, "full", [])


def test_locked_and_v2_projects_say_where_to_change(api):
    use(api, signup(api))
    pid = project(api)
    out, c = card(api, pid, "32평으로 바꿔 줘")
    query("update projects set locked_at = now() where id = $1", uuid.UUID(pid))
    got = done(press(api, pid, c["choices"][0], out["chat_id"]))
    assert said(got) == [CHANGE["locked"]] and rev(api, pid) == 1
    late, none = card(api, pid, "32평으로 바꿔 줘")
    assert said(late) == [CHANGE["locked"]] and none is None
    old = _project(api)  # 지금 화면 몸통(v2)으로 만든 공사
    out, none = card(api, old, "32평으로 바꿔 줘")
    assert said(out) == [CHANGE["old"]] and none is None
    button = {"route": "guide", "slot": "app.apply", "value": "area:105.8:supply@1"}
    got = done(ask(api, "적용하기", context=here(old), button=button))
    assert said(got) == [CHANGE["invalid"], CHANGE["old"]] and rev(api, old) == 1


@pytest.mark.parametrize(
    ("value", "lines"),
    [
        ("area:999:supply@1", [CHANGE["bad"]]),
        ("title:해킹@1", [CHANGE["bad"]]),
        (None, [CHANGE["bad"]]),
        ("area:84.0:supply@9", [CHANGE["stale"]]),
        (
            "drop:dobae@1",
            [CHANGE["invalid"], "하고 싶은 공사를 하나 이상 골라 주세요.", CHANGE["where"]],
        ),
    ],
)
def test_forged_or_unusable_values_change_nothing(api, value, lines):
    use(api, signup(api))
    pid = project(api)
    button = {"route": "guide", "slot": "app.apply", "value": value}
    got = done(ask(api, "적용하기", context=here(pid), button=button))
    assert said(got) == lines and rev(api, pid) == 1


def test_someone_elses_project_is_404_and_changes_nothing(api):
    me = signup(api)
    pid = project(api)
    _, c = card(api, pid, "32평으로 바꿔 줘")
    use(api, signup(api, "other@mitjip.test"))
    r = press(api, pid, c["choices"][0])
    assert r.status_code == 404
    use(api, me)
    assert rev(api, pid) == 1


def test_two_presses_at_once_change_the_project_once(api):
    use(api, signup(api))
    pid = project(api)
    _, c = card(api, pid, "32평으로 바꿔 줘")
    apply = c["choices"][0]
    got = _at_once(lambda: press(api, pid, apply), lambda: press(api, pid, apply))
    first = sorted(said(done(r))[0] for r in got)
    assert first == sorted([CHANGE["applied"], CHANGE["stale"]])
    assert rev(api, pid) == 2
