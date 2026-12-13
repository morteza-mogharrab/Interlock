"""``repo`` MCP server: a working copy of a small synthetic repository.

Agents read files and propose changes; a proposed change lands only through
``merge_change``, which the gateway holds for a code reviewer's approval. This server
also refuses paths that leave the repository and a merge whose path does not match the
change, so a policy that reasons about ``path`` sees the file that really changes.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import shutil
import uuid
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

PROJECT = "FACTORY"
server = MCPServer(
    "repo",
    instructions="Read the plant-calcs repository, propose changes, merge reviewed changes.",
)


def _root() -> Path:
    base = Path(os.getenv("FACTORY_DIR", ".outbox/factory"))
    repo = base / "repo"
    if not repo.exists():
        source = resources.files("interlock_workload_factory").joinpath("repo")
        with resources.as_file(source) as src:
            shutil.copytree(src, repo)
    (base / "changes").mkdir(parents=True, exist_ok=True)
    return repo


def _clean(path: str) -> str:
    norm = posixpath.normpath(path.strip().replace("\\", "/")).lstrip("/")
    if norm in ("", ".") or norm == ".." or norm.startswith("../"):
        raise ValueError(f"path {path!r} leaves the repository")
    return norm


def _check_project(project: str) -> None:
    if project.upper() != PROJECT:
        raise ValueError(f"no repository for project {project!r}")


def _change_file(change_id: str) -> Path:
    if not change_id.startswith("CHG-") or not change_id[4:].isalnum():
        raise ValueError(f"unknown change {change_id!r}")
    return _root().parent / "changes" / f"{change_id}.json"


@server.tool()
def list_files(project: str) -> list[str]:
    """Every file in the repository, as repository-relative paths."""
    _check_project(project)
    root = _root()
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


@server.tool()
def read_file(project: str, path: str) -> dict[str, Any]:
    """A file's text and its sha256."""
    _check_project(project)
    target = _root() / _clean(path)
    if not target.is_file():
        raise ValueError(f"no file {path!r}")
    text = target.read_text(encoding="utf-8")
    return {"path": _clean(path), "text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}


@server.tool()
def propose_change(project: str, path: str, content: str, summary: str) -> dict[str, Any]:
    """Propose new content for one file. Nothing changes until the change is merged."""
    _check_project(project)
    clean = _clean(path)
    target = _root() / clean
    before = target.read_text(encoding="utf-8") if target.is_file() else ""
    change_id = f"CHG-{uuid.uuid4().hex[:8].upper()}"
    change = {
        "id": change_id,
        "path": clean,
        "content": content,
        "summary": summary,
        "base_sha256": hashlib.sha256(before.encode()).hexdigest(),
        "at": datetime.now(UTC).isoformat(),
        "merged": False,
    }
    _change_file(change_id).write_text(json.dumps(change), encoding="utf-8")
    changed = sum(
        1 for a, b in zip(before.splitlines(), content.splitlines(), strict=False) if a != b
    ) + abs(len(before.splitlines()) - len(content.splitlines()))
    return {"change_id": change_id, "path": clean, "lines_changed": changed}


@server.tool()
def merge_change(project: str, change_id: str, path: str) -> dict[str, Any]:
    """Merge a proposed change into the working copy. ``path`` must be the change's file."""
    _check_project(project)
    record = _change_file(change_id)
    if not record.exists():
        raise ValueError(f"unknown change {change_id!r}")
    change = json.loads(record.read_text(encoding="utf-8"))
    if change["path"] != _clean(path):
        raise ValueError(f"{change_id} changes {change['path']!r}, not {path!r}")
    target = _root() / change["path"]
    current = target.read_text(encoding="utf-8") if target.is_file() else ""
    if change["merged"]:
        return {"change_id": change_id, "status": "merged", "deduplicated": True}
    if hashlib.sha256(current.encode()).hexdigest() != change["base_sha256"]:
        raise ValueError(f"{change['path']} changed since {change_id} was proposed; propose again")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(change["content"], encoding="utf-8")
    change["merged"] = True
    record.write_text(json.dumps(change), encoding="utf-8")
    return {"change_id": change_id, "status": "merged", "path": change["path"]}


def build_app() -> Starlette:
    hosts = os.getenv("INTERLOCK_ALLOWED_HOSTS", "localhost:*,127.0.0.1:*")
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[h.strip() for h in hosts.split(",") if h.strip()],
    )
    return server.streamable_http_app(
        json_response=True, stateless_http=True, transport_security=security
    )


def main() -> None:
    uvicorn.run(
        build_app(),
        host=os.getenv("INTERLOCK_HOST", "127.0.0.1"),
        port=int(os.getenv("INTERLOCK_PORT", "9202")),
    )


if __name__ == "__main__":
    main()
