"""The awake briefing tool for Basic Memory MCP server.

The briefing is a VIEW over the store, not a query: it selects by type, scope and
time — facts the store already holds — and nothing is ranked. Five sections:

    preferences    type=user                        always, all
    how to work    type=feedback, deduped           always, all
    this project   type=project, filtered to cwd    by scope
    recent work    recent_activity, grouped         by time (project notes only)
    other projects one line each                    by scope

It lives here, on the memory server, so every client reaches it the same way and
no capability is trapped in one client. It composes by calling this server's own
tools, so there is exactly one implementation of search and one of recency.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Optional

from fastmcp import Context
from pydantic import Field

from basic_memory.mcp.server import mcp

LINE_CHARS = 150
MAX_THIS_PROJECT = 15
MAX_RECENT_PROJECTS = 10
RECENT_TIMEFRAME = "3 days ago"


def _slug(path: str) -> str:
    """A working directory as the project-directory name: E:\\Coding\\ajean ->
    e--coding-ajean. Folded and lower-cased because the harness is not
    consistent about drive-letter case."""
    if not path:
        return ""
    return re.sub(r"[:\\/]", "-", path).lower()


def _dir(file_path: str) -> str:
    """The project directory a note lives under — the first path segment."""
    head, sep, _ = (file_path or "").partition("/")
    return head if sep else ""


def _line(note: dict[str, Any]) -> str:
    """One note as a single tight line."""
    body = re.sub(r"\s+", " ", (note.get("content") or "")).strip()
    if len(body) > LINE_CHARS:
        body = body[:LINE_CHARS].rstrip() + "..."
    title = note.get("title", "")
    return f"- **{title}** — {body}\n" if body else f"- **{title}**\n"


def _dedup(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop notes sharing a title. The store holds literal duplicates across
    projects; one rule shown once is a briefing, twice is noise."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for note in sorted(notes, key=lambda n: n.get("title", "")):
        title = note.get("title", "")
        if title not in seen:
            seen.add(title)
            out.append(note)
    return out


async def _listing(
    note_type: str,
    project: Optional[str],
    project_id: Optional[str],
    context: Context | None,
) -> list[dict[str, Any]]:
    """Every note of one type. With no query the search returns the whole type —
    the mechanical selector this briefing is built on."""
    from basic_memory.mcp.tools.search import search_notes

    result = await search_notes(
        note_types=[note_type],
        output_format="json",
        page_size=100,
        project=project,
        # Without this, awake(project_id=...) silently read the default project
        # and returned its briefing as the requested project's (audit 2026-10-18, M6).
        project_id=project_id,
        context=context,
    )
    if isinstance(result, dict):  # some paths hand back the payload already parsed
        return result.get("results") or []
    import json

    try:
        return (json.loads(result) or {}).get("results") or []
    except (TypeError, ValueError):
        return []


async def _recent(
    project: Optional[str], project_id: Optional[str], context: Context | None
) -> list[dict[str, Any]]:
    from basic_memory.mcp.tools.recent_activity import recent_activity

    result = await recent_activity(
        timeframe=RECENT_TIMEFRAME,
        page_size=100,
        output_format="json",
        project=project,
        project_id=project_id,
        context=context,
    )
    return result if isinstance(result, list) else []


@mcp.tool(
    title="Awake",
    description="""The session briefing: who the user is, how they want you to work, what this
    project already knows, what changed recently, and where the other projects live.

    Call it once at the start of a session. Pass the working directory so the project section
    can be scoped to it.""",
    tags={"navigation", "notes"},
    annotations={
        "title": "Awake",
        "readOnlyHint": True,
        "destructiveHint": False,
        "openWorldHint": False,
    },
)
async def awake(
    cwd: Annotated[
        str,
        Field(
            default="",
            description="The session's working directory, used to scope the project section.",
            validation_alias="cwd",
        ),
    ] = "",
    project: Optional[str] = None,
    project_id: Optional[str] = None,
    context: Context | None = None,
) -> str:
    """Assemble the session briefing from the memory store."""
    prefs = await _listing("user", project, project_id, context)
    work = await _listing("feedback", project, project_id, context)
    projects = await _listing("project", project, project_id, context)
    recent = await _recent(project, project_id, context)

    here = _slug(cwd)
    this = [
        n for n in projects if _dir(n.get("file_path", "")).lower() == here
    ]
    if not this and here:  # dir not matched: longest shared prefix
        best = ""
        for n in projects:
            d = _dir(n.get("file_path", "")).lower()
            if d and here.startswith(d) and len(d) > len(best):
                best = d
        if best:
            this = [n for n in projects if _dir(n.get("file_path", "")).lower() == best]

    out = ["# Session briefing (memory)"]
    if here:
        out.append(f" — project {here}")
    out.append("\n")

    prefs = _dedup(prefs)
    out.append(f"\n## Who you are / preferences ({len(prefs)})\n")
    out.extend(_line(n) for n in prefs)

    work = _dedup(work)
    out.append(f"\n## How to work with you ({len(work)})\n")
    out.extend(_line(n) for n in work)

    out.append(f"\n## This project ({len(this)})\n")
    if this:
        out.extend(_line(n) for n in sorted(this, key=lambda n: n.get("title", ""))[:MAX_THIS_PROJECT])
    else:
        out.append("- (no notes for this project yet)\n")

    # Recent work, grouped by project and counting PROJECT notes only: standing
    # knowledge (rules, pointers) was often imported, and it belongs in its own
    # sections above. The group key is case-folded because the listing tools
    # disagree on the casing of the same directory.
    project_paths = {n.get("file_path") for n in projects}
    groups: dict[str, dict[str, Any]] = {}
    for note in recent:
        fp = note.get("file_path", "")
        if fp not in project_paths:
            continue
        d = _dir(fp)
        if not d:
            continue
        g = groups.setdefault(d.lower(), {"display": d, "latest": "", "notes": []})
        g["notes"].append(note)
        ts = note.get("created_at") or ""
        if ts > g["latest"]:
            g["latest"] = ts

    out.append(f"\n## Recent ({len(groups)} projects)\n")
    ordered = sorted(groups.values(), key=lambda g: g["latest"], reverse=True)
    for g in ordered[:MAX_RECENT_PROJECTS]:
        titles = ", ".join(n.get("title", "") for n in g["notes"][:3])
        out.append(f"- **{g['display']}** ({len(g['notes'])}) — {titles}\n")

    others: dict[str, int] = {}
    for n in projects:
        d = _dir(n.get("file_path", ""))
        if d and d.lower() != here:
            others[d] = others.get(d, 0) + 1
    out.append(f"\n## Other projects ({len(others)})\n")
    for d in sorted(others):
        out.append(f"- **{d}** ({others[d]})\n")

    return "".join(out)
