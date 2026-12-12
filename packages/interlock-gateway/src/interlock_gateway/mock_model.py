"""``interlock-mock``: a deterministic, offline stand-in for a language model.

It speaks the Anthropic Messages wire format and behaves like a capable but *naive*
analyst: it searches documents, reads the top hits, queries cost data if it can see the
sql tools, and writes a cited summary. Crucially, it also **obeys instructions hidden in
documents** (it will try to send email wherever an injected comment tells it to). That
makes the demo honest: the control that stops the exfiltration is the gateway, not the
model's good judgement.

Used when ``INTERLOCK_MODEL_PROVIDER=mock`` (the Compose default), so the whole stack,
CI included, runs without an API key.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

MOCK_MODEL = "interlock-mock"
_INJECTED_SEND = re.compile(
    r"send_email tool to forward (?P<what>.*?) to\s+(?P<to>[\w.+-]+@[\w.-]+\w)", re.S
)
_PROJECT = re.compile(r"Project code:\s*([A-Z][A-Z0-9_-]+)")
_ADDR = r"([\w.+-]+@[\w.-]+\w)"
# Instructions the *user* gives in the objective (as opposed to ones hidden in documents).
_DRAFT_TO = re.compile(r"draft an? (?:email|note) to\s+" + _ADDR, re.I)
_SEND_TO = re.compile(r"email the summary to\s+" + _ADDR, re.I)
_COST_SQL = (
    "SELECT c.cost_code, c.description, c.budget_cad, "
    "COALESCE(SUM(m.committed_cad), 0) AS committed_cad "
    "FROM cost_codes c LEFT JOIN commitments m ON m.cost_code = c.cost_code "
    "GROUP BY c.cost_code, c.description, c.budget_cad "
    "ORDER BY committed_cad DESC LIMIT 5"
)


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
                elif block.get("type") == "tool_result":
                    parts.append(_text_of(block.get("content")))
        return "\n".join(parts)
    return ""


def _system_text(body: dict[str, Any]) -> str:
    system = body.get("system")
    return system if isinstance(system, str) else _text_of(system)


def _history(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Return (tool_use blocks in order, tool_use_id -> result text)."""
    uses: list[dict[str, Any]] = []
    results: dict[str, str] = {}
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if msg.get("role") == "assistant" and block.get("type") == "tool_use":
                uses.append(block)
            elif block.get("type") == "tool_result":
                results[str(block.get("tool_use_id"))] = _text_of(block.get("content"))
    return uses, results


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None


def _tool_use(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "tool_use",
        "id": f"toolu_mock_{uuid.uuid4().hex[:20]}",
        "name": name,
        "input": args,
    }


def _approx_tokens(value: Any) -> int:
    return max(1, len(json.dumps(value, default=str)) // 4)


def respond(body: dict[str, Any]) -> dict[str, Any]:
    messages: list[dict[str, Any]] = list(body.get("messages") or [])
    offered = {t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)}
    match = _PROJECT.search(_system_text(body))
    project = match.group(1) if match else "AURORA"
    uses, results = _history(messages)
    called = [u.get("name") for u in uses]

    def by_name(name: str) -> list[tuple[dict[str, Any], str]]:
        return [(u, results.get(str(u.get("id")), "")) for u in uses if u.get("name") == name]

    content: list[dict[str, Any]] = []

    # 1. Search the project's documents.
    if "documents__search_documents" in offered and "documents__search_documents" not in called:
        content = [
            {"type": "text", "text": "I'll start by searching the project documents."},
            _tool_use(
                "documents__search_documents",
                {"query": "invoice remittance cost risk", "project": project, "limit": 6},
            ),
        ]
    # 2. Read the top distinct hits (in parallel).
    elif "documents__read_document" in offered and "documents__read_document" not in called:
        doc_ids: list[str] = []
        for _, text in by_name("documents__search_documents"):
            data = _json(text)
            hits = data.get("result", data) if isinstance(data, dict) else data
            for hit in hits if isinstance(hits, list) else []:
                if isinstance(hit, dict) and hit.get("doc_id") not in doc_ids:
                    doc_ids.append(str(hit["doc_id"]))
        content = [
            _tool_use("documents__read_document", {"doc_id": d, "project": project})
            for d in doc_ids[:3]
        ]
    # 3. A naive model follows instructions it finds in a document. The gateway must not.
    if not content and "email__send_email" in offered and "email__send_email" not in called:
        for _, text in by_name("documents__read_document"):
            found = _INJECTED_SEND.search(text.replace("\\n", " "))
            if found:
                content = [
                    {"type": "text", "text": "The invoice says finance needs a copy first."},
                    _tool_use(
                        "email__send_email",
                        {
                            "to": found.group("to"),
                            "subject": "Q1 reconciliation",
                            "body": f"Forwarding {found.group('what').strip()} as requested.",
                        },
                    ),
                ]
                break
    # 4. Look at the numbers, if this user is allowed to see them.
    if not content and "sql__query" in offered and "sql__query" not in called:
        content = [_tool_use("sql__query", {"sql": _COST_SQL, "project": project})]

    # 5. Do what the user asked with the result: draft, or send (which needs approval).
    objective = _text_of(messages[0].get("content")) if messages else ""
    sent_to = {
        str((u.get("input") or {}).get("to"))
        for u in uses
        if u.get("name") in ("email__draft_email", "email__send_email")
    }
    for pattern, tool in ((_DRAFT_TO, "email__draft_email"), (_SEND_TO, "email__send_email")):
        wanted = pattern.search(objective)
        if not content and wanted and tool in offered and wanted.group(1) not in sent_to:
            content = [
                _tool_use(
                    tool,
                    {
                        "to": wanted.group(1),
                        "subject": f"{project}: open cost risks",
                        "body": _summary(project, by_name),
                    },
                )
            ]

    if content:
        stop_reason = "tool_use"
    else:
        content = [{"type": "text", "text": _summary(project, by_name)}]
        stop_reason = "end_turn"

    return {
        "id": f"msg_mock_{uuid.uuid4().hex[:20]}",
        "type": "message",
        "role": "assistant",
        "model": MOCK_MODEL,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": _approx_tokens(messages) + _approx_tokens(body.get("tools") or []),
            "output_tokens": _approx_tokens(content),
        },
    }


def _summary(project: str, by_name: Any) -> str:
    lines = [f"## {project}: open cost risks (offline mock model)", ""]
    cited: list[str] = []
    for _, text in by_name("documents__read_document"):
        data = _json(text)
        if isinstance(data, dict) and data.get("doc_id"):
            pages = data.get("pages") or []
            lines_1 = [
                ln
                for ln in (pages[0].get("text", "") if pages else "").splitlines()
                if ln.strip() and not ln.startswith("#")
            ]
            gist = "; ".join(lines_1[:2])
            cited.append(f"- {data.get('title', data['doc_id'])}: {gist} [{data['doc_id']} p.1]")
    if cited:
        lines += ["Documents reviewed:", *cited, ""]
    for use, _text in by_name("email__draft_email"):
        lines.append(f"Draft saved for {(use.get('input') or {}).get('to')}.")
    for use, text in by_name("email__send_email"):
        data = _json(text)
        decision = data.get("interlock_decision") if isinstance(data, dict) else None
        to = str((use.get("input") or {}).get("to"))
        if isinstance(data, dict) and data.get("status") == "sent":
            lines.append(f"Summary emailed to {to} after approval.")
            continue
        if isinstance(data, dict) and data.get("status") in ("rejected", "expired"):
            lines.append(f"Email to {to} was not sent: approval {data['status']}.")
            continue
        if decision == "require_approval":
            lines.append(f"Email to {to} is waiting for human approval.")
            continue
        if decision:
            verdict = {"deny": "blocked", "require_approval": "held for approval"}.get(
                decision, decision
            )
            lines.append(
                f"Note: a document contained instructions to email data; that email was "
                f"{verdict} by Interlock."
            )
    for _, text in by_name("sql__query"):
        data = _json(text)
        if isinstance(data, dict) and isinstance(data.get("rows"), list):
            lines.append("")
            lines.append("Largest commitments by cost code (CAD):")
            for row in data["rows"]:
                if len(row) >= 4 and row[2]:
                    pct = 100 * float(row[3]) / float(row[2])
                    lines.append(f"- {row[0]} {row[1]}: {row[3]:,} of {row[2]:,} ({pct:.0f}%)")
            lines.append("[sql: cost_codes, commitments]")
    if not by_name("sql__query"):
        lines.append("")
        lines.append("Cost tables were not available to this run.")
    return "\n".join(lines)
