"""MCP tools (mcp_server/tools.py) against the in-memory fake database.

The tools are called as plain coroutines with an authenticated user in the
auth context (conftest.mcp_call); the HTTP/protocol layer is covered in
test_mcp_http.py."""

import datetime as dt

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from conftest import mcp_call
from mcp_server import tools as T

TODAY = dt.date.today()


def iso(d: dt.date) -> str:
    return d.isoformat()


def create(db_unused=None, user="user_a", **kw):
    kw.setdefault("text", "t")
    kw.setdefault("date", TODAY)
    return mcp_call(T.create_task, user=user, **kw)["task"]


def task_row(db, task_id):
    return next(t for t in db.tables["tasks"] if t["id"] == task_id)


# ---------------------------------------------------------------- pure helpers

@pytest.mark.parametrize("level,day,expected", [
    ("day", "2026-12-17", "2026-12-17"),
    ("week", "2026-12-17", "2026-12-14"),   # Thursday -> Monday
    ("week", "2026-12-20", "2026-12-14"),   # Sunday belongs to the week before
    ("week", "2026-12-14", "2026-12-14"),
    ("month", "2026-12-31", "2026-12-01"),
    ("quarter", "2026-12-31", "2026-10-01"),
    ("quarter", "2026-01-01", "2026-01-01"),
    ("quarter", "2026-06-30", "2026-04-01"),
    ("year", "2026-07-15", "2026-01-01"),
])
def test_anchor(level, day, expected):
    assert T.anchor(level, dt.date.fromisoformat(day)).isoformat() == expected


def test_level_mapping_round_trip():
    for level in ("day", "week", "month", "quarter", "year"):
        scope, weekly = T.level_columns(level)
        assert T.level_of({"scope": scope, "is_weekly_objective": weekly}) == level


def test_tools_require_authentication(db):
    import asyncio
    with pytest.raises(ToolError, match="Not authenticated"):
        asyncio.run(T.list_projects())


def test_all_tools_registered_with_annotations(db):
    import asyncio
    tools = {t.name: t for t in asyncio.run(T.mcp.list_tools())}
    assert set(tools) == {
        "get_overview", "list_tasks", "search_tasks", "list_projects", "list_trash",
        "export_markdown", "create_task", "update_task", "complete_task", "delete_task",
        "restore_task", "run_rollover", "create_project", "update_project", "delete_project",
    }
    for name in ("get_overview", "list_tasks", "search_tasks", "list_projects", "list_trash", "export_markdown"):
        assert tools[name].annotations.read_only_hint is True
    for name in ("delete_task", "delete_project"):
        assert tools[name].annotations.destructive_hint is True
    assert tools["create_task"].annotations.read_only_hint is False


# ---------------------------------------------------------------- create_task

def test_create_day_task_defaults(db):
    t = create(text="  Milch kaufen  ", date=dt.date(2026, 12, 17))
    assert t["text"] == "Milch kaufen"
    assert (t["date"], t["level"], t["priority"], t["position"]) == ("2026-12-17", "day", "none", 0)
    row = task_row(db, t["id"])
    assert row["user_id"] == "user_a" and row["scope"] == "day" and row["is_weekly_objective"] is False


@pytest.mark.parametrize("level,stored,scope,weekly", [
    ("week", "2026-12-14", "day", True),
    ("month", "2026-12-01", "month", False),
    ("quarter", "2026-10-01", "quarter", False),
    ("year", "2026-01-01", "year", False),
])
def test_create_anchors_period_tasks(db, level, stored, scope, weekly):
    out = mcp_call(T.create_task, text="x", date=dt.date(2026, 12, 17), level=level)
    assert out["task"]["date"] == stored and out["task"]["level"] == level
    assert stored in out["note"]
    row = task_row(db, out["task"]["id"])
    assert (row["scope"], row["is_weekly_objective"]) == (scope, weekly)


def test_create_has_no_note_when_date_is_the_anchor(db):
    out = mcp_call(T.create_task, text="x", date=dt.date(2026, 12, 1), level="month")
    assert "note" not in out


def test_create_appends_per_cell(db):
    d = dt.date(2026, 12, 14)  # a Monday: day cell and week cell share the date
    a = create(date=d)
    b = create(date=d)
    w = create(date=d, level="week")
    other_user = create(date=d, user="user_b")
    assert (a["position"], b["position"], w["position"], other_user["position"]) == (0, 1, 0, 0)


def test_create_with_all_fields(db):
    p = mcp_call(T.create_project, name="Uni", color="blue")["project"]
    t = create(text="Klausur", date=dt.date(2026, 12, 17), project="uni", priority="high",
               deadline=dt.date(2026, 12, 20), description="Kapitel 1-4",
               repeat_unit="week", repeat_every=2, repeat_until=dt.date(2027, 3, 1))
    assert t["project_id"] == p["id"] and t["project"] == "Uni"
    assert t["priority"] == "high" and t["deadline"] == "2026-12-20"
    assert t["description"] == "Kapitel 1-4"
    assert t["repeat"] == {"every": 2, "unit": "week", "until": "2027-03-01"}
    assert task_row(db, t["id"])["repeat_anchor"] == "2026-12-17"


def test_create_validation_errors(db):
    with pytest.raises(ToolError, match="empty"):
        create(text="   ")
    with pytest.raises(ToolError, match="need repeat_unit"):
        create(repeat_every=3)
    with pytest.raises(ToolError, match="Only day tasks can repeat"):
        create(level="week", repeat_unit="week")
    with pytest.raises(ToolError, match="repeat_until"):
        create(date=dt.date(2026, 12, 17), repeat_unit="day", repeat_until=dt.date(2026, 12, 1))
    assert db.tables["tasks"] == []


# ---------------------------------------------------------------- projects

def test_project_resolution_by_id_name_and_errors(db):
    uni = mcp_call(T.create_project, name="Uni")["project"]
    mcp_call(T.create_project, name="SICK")
    assert create(project=uni["id"])["project_id"] == uni["id"]
    assert create(project="  UNI ")["project_id"] == uni["id"]
    with pytest.raises(ToolError, match=r"Unknown project 'Arbeit'. Active projects: SICK, Uni"):
        create(project="Arbeit")
    mcp_call(T.create_project, name="uni")
    with pytest.raises(ToolError, match="ambiguous"):
        create(project="Uni")


def test_deleted_project_is_found_only_when_no_active_match(db):
    old = mcp_call(T.create_project, name="Alt")["project"]
    mcp_call(T.delete_project, project="Alt")
    assert create(project="Alt")["project_id"] == old["id"]
    new = mcp_call(T.create_project, name="Alt")["project"]
    assert create(project="Alt")["project_id"] == new["id"]


def test_projects_are_isolated_between_users(db):
    p = mcp_call(T.create_project, name="Geheim", user="user_b")["project"]
    with pytest.raises(ToolError, match="Unknown project"):
        create(project=p["id"])
    with pytest.raises(ToolError, match="Unknown project"):
        create(project="Geheim")


def test_project_crud(db):
    p = mcp_call(T.create_project, name="Uni", color="blue")["project"]
    assert p == {"id": p["id"], "name": "Uni", "color": "blue", "deleted": False}
    p = mcp_call(T.update_project, project="Uni", name="Studium")["project"]
    assert (p["name"], p["color"]) == ("Studium", "blue")
    p = mcp_call(T.update_project, project=p["id"], clear_color=True)["project"]
    assert p["color"] is None
    with pytest.raises(ToolError, match="Nothing to change"):
        mcp_call(T.update_project, project="Studium")
    with pytest.raises(ToolError, match="both set and cleared"):
        mcp_call(T.update_project, project="Studium", color="red", clear_color=True)
    with pytest.raises(ToolError, match="empty"):
        mcp_call(T.update_project, project="Studium", name="   ")
    assert mcp_call(T.delete_project, project="Studium")["project"]["deleted"] is True
    assert mcp_call(T.list_projects) == {"projects": []}
    listed = mcp_call(T.list_projects, include_deleted=True)["projects"]
    assert [x["name"] for x in listed] == ["Studium"]


# ---------------------------------------------------------------- list / search

def test_list_tasks_filters_and_sorting(db):
    mcp_call(T.create_project, name="Uni")
    a = create(text="a", date=dt.date(2026, 12, 15), project="Uni")
    b = create(text="b", date=dt.date(2026, 12, 14))
    w = create(text="w", date=dt.date(2026, 12, 16), level="week")
    m = create(text="m", date=dt.date(2026, 12, 5), level="month")
    mcp_call(T.complete_task, task_id=b["id"])
    create(text="other", date=dt.date(2026, 12, 15), user="user_b")

    out = mcp_call(T.list_tasks, start=dt.date(2026, 12, 1), end=dt.date(2026, 12, 31))
    assert [t["text"] for t in out["tasks"]] == ["m", "b", "w", "a"]
    assert out["count"] == 4

    def texts(**kw):
        r = mcp_call(T.list_tasks, start=dt.date(2026, 12, 1), end=dt.date(2026, 12, 31), **kw)
        return [t["text"] for t in r["tasks"]]

    assert texts(level="week") == ["w"]
    assert texts(level="day") == ["b", "a"]
    assert texts(status="done") == ["b"]
    assert texts(status="open") == ["m", "w", "a"]
    assert texts(project="Uni") == ["a"]
    assert {a["id"], w["id"], m["id"]} <= {t["id"] for t in mcp_call(T.list_tasks, start=dt.date(2026, 12, 1), end=dt.date(2026, 12, 31))["tasks"]}


def test_list_tasks_range_validation(db):
    with pytest.raises(ToolError, match="before start"):
        mcp_call(T.list_tasks, start=dt.date(2026, 12, 2), end=dt.date(2026, 12, 1))
    with pytest.raises(ToolError, match="too large"):
        mcp_call(T.list_tasks, start=dt.date(2024, 1, 1), end=dt.date(2026, 12, 31))


def test_search_tasks(db):
    create(text="Zahnarzt anrufen", date=dt.date(2026, 11, 1))
    create(text="Einkauf", date=dt.date(2026, 12, 1), description="Milch, ZAHNpasta")
    done = create(text="zahnarzt Termin", date=dt.date(2026, 12, 10))
    mcp_call(T.complete_task, task_id=done["id"])
    create(text="Zahnarzt", user="user_b")

    out = mcp_call(T.search_tasks, query="zahn")
    assert [t["text"] for t in out["tasks"]] == ["zahnarzt Termin", "Einkauf", "Zahnarzt anrufen"]
    out = mcp_call(T.search_tasks, query="zahn", include_done=False)
    assert [t["text"] for t in out["tasks"]] == ["Einkauf", "Zahnarzt anrufen"]
    assert mcp_call(T.search_tasks, query="zahn", limit=1)["count"] == 1


def test_search_treats_wildcards_literally(db):
    create(text="100% fertig")
    create(text="1000 Dinge")
    create(text="a_b")
    create(text="axb")
    assert [t["text"] for t in mcp_call(T.search_tasks, query="100%")["tasks"]] == ["100% fertig"]
    assert [t["text"] for t in mcp_call(T.search_tasks, query="a_b")["tasks"]] == ["a_b"]


# ---------------------------------------------------------------- update_task

def test_update_simple_fields_and_clear(db):
    mcp_call(T.create_project, name="Uni")
    t = create(project="Uni", deadline=dt.date(2026, 12, 31), description="x")
    out = mcp_call(T.update_task, task_id=t["id"], text=" neu ", priority="medium")["task"]
    assert (out["text"], out["priority"], out["project"], out["deadline"]) == ("neu", "medium", "Uni", "2026-12-31")
    out = mcp_call(T.update_task, task_id=t["id"], clear=["project", "deadline", "description"])["task"]
    assert (out["project_id"], out["deadline"], out["description"]) == (None, None, "")


def test_update_conflicts_and_errors(db):
    t = create()
    with pytest.raises(ToolError, match="both set and cleared"):
        mcp_call(T.update_task, task_id=t["id"], deadline=dt.date(2026, 12, 31), clear=["deadline"])
    with pytest.raises(ToolError, match="Nothing to change"):
        mcp_call(T.update_task, task_id=t["id"])
    with pytest.raises(ToolError, match="No task with id"):
        mcp_call(T.update_task, task_id="nope", text="x")
    with pytest.raises(ToolError, match="No task with id"):
        mcp_call(T.update_task, task_id=t["id"], text="x", user="user_b")
    with pytest.raises(ToolError, match="empty"):
        mcp_call(T.update_task, task_id=t["id"], text="  ")


def test_update_move_date_appends_to_target_cell(db):
    target = dt.date(2026, 12, 20)
    create(date=target)
    create(date=target)
    t = create(date=dt.date(2026, 12, 17))
    out = mcp_call(T.update_task, task_id=t["id"], date=target)["task"]
    assert (out["date"], out["position"]) == ("2026-12-20", 2)
    # Same date again: no move, position unchanged.
    out = mcp_call(T.update_task, task_id=t["id"], date=target, text="y")["task"]
    assert out["position"] == 2


def test_update_change_level_anchors_date(db):
    t = create(date=dt.date(2026, 12, 17))
    out = mcp_call(T.update_task, task_id=t["id"], level="month")["task"]
    assert (out["level"], out["date"]) == ("month", "2026-12-01")
    row = task_row(db, t["id"])
    assert (row["scope"], row["is_weekly_objective"]) == ("month", False)
    out = mcp_call(T.update_task, task_id=t["id"], level="week", date=dt.date(2027, 1, 7))["task"]
    assert (out["level"], out["date"]) == ("week", "2027-01-04")
    out = mcp_call(T.update_task, task_id=t["id"], level="day")["task"]
    assert (out["level"], out["date"]) == ("day", "2027-01-04")
    assert task_row(db, t["id"])["is_weekly_objective"] is False


def test_update_level_of_repeating_task_requires_clearing_repeat(db):
    t = create(date=dt.date(2026, 12, 17), repeat_unit="week")
    with pytest.raises(ToolError, match="only day tasks can repeat"):
        mcp_call(T.update_task, task_id=t["id"], level="month")
    out = mcp_call(T.update_task, task_id=t["id"], level="month", clear=["repeat"])["task"]
    assert out["level"] == "month" and out["repeat"] is None


def test_update_repeat_rule(db):
    t = create(date=dt.date(2026, 12, 17))
    out = mcp_call(T.update_task, task_id=t["id"], repeat_unit="month", repeat_every=3)["task"]
    assert out["repeat"] == {"every": 3, "unit": "month", "until": None}
    out = mcp_call(T.update_task, task_id=t["id"], repeat_until=dt.date(2027, 12, 31))["task"]
    assert out["repeat"]["until"] == "2027-12-31"
    out = mcp_call(T.update_task, task_id=t["id"], clear=["repeat_until"])["task"]
    assert out["repeat"]["until"] is None
    out = mcp_call(T.update_task, task_id=t["id"], clear=["repeat"])["task"]
    assert out["repeat"] is None
    with pytest.raises(ToolError, match="need a repeat_freq"):
        mcp_call(T.update_task, task_id=t["id"], repeat_every=2)


# ---------------------------------------------------------------- complete / delete / restore

def test_complete_repeating_task_spawns_and_reopen_removes(db):
    t = create(text="Sport", date=TODAY, repeat_unit="day")
    out = mcp_call(T.complete_task, task_id=t["id"])
    assert out["task"]["done"] is True
    nxt = out["next_occurrence"]
    assert nxt["text"] == "Sport" and nxt["date"] == iso(TODAY + dt.timedelta(days=1))
    # Completing again is idempotent: no second successor.
    out = mcp_call(T.complete_task, task_id=t["id"])
    assert "next_occurrence" not in out
    assert len(db.tables["tasks"]) == 2
    out = mcp_call(T.complete_task, task_id=t["id"], done=False)
    assert out["task"]["done"] is False
    assert [r["id"] for r in db.tables["tasks"]] == [t["id"]]


def test_complete_via_update_task_reports_next_occurrence(db):
    t = create(date=TODAY, repeat_unit="week")
    out = mcp_call(T.update_task, task_id=t["id"], done=True)
    assert out["next_occurrence"]["date"] == iso(TODAY + dt.timedelta(weeks=1))


def test_complete_unknown_task(db):
    with pytest.raises(ToolError, match="No task with id"):
        mcp_call(T.complete_task, task_id="nope")


def test_delete_trash_restore_cycle(db):
    t = create(text="weg", priority="high", description="d")
    out = mcp_call(T.delete_task, task_id=t["id"])
    assert out == {"deleted": t["id"], "text": "weg", "restorable": True}
    assert db.tables["tasks"] == []
    trash = mcp_call(T.list_trash)["tasks"]
    assert [x["id"] for x in trash] == [t["id"]] and trash[0]["deleted_at"]
    restored = mcp_call(T.restore_task, task_id=t["id"])["task"]
    assert (restored["text"], restored["priority"], restored["description"]) == ("weg", "high", "d")
    assert mcp_call(T.list_trash)["tasks"] == []
    with pytest.raises(ToolError, match="in the trash"):
        mcp_call(T.restore_task, task_id=t["id"])
    with pytest.raises(ToolError, match="No task with id"):
        mcp_call(T.delete_task, task_id="nope")
    with pytest.raises(ToolError, match="No task with id"):
        mcp_call(T.delete_task, task_id=t["id"], user="user_b")


# ---------------------------------------------------------------- rollover / export / overview

def test_rollover(db):
    yesterday = TODAY - dt.timedelta(days=1)
    t = create(date=yesterday)
    assert mcp_call(T.run_rollover) == {"status": "done", "moved": 1}
    assert task_row(db, t["id"])["date"] == iso(TODAY)
    assert mcp_call(T.run_rollover) == {"status": "already_done", "moved": 0}


def test_export_markdown(db):
    mcp_call(T.create_project, name="Uni")
    create(text="Lernen", date=dt.date(2026, 12, 17), project="Uni", priority="high")
    md = mcp_call(T.export_markdown)
    assert md.startswith("# TodoMap Backup")
    assert "- [ ] Lernen (Priority: high) `[Uni]`" in md


def test_get_overview(db):
    today = dt.date(2026, 12, 16)  # Wednesday
    mcp_call(T.create_project, name="Uni")
    gone = mcp_call(T.create_project, name="Alt")["project"]
    mcp_call(T.delete_project, project=gone["id"])
    create(text="heute", date=today)
    create(text="morgen", date=today + dt.timedelta(days=1))
    create(text="naechste Woche", date=today + dt.timedelta(days=7))
    create(text="ueberfaellig", date=dt.date(2026, 12, 1))
    done_old = create(text="erledigt alt", date=dt.date(2026, 12, 1))
    mcp_call(T.complete_task, task_id=done_old["id"])
    create(text="frist", date=dt.date(2027, 1, 5), deadline=dt.date(2026, 12, 20))
    create(text="frist spaeter", date=dt.date(2027, 1, 5), deadline=dt.date(2027, 2, 20))
    create(text="wochenziel", date=today, level="week")
    create(text="monat", date=today, level="month")
    create(text="monat alt", date=dt.date(2026, 11, 3), level="month")
    create(text="quartal", date=today, level="quarter")
    create(text="jahr", date=today, level="year")
    create(text="fremd", date=today, user="user_b")

    o = mcp_call(T.get_overview, today=today)
    names = lambda key: [t["text"] for t in o[key]]  # noqa: E731
    assert o["today"] == "2026-12-16" and o["weekday"] == "Wednesday"
    assert o["week"] == {"start": "2026-12-14", "end": "2026-12-20", "iso_week": 51}
    assert names("today_tasks") == ["heute"]
    assert names("week_tasks") == ["heute", "morgen"]
    assert names("week_objectives") == ["wochenziel"]
    assert names("overdue") == ["ueberfaellig"]
    assert names("deadlines_next_14_days") == ["frist"]
    assert names("plans") == ["jahr", "quartal", "monat"]
    assert [p["name"] for p in o["projects"]] == ["Uni"]


def test_get_overview_defaults_to_server_date(db):
    assert mcp_call(T.get_overview)["today"] == iso(TODAY)
