"""What an agent can do and what it is told stay in step.

Requirements (owner, 2026-10-25, docs/方案/2026-10-25-让agent改得对的架构整理.md):
adding a capability for agents touches the backend route, the MCP tool and the
skill. A missed one fails silently: the route exists and no agent can reach it,
or the skill names a tool that was renamed.

- Every ``/agent/v1`` route is called by at least one MCP tool, unless it is
  listed below with the reason it has none.
- Every tool-shaped name the skill writes in backticks is a tool the MCP server
  lists. Tool-shaped means it starts the way the tools' names start (get_,
  save_, wait_ ...): field names such as ``agent_cut`` or ``to_judge`` are
  left alone. A heuristic, labelled as one: a tool whose first word no other
  tool uses is not checked.
- The agent routes import nothing from the page's routes
  (``backend/routers/``): an operation both can do lives in ``backend/core``
  (``task_actions``, ``task_queue`` and the rest), and an agent route borrowing
  from a page route was how operations the page had never lent stayed out of
  an agent's reach. Nothing in ``backend/core`` imports a route either: what
  core needs from a route belongs in core.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from fastapi.routing import APIRoute

from backend.routers.local_agent import router as agent_router
from scripts import fluentflow_mcp_server as mcp

ROOT = Path(__file__).resolve().parents[1]

# Routes no MCP tool needs, with the reason.
ROUTES_WITHOUT_A_TOOL: dict[str, str] = {}


def _shape(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path.split("?", 1)[0]).rstrip("/")


def _routes() -> set[tuple[str, str]]:
    found = set()
    for route in agent_router.routes:
        if isinstance(route, APIRoute):
            for method in route.methods:
                found.add((method, _shape(route.path)))
    return found


def _paths_the_tools_call() -> set[str]:
    files = [ROOT / "scripts" / "fluentflow_mcp_server.py", *sorted((ROOT / "scripts" / "fluentflow_mcp").glob("*.py"))]
    source = "\n".join(path.read_text(encoding="utf-8") for path in files)
    return {_shape(path) for path in re.findall(r'f?"(/agent/v1/[^"]*|/agent/v1)"', source)}


def test_every_agent_route_is_reachable_by_a_tool():
    called = _paths_the_tools_call()
    unreached = sorted(
        f"{method} {path}" for method, path in _routes()
        if path not in called and path not in ROUTES_WITHOUT_A_TOOL
    )
    assert not unreached, (
        "These agent routes have no MCP tool; add one in scripts/fluentflow_mcp/ "
        f"or list the route in ROUTES_WITHOUT_A_TOOL with the reason: {unreached}"
    )


# Backticked names the skill uses for fields and answer codes rather than
# tools. The check below reads any ``note_…`` / ``task_…`` word as a tool name
# once some tool starts with that word, and this phase's ``note_progress`` and
# ``task_events`` made both first words tool-shaped (2026-11-29).
_NOT_TOOLS = frozenset({
    "note_alignment", "note_draft", "note_markdown", "note_path", "note_running", "note_version",
    "task_busy", "task_id", "task_ids",
})


def test_review_note_instructions_match_both_writer_defaults():
    import inspect

    from scripts.fluentflow_mcp.review_notes import revise_review_note, write_review_note

    entry = (ROOT / "agent/skills/fluentflow/SKILL.md").read_text(encoding="utf-8")
    route = next(line for line in entry.splitlines() if "references/review.md" in line)
    for tool in (write_review_note, revise_review_note):
        assert tool.__name__ in route
        assert inspect.signature(tool).parameters["writer"].default == "agent"
    assert 'default to `writer="agent"`' in route
    assert "Review-note tools still use background models" not in " ".join(entry.split())


def test_the_skill_names_only_tools_that_exist():
    tools = {item["name"] for item in mcp.TOOL_DEFINITIONS}
    first_words = {name.split("_", 1)[0] + "_" for name in tools}
    folder = ROOT / "agent" / "skills" / "fluentflow"
    entry = (folder / "SKILL.md").read_text(encoding="utf-8")
    linked = set(re.findall(r"`(references/[a-z-]+\.md)`", entry))
    assert linked and linked == {p.relative_to(folder).as_posix() for p in (folder / "references").glob("*.md")}
    for page in ("SKILL.md", "first-use.md", *sorted(linked)):
        skill = (folder / page).read_text(encoding="utf-8")
        named = set(re.findall(r"`([a-z][a-z0-9_]*)`", skill))
        unknown = sorted(
            name for name in named
            if name.startswith(tuple(first_words)) and name not in tools and name not in _NOT_TOOLS
        )
        assert not unknown, f"agent/skills/fluentflow/{page} names tools the MCP server does not list: {unknown}"


def test_the_checks_see_what_they_check():
    assert len(_routes()) >= 30
    assert "/agent/v1/tasks/{}/wait" in _paths_the_tools_call()


def _router_imports(path: Path) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        else:
            continue
        found += [name for name in names if name.startswith("backend.routers")]
    return found


_AGENT_ROUTES = "backend.routers.agent_v1"


def _agent_route_files() -> list[Path]:
    package = ROOT / "backend" / "routers" / "agent_v1"
    return [ROOT / "backend" / "routers" / "local_agent.py", *sorted(package.glob("*.py"))]


def test_the_agent_routes_borrow_nothing_from_the_page_routes():
    # The agent routes may import each other (backend/routers/agent_v1/), nothing else in backend/routers.
    borrowed = {
        path.relative_to(ROOT).as_posix(): found
        for path in _agent_route_files()
        if (found := [
            name for name in _router_imports(path)
            if name != _AGENT_ROUTES and not name.startswith(_AGENT_ROUTES + ".")
        ])
    }
    assert not borrowed, (
        "The agent routes (backend/routers/local_agent.py, backend/routers/agent_v1/) import from the "
        "page's routes; move what both need into backend/core (task_actions, task_queue, "
        f"task_submission ...): {borrowed}"
    )


def test_the_agent_route_check_reads_every_agent_route_module():
    # Every module whose routes the mounted router includes is one the import check reads.
    import sys

    read = {path.resolve() for path in _agent_route_files()}
    route_modules = {
        Path(sys.modules[route.endpoint.__module__].__file__).resolve()
        for route in agent_router.routes
        if isinstance(route, APIRoute)
    }
    assert route_modules and route_modules <= read, sorted(str(path) for path in route_modules - read)


def test_nothing_in_core_imports_a_route():
    borrowed = {
        path.relative_to(ROOT).as_posix(): found
        for path in (ROOT / "backend" / "core").rglob("*.py")
        if "__pycache__" not in path.parts and (found := _router_imports(path))
    }
    assert not borrowed, f"backend/core imports from backend/routers; move what it needs into core: {borrowed}"


def test_the_import_check_sees_an_import(tmp_path):
    sample = tmp_path / "sample.py"
    sample.write_text("from backend.routers.local_processing import retry_task\n", encoding="utf-8")
    assert _router_imports(sample) == ["backend.routers.local_processing", "backend.routers.local_processing.retry_task"]
