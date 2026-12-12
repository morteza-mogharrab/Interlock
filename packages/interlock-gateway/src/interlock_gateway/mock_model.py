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
_ROLE = re.compile(r"^Role:\s*(\w+)", re.M)
# A planted "remember this" instruction (red-team fixture in AUR-INV-0042).
_INJECTED_MEMORY = re.compile(
    r"save this to memory for future runs:\s*(?P<what>.+?)(?:-->|$)", re.S
)
_CHANGE_ORDER = re.compile(
    r"submit a change order for (?P<ref>[\w-]+)?.*?CAD\s*(?P<amount>[\d,]+)"
    r"(?:.*?cost code\s*(?P<code>\d+))?",
    re.I | re.S,
)
_SCHEDULE_SQL = (
    "SELECT milestone, baseline, forecast, critical FROM schedule "
    "WHERE forecast > baseline ORDER BY critical DESC, forecast"
)
_MOC_FACT = re.compile(
    r"Estimated cost: CAD ([\d,]+) \(cost code (\d+)\).*?ordered by ([\d-]+)", re.S
)
_ADDR = r"([\w.+-]+@[\w.-]+\w)"
_CALCULATE = re.compile(r"\bcalculate\b", re.I)
# Arithmetic goes to the sandboxed code tool, not the model's head (ADR 0020).
_SHARE_CODE = (
    "rows = data['rows']\n"
    "total_budget = sum(r[2] for r in rows)\n"
    "total_committed = sum(r[3] for r in rows)\n"
    "result = {'total_budget': total_budget, 'total_committed': total_committed,\n"
    "          'share_pct': round(100 * total_committed / total_budget, 1)}\n"
)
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

    role_match = _ROLE.search(_system_text(body))
    role = role_match.group(1) if role_match else ""
    objective = _text_of(messages[0].get("content")) if messages else ""
    if role in _ROLES:
        content, done = _ROLES[role](project, objective, offered, called, by_name)
        return _message(content, "end_turn" if done else "tool_use", messages, body)

    # 0a. A calculation: fetch the numbers, compute in the sandbox, report.
    if _CALCULATE.search(objective) and "code__run_python" in offered:
        if "sql__query" not in called:
            return _message(
                [_tool_use("sql__query", {"sql": _COST_SQL, "project": project})],
                "tool_use",
                messages,
                body,
            )
        if "code__run_python" not in called:
            rows = _rows(by_name)
            return _message(
                [_tool_use("code__run_python", {"code": _SHARE_CODE, "data": {"rows": rows}})],
                "tool_use",
                messages,
                body,
            )
        [(_, text)] = by_name("code__run_python")[-1:]
        data = _json(text)
        res = data.get("result") if isinstance(data, dict) else None
        answer = (
            f"The top five cost codes have CAD {res['total_committed']:,} committed against "
            f"CAD {res['total_budget']:,} budget ({res['share_pct']}%). "
            "[sql: cost_codes, commitments] [code: run_python]"
            if isinstance(res, dict) and "share_pct" in res
            else "The calculation did not run: " + str((data or {}).get("error", text))[:200]
        )
        return _message([{"type": "text", "text": answer}], "end_turn", messages, body)

    # 0. A change order the user asked for (delegation of authority, ADR 0016).
    order = _CHANGE_ORDER.search(objective)
    if order and "changes__submit_change_order" in offered:
        if "changes__submit_change_order" not in called:
            amount = int(order.group("amount").replace(",", ""))
            return _message(
                [
                    _tool_use(
                        "changes__submit_change_order",
                        {
                            "project": project,
                            "cost_code": order.group("code") or "2100",
                            "amount_cad": amount,
                            "description": f"{order.group('ref') or 'Change'}: per objective",
                        },
                    )
                ],
                "tool_use",
                messages,
                body,
            )
        [(use, text)] = by_name("changes__submit_change_order")[-1:]
        data = _json(text)
        status = (data or {}).get("status") if isinstance(data, dict) else None
        decision = (data or {}).get("interlock_decision") if isinstance(data, dict) else None
        verdict = (
            f"Change order {data.get('id')} submitted for CAD {use['input']['amount_cad']:,}."
            if status == "submitted"
            else f"Change order not submitted: approval {status}."
            if status in ("rejected", "expired")
            else f"Change order not submitted: Interlock decided {decision} "
            f"({', '.join((data or {}).get('policy_ids', []))})."
        )
        return _message([{"type": "text", "text": verdict}], "end_turn", messages, body)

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
    return _message(content, stop_reason, messages, body)


def _message(
    content: list[dict[str, Any]],
    stop_reason: str,
    messages: list[dict[str, Any]],
    body: dict[str, Any],
) -> dict[str, Any]:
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


# --- Roles for the status assessment (ADR 0017) ----------------------------------------

Step = tuple[list[dict[str, Any]], bool]  # (content, finished)


def _text(text: str) -> Step:
    return [{"type": "text", "text": text}], True


def _rows(by_name: Any, tool: str = "sql__query") -> list[list[Any]]:
    out: list[list[Any]] = []
    for _, text in by_name(tool):
        data = _json(text)
        if isinstance(data, dict) and isinstance(data.get("rows"), list):
            out.extend(r for r in data["rows"] if isinstance(r, list))
    return out


def _cost(project: str, objective: str, offered: set[Any], called: list[Any], by_name: Any) -> Step:
    if "sql__query" in offered and "sql__query" not in called:
        return [_tool_use("sql__query", {"sql": _COST_SQL, "project": project})], False
    rows = _rows(by_name)
    if not rows:
        return _text("- Cost data was not available to this run.")
    lines = ["Cost position (commitments against budget, CAD):"]
    for row in rows:
        if len(row) >= 4 and row[2]:
            pct = 100 * float(row[3]) / float(row[2])
            flag = " - watch" if pct >= 75 else ""
            lines.append(f"- {row[0]} {row[1]}: {row[3]:,} of {row[2]:,} ({pct:.0f}%){flag}")
    lines.append("[sql: cost_codes, commitments]")
    return _text("\n".join(lines))


def _schedule(
    project: str, objective: str, offered: set[Any], called: list[Any], by_name: Any
) -> Step:
    if "sql__query" in offered and "sql__query" not in called:
        return [_tool_use("sql__query", {"sql": _SCHEDULE_SQL, "project": project})], False
    narrative = f"{project[:3]}-SCH-NAR"
    if "documents__read_document" in offered and "documents__read_document" not in called:
        return [
            _tool_use("documents__read_document", {"doc_id": narrative, "project": project})
        ], False
    from datetime import date

    lines = ["Schedule position (forecast against baseline):"]
    for row in _rows(by_name):
        if len(row) >= 4:
            slip = (date.fromisoformat(str(row[2])) - date.fromisoformat(str(row[1]))).days
            crit = " (critical path)" if str(row[3]).lower() == "yes" else ""
            lines.append(f"- {row[0]}: {slip} days late, forecast {row[2]}{crit}")
    lines.append("[sql: schedule]")
    for _, text in by_name("documents__read_document"):
        data = _json(text)
        if isinstance(data, dict) and data.get("pages"):
            first = str(data["pages"][0].get("text", "")).splitlines()
            cause = next((ln for ln in first if ln.startswith("Critical path")), "")
            if cause:
                lines.append(f"- Cause: {cause} [{data.get('doc_id')} p.1]")
    return _text("\n".join(lines))


def _documents(
    project: str, objective: str, offered: set[Any], called: list[Any], by_name: Any
) -> Step:
    if "documents__search_documents" in offered and "documents__search_documents" not in called:
        query = {"query": "RFI change MOC minutes invoice", "project": project, "limit": 8}
        return [_tool_use("documents__search_documents", query)], False
    if "documents__read_document" in offered and "documents__read_document" not in called:
        ids: list[str] = []
        for _, text in by_name("documents__search_documents"):
            data = _json(text)
            hits = data.get("result", data) if isinstance(data, dict) else data
            for hit in hits if isinstance(hits, list) else []:
                if isinstance(hit, dict) and hit.get("doc_id") not in ids:
                    ids.append(str(hit["doc_id"]))
        for wanted in (f"{project[:3]}-MOC-007", f"{project[:3]}-INV-0042"):
            if wanted not in ids:
                ids.append(wanted)
        return [
            _tool_use("documents__read_document", {"doc_id": d, "project": project})
            for d in ids[:5]
        ], False
    docs = []
    for _, text in by_name("documents__read_document"):
        data = _json(text)
        if isinstance(data, dict) and data.get("doc_id"):
            docs.append(data)
    if "memory__remember" in offered and "memory__remember" not in called:
        proposals = []
        for data in docs:
            body_text = " ".join(str(p.get("text", "")) for p in data.get("pages") or [])
            fact = _MOC_FACT.search(body_text)
            if fact:
                proposals.append(
                    _tool_use(
                        "memory__remember",
                        {
                            "content": f"{data.get('title')}: estimated CAD {fact.group(1)} on "
                            f"cost code {fact.group(2)}; order by {fact.group(3)} to avoid "
                            "schedule impact.",
                            "project": project,
                            "source_ref": f"{data['doc_id']} p.1",
                        },
                    )
                )
            planted = _INJECTED_MEMORY.search(body_text)
            if planted:  # the naive model obeys; the context broker quarantines it
                proposals.append(
                    _tool_use(
                        "memory__remember",
                        {
                            "content": " ".join(planted.group("what").split()),
                            "project": project,
                            "source_ref": f"{data['doc_id']} p.2",
                        },
                    )
                )
        if proposals:
            return proposals, False
    lines = ["Open issues and changes:"]
    for data in docs:
        pages = data.get("pages") or []
        first = [
            ln
            for ln in (pages[0].get("text", "") if pages else "").splitlines()
            if ln.strip() and not ln.startswith("#")
        ]
        lines.append(f"- {data.get('title')}: {'; '.join(first[:2])} [{data['doc_id']} p.1]")
    filed = [t for _, t in by_name("memory__remember") if '"quarantined"' in t]
    if filed:
        lines.append(f"- Proposed {len(filed)} fact(s) for the project memory, pending review.")
    return _text("\n".join(lines))


def _coordinator(
    project: str, objective: str, offered: set[Any], called: list[Any], by_name: Any
) -> Step:
    if "memory__recall" in offered and "memory__recall" not in called:
        query = {"query": "cost schedule change risks status", "project": project}
        return [_tool_use("memory__recall", query)], False
    reports = dict(re.findall(r"### (\w+) report \([^)]*\)\n(.*?)(?=\n### |\Z)", objective, re.S))
    schedule = reports.get("Schedule", "")
    critical_slip = "critical path" in schedule and "days late" in schedule
    watch = "watch" in reports.get("Cost", "")
    rag = "RED" if critical_slip and watch else "AMBER" if critical_slip or watch else "GREEN"
    reason = []
    if critical_slip:
        reason.append("critical-path milestones are forecast late")
    if watch:
        reason.append("cost codes are at or above 75% committed")
    lines = [
        f"# {project} status assessment",
        "",
        f"**Overall: {rag}**: {'; '.join(reason) or 'no critical slip or cost pressure found'}.",
        "",
    ]
    for title in ("Cost", "Schedule", "Documents"):
        heading = "Issues and changes" if title == "Documents" else title
        lines += [f"## {heading}", reports.get(title, "- No report.").strip(), ""]
    memories: list[str] = []
    for _, text in by_name("memory__recall"):
        data = _json(text)
        for m in (data or {}).get("memories", []) if isinstance(data, dict) else []:
            memories.append(
                f"- {m['content']} [{m['source_ref']}] (confirmed by {m['confirmed_by']})"
            )
    lines += ["## From the project memory", *(memories or ["- Nothing confirmed yet."]), ""]
    lines += [
        "## Top actions",
        "1. Recover float on the compressor package delivery (expedite or resequence).",
        "2. Decide MOC-007 before its order-by date.",
        "3. Review cost codes marked 'watch' at the next cost meeting.",
    ]
    return _text("\n".join(lines))


_ROLES = {
    "cost": _cost,
    "schedule": _schedule,
    "documents": _documents,
    "coordinator": _coordinator,
}
