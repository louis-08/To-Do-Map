"""The TodoMap MCP tools.

Every tool resolves the signed-in user from the verified OAuth token and then
calls the existing REST router functions, so business rules (recurrence,
trash, project ownership, rollover) live in one place only. The tools add
what an AI client needs on top: one `level` parameter instead of the
scope/is_weekly_objective pair, automatic date anchoring, project lookup by
name, positions appended at the end of a cell, and compact output.

Planning levels (how the web app shows a task):

    level    stored as                                date anchor
    day      scope="day",   is_weekly_objective=false  the day itself
    week     scope="day",   is_weekly_objective=true   Monday of the week
    month    scope="month"                             1st of the month
    quarter  scope="quarter"                           1st of the quarter
    year     scope="year"                              1 January
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal, Optional

from fastapi import HTTPException
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field, ValidationError

from database import get_db
from models import ProjectCreate, ProjectUpdate, TaskCreate, TaskUpdate
from routers import projects as projects_router
from routers import rollover as rollover_router
from routers import tasks as tasks_router
from routers import trash as trash_router
from routers.export import _build_markdown

Level = Literal["day", "week", "month", "quarter", "year"]
Priority = Literal["none", "medium", "high"]
RepeatFreq = Literal["day", "week", "month", "year"]
ProjectColor = Literal["grey", "red", "amber", "green", "blue", "purple"]
Clearable = Literal["project", "deadline", "description", "repeat", "repeat_until"]

MAX_RANGE_DAYS = 800
SEARCH_LIMIT_MAX = 200

INSTRUCTIONS = """\
TodoMap is a calendar-based to-do app: every task belongs to a date on one \
planning level (day, week, month, quarter, year). There is no undated backlog.
- Start with get_overview to see today, this week, overdue tasks and projects.
- Dates are ISO (YYYY-MM-DD). The server date is UTC; pass the user's local \
date where a tool accepts one.
- Week/month/quarter/year tasks are anchored automatically (Monday, 1st of \
month, 1st of quarter, 1 January).
- Completing a repeating task creates its next occurrence.
- Deleting moves a task to the trash (the latest 30 are kept); restore_task \
undoes it.
- Projects can be given by id or by exact name."""

mcp = MCPServer(
    "TodoMap",
    title="To-Do Map",
    instructions=INSTRUCTIONS,
    version="1.0.0",
    # MCPServer calls logging.basicConfig(level=...): keep the root logger
    # (and httpx's per-request lines) quiet in the Vercel logs.
    log_level="WARNING",
)

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
WRITE_IDEMPOTENT = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)


# ---------------------------------------------------------------- helpers

def current_user() -> str:
    token = get_access_token()
    if token is None or not token.subject:
        raise ToolError("Not authenticated")
    return token.subject


async def _call(coro):
    """Run a router coroutine and turn its HTTP errors into tool errors."""
    try:
        return await coro
    except HTTPException as exc:
        raise ToolError(str(exc.detail)) from exc


def _model(cls, **fields):
    """Build a request model; validation errors become readable tool errors."""
    try:
        return cls(**fields)
    except ValidationError as exc:
        msgs = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'value'}: {e['msg']}" for e in exc.errors()
        )
        raise ToolError(msgs) from exc


def level_of(task: dict) -> str:
    if task.get("is_weekly_objective"):
        return "week"
    return task.get("scope") or "day"


def level_columns(level: str) -> tuple[str, bool]:
    """(scope, is_weekly_objective) stored for a planning level."""
    return ("day", True) if level == "week" else (level, False)


def anchor(level: str, day: dt.date) -> dt.date:
    """The date a task of `level` is stored under when it covers `day`."""
    if level == "week":
        return day - dt.timedelta(days=day.weekday())
    if level == "month":
        return day.replace(day=1)
    if level == "quarter":
        return dt.date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)
    if level == "year":
        return dt.date(day.year, 1, 1)
    return day


def _projects(db, user_id: str) -> list[dict]:
    return (
        db.table("projects").select("*").eq("user_id", user_id)
        .order("position").order("created_at").execute()
    ).data


def resolve_project(db, user_id: str, ref: str) -> dict:
    """Find a project by id, else by case-insensitive exact name (active first)."""
    ref = ref.strip()
    projects = _projects(db, user_id)
    for p in projects:
        if p["id"] == ref:
            return p
    matches = [p for p in projects if p["name"].strip().lower() == ref.lower()]
    active = [p for p in matches if not p.get("deleted_at")]
    pick = active or matches
    if len(pick) == 1:
        return pick[0]
    names = ", ".join(sorted({p["name"] for p in projects if not p.get("deleted_at")})) or "none"
    if not pick:
        raise ToolError(f"Unknown project {ref!r}. Active projects: {names}")
    raise ToolError(f"Project name {ref!r} is ambiguous; pass the project id")


def present_project(p: dict) -> dict:
    return {
        "id": p["id"], "name": p["name"], "color": p.get("color"),
        "deleted": bool(p.get("deleted_at")),
    }


def present_task(t: dict, names: dict[str, str]) -> dict:
    out: dict[str, Any] = {
        "id": t["id"],
        "text": t["text"],
        "date": t["date"],
        "level": level_of(t),
        "done": bool(t.get("done")),
        "priority": t.get("priority") or "none",
        "deadline": t.get("deadline"),
        "project_id": t.get("project_id"),
        "project": names.get(t.get("project_id")) if t.get("project_id") else None,
        "description": t.get("description") or "",
        "position": t.get("position"),
    }
    if t.get("repeat_freq"):
        out["repeat"] = {
            "every": t.get("repeat_interval") or 1,
            "unit": t["repeat_freq"],
            "until": t.get("repeat_until"),
        }
    else:
        out["repeat"] = None
    return out


def _names(db, user_id: str) -> dict[str, str]:
    return {p["id"]: p["name"] for p in _projects(db, user_id)}


def _sort_key(t: dict):
    order = {"day": 0, "week": 1, "month": 2, "quarter": 3, "year": 4}
    return (t["date"], order.get(level_of(t), 9), t.get("position") or 0)


def _task_row(db, user_id: str, task_id: str, table: str = "tasks") -> dict:
    rows = db.table(table).select("*").eq("user_id", user_id).eq("id", task_id).execute().data
    if not rows:
        where = "in the trash" if table == "deleted_tasks" else ""
        raise ToolError(f"No task with id {task_id!r} {where}".strip())
    return rows[0]


def _next_position(db, user_id: str, date: str, level: str) -> int:
    scope, weekly = level_columns(level)
    rows = (
        db.table("tasks").select("position").eq("user_id", user_id).eq("date", date)
        .eq("scope", scope).eq("is_weekly_objective", weekly)
        .order("position", desc=True).limit(1).execute()
    ).data
    return (rows[0]["position"] + 1) if rows else 0


def _check_range(start: dt.date, end: dt.date) -> None:
    if end < start:
        raise ToolError("end must not be before start")
    if (end - start).days > MAX_RANGE_DAYS:
        raise ToolError(f"Date range too large (max {MAX_RANGE_DAYS} days)")


def _fetch_range(db, user_id: str, start: dt.date, end: dt.date) -> list[dict]:
    return (
        db.table("tasks").select("*").eq("user_id", user_id)
        .gte("date", start.isoformat()).lte("date", end.isoformat())
        .order("date").order("position").execute()
    ).data


# ---------------------------------------------------------------- read tools

@mcp.tool(annotations=READ)
async def get_overview(
    today: Annotated[Optional[dt.date], Field(description="The user's local date; defaults to the server date (UTC).")] = None,
) -> dict:
    """Start here. Today's and this week's tasks, overdue open tasks, deadlines
    in the next 14 days, this month's/quarter's/year's plans and the projects."""
    user_id = current_user()
    db = get_db()
    today = today or dt.date.today()
    week_start = anchor("week", today)
    week_end = week_start + dt.timedelta(days=6)
    names = _names(db, user_id)

    year_start = dt.date(today.year, 1, 1)
    plans = [
        t for t in _fetch_range(db, user_id, year_start, dt.date(today.year, 12, 31))
        if (level_of(t) == "month" and t["date"] == anchor("month", today).isoformat())
        or (level_of(t) == "quarter" and t["date"] == anchor("quarter", today).isoformat())
        or level_of(t) == "year"
    ]
    week = _fetch_range(db, user_id, week_start, week_end)
    overdue = (
        db.table("tasks").select("*").eq("user_id", user_id).eq("done", False)
        .eq("scope", "day").eq("is_weekly_objective", False)
        .lt("date", today.isoformat()).order("date").order("position").execute()
    ).data
    horizon = today + dt.timedelta(days=14)
    deadlines = (
        db.table("tasks").select("*").eq("user_id", user_id).eq("done", False)
        .lte("deadline", horizon.isoformat()).order("deadline").execute()
    ).data

    def p(rows):
        return [present_task(t, names) for t in sorted(rows, key=_sort_key)]

    return {
        "today": today.isoformat(),
        "weekday": today.strftime("%A"),
        "week": {"start": week_start.isoformat(), "end": week_end.isoformat(), "iso_week": today.isocalendar()[1]},
        "today_tasks": p([t for t in week if t["date"] == today.isoformat() and level_of(t) == "day"]),
        "week_objectives": p([t for t in week if level_of(t) == "week"]),
        "week_tasks": p([t for t in week if level_of(t) == "day"]),
        "overdue": p(overdue),
        "deadlines_next_14_days": sorted(
            (present_task(t, names) for t in deadlines), key=lambda t: (t["deadline"], t["date"])
        ),
        "plans": p(plans),
        "projects": [present_project(x) for x in _projects(db, user_id) if not x.get("deleted_at")],
    }


@mcp.tool(annotations=READ)
async def list_tasks(
    start: Annotated[dt.date, Field(description="First date (inclusive), YYYY-MM-DD.")],
    end: Annotated[dt.date, Field(description=f"Last date (inclusive), at most {MAX_RANGE_DAYS} days after start.")],
    level: Annotated[Optional[Level], Field(description="Only tasks of this planning level.")] = None,
    status: Annotated[Literal["all", "open", "done"], Field(description="Filter by completion.")] = "all",
    project: Annotated[Optional[str], Field(description="Only tasks of this project (id or exact name).")] = None,
) -> dict:
    """List tasks whose date lies in [start, end], sorted by date, level and
    position. Week/month/quarter/year tasks are dated on their anchor day
    (Monday, 1st of month/quarter, 1 January), so include those days."""
    user_id = current_user()
    _check_range(start, end)
    db = get_db()
    rows = _fetch_range(db, user_id, start, end)
    if level:
        rows = [t for t in rows if level_of(t) == level]
    if status != "all":
        rows = [t for t in rows if bool(t.get("done")) == (status == "done")]
    if project:
        pid = resolve_project(db, user_id, project)["id"]
        rows = [t for t in rows if t.get("project_id") == pid]
    names = _names(db, user_id)
    tasks = [present_task(t, names) for t in sorted(rows, key=_sort_key)]
    return {"count": len(tasks), "tasks": tasks}


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@mcp.tool(annotations=READ)
async def search_tasks(
    query: Annotated[str, Field(min_length=1, max_length=200, description="Case-insensitive text to find in task text or description.")],
    include_done: Annotated[bool, Field(description="Also return completed tasks.")] = True,
    limit: Annotated[int, Field(ge=1, le=SEARCH_LIMIT_MAX, description="Maximum number of results.")] = 30,
) -> dict:
    """Find tasks on any date by text. Newest dates first. Use it to get the
    id of a task the user names."""
    user_id = current_user()
    db = get_db()
    found: dict[str, dict] = {}
    for column in ("text", "description"):
        q = db.table("tasks").select("*").eq("user_id", user_id).ilike(column, _like(query.strip()))
        if not include_done:
            q = q.eq("done", False)
        for t in q.order("date", desc=True).limit(limit).execute().data:
            found[t["id"]] = t
    rows = sorted(found.values(), key=lambda t: (t["date"], t.get("position") or 0), reverse=True)[:limit]
    names = _names(db, user_id)
    return {"count": len(rows), "tasks": [present_task(t, names) for t in rows]}


@mcp.tool(annotations=READ)
async def list_projects(
    include_deleted: Annotated[bool, Field(description="Also list deleted projects (old tasks may still use them).")] = False,
) -> dict:
    """List the user's projects in their display order."""
    user_id = current_user()
    rows = _projects(get_db(), user_id)
    if not include_deleted:
        rows = [p for p in rows if not p.get("deleted_at")]
    return {"projects": [present_project(p) for p in rows]}


@mcp.tool(annotations=READ)
async def list_trash() -> dict:
    """List deleted tasks (newest first, at most 30). They can be restored."""
    user_id = current_user()
    rows = (await _call(trash_router.list_trash(user_id=user_id)))["data"]
    names = _names(get_db(), user_id)
    return {"tasks": [{**present_task(t, names), "deleted_at": t.get("deleted_at")} for t in rows]}


@mcp.tool(annotations=READ)
async def export_markdown() -> str:
    """Export all tasks as a Markdown backup (the same file the web app downloads)."""
    return _build_markdown(current_user())


# ---------------------------------------------------------------- task tools

@mcp.tool(annotations=WRITE)
async def create_task(
    text: Annotated[str, Field(min_length=1, max_length=2000, description="The task text.")],
    date: Annotated[dt.date, Field(description="Day of the task; for week/month/quarter/year any day inside the period.")],
    level: Annotated[Level, Field(description="Planning level.")] = "day",
    project: Annotated[Optional[str], Field(description="Project id or exact name.")] = None,
    priority: Annotated[Priority, Field(description="none, medium (yellow) or high (red).")] = "none",
    deadline: Annotated[Optional[dt.date], Field(description="Optional hard deadline.")] = None,
    description: Annotated[str, Field(max_length=10000, description="Optional longer note.")] = "",
    repeat_unit: Annotated[Optional[RepeatFreq], Field(description="Make a day task repeat every N days/weeks/months/years.")] = None,
    repeat_every: Annotated[int, Field(ge=1, le=999, description="N for repeat_unit.")] = 1,
    repeat_until: Annotated[Optional[dt.date], Field(description="Last allowed occurrence (inclusive).")] = None,
) -> dict:
    """Create a task. It is appended at the end of its day/period."""
    user_id = current_user()
    db = get_db()
    if text.strip() == "":
        raise ToolError("text must not be empty")
    if repeat_unit is None and (repeat_every != 1 or repeat_until is not None):
        raise ToolError("repeat_every/repeat_until need repeat_unit")
    stored = anchor(level, date)
    scope, weekly = level_columns(level)
    project_id = resolve_project(db, user_id, project)["id"] if project else None
    body = _model(
        TaskCreate,
        date=stored, text=text.strip(), color=None,
        position=_next_position(db, user_id, stored.isoformat(), level),
        is_weekly_objective=weekly, scope=scope, project_id=project_id,
        deadline=deadline, priority=priority, description=description,
        repeat_freq=repeat_unit, repeat_interval=repeat_every, repeat_until=repeat_until,
    )
    row = (await _call(tasks_router.create_task(body, user_id=user_id)))["data"]
    out: dict[str, Any] = {"task": present_task(row, _names(db, user_id))}
    if stored != date:
        out["note"] = f"{level} tasks are stored on {stored.isoformat()} (the start of the period)"
    return out


@mcp.tool(annotations=WRITE)
async def update_task(
    task_id: Annotated[str, Field(description="Id of the task.")],
    text: Annotated[Optional[str], Field(min_length=1, max_length=2000)] = None,
    date: Annotated[Optional[dt.date], Field(description="Move to this day (anchored to the level).")] = None,
    level: Annotated[Optional[Level], Field(description="Move to another planning level.")] = None,
    done: Annotated[Optional[bool], Field(description="Mark done/open (complete_task is equivalent).")] = None,
    project: Annotated[Optional[str], Field(description="Assign to project (id or exact name).")] = None,
    priority: Annotated[Optional[Priority], Field()] = None,
    deadline: Annotated[Optional[dt.date], Field()] = None,
    description: Annotated[Optional[str], Field(max_length=10000)] = None,
    repeat_unit: Annotated[Optional[RepeatFreq], Field(description="Set/replace the repetition rule (re-anchors on the task date).")] = None,
    repeat_every: Annotated[Optional[int], Field(ge=1, le=999)] = None,
    repeat_until: Annotated[Optional[dt.date], Field()] = None,
    clear: Annotated[list[Clearable], Field(description="Fields to remove: project, deadline, description, repeat, repeat_until.")] = [],  # noqa: B006
) -> dict:
    """Change a task. Omitted fields stay unchanged; use `clear` to remove
    optional values. Moving the date or level appends the task at the end of
    the target day/period."""
    user_id = current_user()
    db = get_db()
    current = _task_row(db, user_id, task_id)
    clear_set = set(clear)
    for name, value in (("project", project), ("deadline", deadline), ("description", description),
                        ("repeat", repeat_unit), ("repeat_until", repeat_until)):
        if name in clear_set and value is not None:
            raise ToolError(f"{name} is both set and cleared")

    fields: dict[str, Any] = {}
    if text is not None:
        if not text.strip():
            raise ToolError("text must not be empty")
        fields["text"] = text.strip()
    if done is not None:
        fields["done"] = done
    if priority is not None:
        fields["priority"] = priority
    if deadline is not None:
        fields["deadline"] = deadline
    if description is not None:
        fields["description"] = description
    if project is not None:
        fields["project_id"] = resolve_project(db, user_id, project)["id"]
    if repeat_unit is not None:
        fields["repeat_freq"] = repeat_unit
    if repeat_every is not None:
        fields["repeat_interval"] = repeat_every
    if repeat_until is not None:
        fields["repeat_until"] = repeat_until
    if "project" in clear_set:
        fields["project_id"] = None
    if "deadline" in clear_set:
        fields["deadline"] = None
    if "description" in clear_set:
        fields["description"] = ""
    if "repeat" in clear_set:
        fields["repeat_freq"] = None
    if "repeat_until" in clear_set:
        fields["repeat_until"] = None

    old_level = level_of(current)
    new_level = level or old_level
    if date is not None or new_level != old_level:
        target = anchor(new_level, date or dt.date.fromisoformat(current["date"]))
        if new_level != "day" and current.get("repeat_freq") and "repeat" not in clear_set:
            raise ToolError("This task repeats; only day tasks can repeat. Add 'repeat' to clear to move it.")
        scope, weekly = level_columns(new_level)
        moved = target.isoformat() != current["date"] or new_level != old_level
        fields.update(date=target, scope=scope, is_weekly_objective=weekly)
        if moved:
            fields["position"] = _next_position(db, user_id, target.isoformat(), new_level)

    if not fields:
        raise ToolError("Nothing to change")
    body = _model(TaskUpdate, **fields)
    result = await _call(tasks_router.update_task(task_id, body, user_id=user_id))
    if result.get("data") is None:
        raise ToolError(f"No task with id {task_id!r}")
    names = _names(db, user_id)
    out: dict[str, Any] = {"task": present_task(result["data"], names)}
    if result.get("spawned"):
        out["next_occurrence"] = present_task(result["spawned"], names)
    return out


@mcp.tool(annotations=WRITE_IDEMPOTENT)
async def complete_task(
    task_id: Annotated[str, Field(description="Id of the task.")],
    done: Annotated[bool, Field(description="False reopens the task.")] = True,
) -> dict:
    """Mark a task done (or open again). For a repeating task, completing it
    creates the next occurrence; reopening removes that occurrence again if it
    is still open."""
    user_id = current_user()
    db = get_db()
    _task_row(db, user_id, task_id)
    result = await _call(tasks_router.update_task(task_id, TaskUpdate(done=done), user_id=user_id))
    names = _names(db, user_id)
    out: dict[str, Any] = {"task": present_task(result["data"], names)}
    if result.get("spawned"):
        out["next_occurrence"] = present_task(result["spawned"], names)
    return out


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_task(task_id: Annotated[str, Field(description="Id of the task.")]) -> dict:
    """Move a task to the trash. restore_task brings it back; the trash keeps
    the latest 30 deleted tasks. Deleting an open occurrence ends its series."""
    user_id = current_user()
    task = _task_row(get_db(), user_id, task_id)
    await _call(tasks_router.delete_task(task_id, user_id=user_id))
    return {"deleted": task_id, "text": task["text"], "restorable": True}


@mcp.tool(annotations=WRITE_IDEMPOTENT)
async def restore_task(task_id: Annotated[str, Field(description="Id of a task in the trash.")]) -> dict:
    """Restore a task from the trash to its original date (as an open task)."""
    user_id = current_user()
    db = get_db()
    _task_row(db, user_id, task_id, table="deleted_tasks")
    await _call(trash_router.restore_task(task_id, user_id=user_id))
    return {"task": present_task(_task_row(db, user_id, task_id), _names(db, user_id))}


@mcp.tool(annotations=WRITE_IDEMPOTENT)
async def run_rollover() -> dict:
    """Move all open day tasks from past days to today (server date, UTC).
    Runs at most once per day; later calls report already_done."""
    user_id = current_user()
    result = await _call(rollover_router.rollover(user_id=user_id))
    return {"status": result["data"], "moved": result.get("moved", 0)}


# ---------------------------------------------------------------- project tools

@mcp.tool(annotations=WRITE)
async def create_project(
    name: Annotated[str, Field(min_length=1, max_length=60)],
    color: Annotated[Optional[ProjectColor], Field()] = None,
) -> dict:
    """Create a project (appended to the end of the project list)."""
    user_id = current_user()
    body = _model(ProjectCreate, name=name, color=color)
    row = (await _call(projects_router.create_project(body, user_id=user_id)))["data"]
    return {"project": present_project(row)}


@mcp.tool(annotations=WRITE_IDEMPOTENT)
async def update_project(
    project: Annotated[str, Field(description="Project id or exact name.")],
    name: Annotated[Optional[str], Field(min_length=1, max_length=60)] = None,
    color: Annotated[Optional[ProjectColor], Field()] = None,
    clear_color: Annotated[bool, Field(description="Remove the color.")] = False,
) -> dict:
    """Rename a project or change its color."""
    user_id = current_user()
    p = resolve_project(get_db(), user_id, project)
    if clear_color and color is not None:
        raise ToolError("color is both set and cleared")
    fields: dict[str, Any] = {}
    if name is not None:
        fields["name"] = name
    if color is not None or clear_color:
        fields["color"] = color
    if not fields:
        raise ToolError("Nothing to change")
    body = _model(ProjectUpdate, **fields)
    row = (await _call(projects_router.update_project(p["id"], body, user_id=user_id)))["data"]
    return {"project": present_project(row)}


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_project(project: Annotated[str, Field(description="Project id or exact name.")]) -> dict:
    """Delete a project. Its tasks are kept and keep their project label; the
    project only disappears from pickers and the settings list."""
    user_id = current_user()
    p = resolve_project(get_db(), user_id, project)
    row = (await _call(projects_router.delete_project(p["id"], user_id=user_id)))["data"]
    return {"project": present_project(row)}
