"""bm_awake - the session briefing for Basic Memory.

A view over the store, not a query: it selects by type, scope and time - facts the store already
holds - and nothing is ranked. Five sections:

    preferences     frontmatter type=user          all
    how to work     frontmatter type=feedback      all, deduped
    this project    frontmatter type=project       scoped to cwd
    recent work     recent_activity, 3 days        grouped, project notes only
    other projects  one line each                  scope only

Ported from the 0.23 fork (fe2b2d96 / a61542df). One behaviour change: _slug maps "." as well,
because the memory project's folder convention does. Without that the project section was empty
for every working directory containing a dot, e.g. ~/.config/opencode.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Optional

from fastmcp import Context
from pydantic import Field

from basic_memory.mcp.server import mcp
from basic_memory.mcp.tools.ranked_search import bm_search

LINE_CHARS = 150
MAX_THIS_PROJECT = 15
MAX_RECENT_PROJECTS = 10
RECENT_TIMEFRAME = "3d"
TYPED_PAGE = 100
MAX_PAGES = 10


def _slug(path: str) -> str:
    """A working directory as the project-directory name: E:\\Coding\\ajean -> e--coding-ajean.

    Dots are mapped too: notes for ``~/.config/opencode`` live under
    ``c--users-olivi--config-opencode``, and a slug that keeps the dot never matches.
    """
    if not path:
        return ""
    return re.sub(r"[:\\/.]", "-", path).lower()


def _dir(row: dict[str, Any]) -> str:
    """The project directory a note lives under: first path segment below the project.

    An all-projects search returns file_path prefixed with the project name, so it is stripped
    first; a single-project search does not include it.
    """
    file_path = str(row.get("file_path") or "")
    project = str(row.get("project") or "")
    if project and file_path.startswith(f"{project}/"):
        file_path = file_path[len(project) + 1 :]
    head, sep, _ = file_path.partition("/")
    if sep:
        return head
    parts = str(row.get("permalink") or "").split("/")
    return parts[1] if len(parts) > 2 else ""


def _line(row: dict[str, Any]) -> str:
    title = str(row.get("title") or "").strip()
    permalink = str(row.get("permalink") or "").strip()
    text = f"- {title}" + (f" ({permalink})" if permalink else "")
    return text[:LINE_CHARS]


def _dedup(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in rows:
        key = str(row.get("permalink") or row.get("title") or "").lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


async def _typed(
    note_type: str,
    project: str | None,
    context: Context | None,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """All notes of one frontmatter type, as plain rows.

    1.0 refuses an unscoped search, so without a project the query runs across all projects.
    """
    rows: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        # page_size is capped server-side, so a big store needs paging or the tail of a type
        # silently disappears -- which is how the project section ended up empty.
        result = await bm_search(
            query=None,
            note_types=[note_type],
            since=since,
            output_format="json",
            page=page,
            page_size=TYPED_PAGE,
            project=project,
            all_projects=(project is None) or None,
            context=context,
        )
        batch = result.get("results") if isinstance(result, dict) else None
        batch = [row for row in (batch or []) if isinstance(row, dict)]
        rows.extend(batch)
        has_more = bool(result.get("has_more")) if isinstance(result, dict) else False
        if len(batch) < TYPED_PAGE or not has_more:
            break
    return rows


@mcp.tool(
    name="awake",
    description=(
        "The session briefing: user preferences, how this user wants work done, notes scoped to "
        "this working directory, what changed in the last three days, and where the other "
        "projects are. Call it once at the start of a session."
    ),
    tags={"navigation", "notes"},
    annotations={
        "title": "Awake",
        "readOnlyHint": True,
        "destructiveHint": False,
        "openWorldHint": False,
    },
)
async def bm_awake(
    cwd: Annotated[
        str,
        Field(
            default="",
            description="The session's working directory, used to scope the project section.",
            validation_alias="cwd",
        ),
    ] = "",
    project: Optional[str] = None,
    context: Context | None = None,
) -> str:
    """Assemble the session briefing from the memory store."""
    prefs = _dedup(await _typed("user", project, context))
    work = _dedup(await _typed("feedback", project, context))
    projects = await _typed("project", project, context)

    here = _slug(cwd)
    this = [note for note in projects if _dir(note).lower() == here]
    if not this and here:
        # Folder not matched: fall back to the longest directory that prefixes this cwd.
        best = ""
        for note in projects:
            directory = _dir(note).lower()
            if directory and here.startswith(directory) and len(directory) > len(best):
                best = directory
        if best:
            this = [note for note in projects if _dir(note).lower() == best]

    out = ["# Session briefing (memory)"]
    if here:
        out.append(f" - project {here}")
    out.append("")

    out.append(f"\n## Who you are / preferences ({len(prefs)})\n")
    out.extend(_line(note) for note in prefs)

    out.append(f"\n## How to work with you ({len(work)})\n")
    out.extend(_line(note) for note in work)

    out.append(f"\n## This project ({len(this)})\n")
    if this:
        ordered = sorted(this, key=lambda note: str(note.get("title", "")))
        out.extend(_line(note) for note in ordered[:MAX_THIS_PROJECT])
    else:
        out.append("- (no notes for this project yet)")

    try:
        recent_rows = await _typed("project", project, context, since=RECENT_TIMEFRAME)
    except Exception:  # noqa: BLE001 - a briefing must not fail on its weakest section
        recent_rows = []

    project_paths = {str(note.get("file_path") or "") for note in projects if note.get("file_path")}
    groups: dict[str, dict[str, Any]] = {}
    for row in recent_rows:
        file_path = str(row.get("file_path") or "")
        if project_paths and file_path not in project_paths:
            continue
        directory = _dir(row)
        if not directory:
            continue
        group = groups.setdefault(directory.lower(), {"display": directory, "notes": []})
        group["notes"].append(row)

    out.append(f"\n## Recent ({len(groups)} projects)\n")
    for key in list(groups)[:MAX_RECENT_PROJECTS]:
        group = groups[key]
        titles = ", ".join(_line(note)[2:] for note in group["notes"][:3])
        out.append(f"- **{group['display']}** ({len(group['notes'])}) - {titles}"[: LINE_CHARS + 80])

    others: dict[str, str] = {}
    for note in projects:
        directory = _dir(note)
        if directory and directory.lower() != here:
            others.setdefault(directory.lower(), directory)
    out.append(f"\n## Other projects ({len(others)})\n")
    out.extend(f"- **{others[key]}**" for key in list(others)[:MAX_THIS_PROJECT])

    return "\n".join(out).rstrip() + "\n"
