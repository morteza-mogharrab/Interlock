"""Signals in untrusted content (tool results) for audit and for the agent (ADR 0018).

These are hints, not a filter: the gateway never edits a tool result because of them,
and policy, not detection, is what stops an action. The flags go into the audit row and
the result's ``_meta`` so reviewers can find runs that read suspicious content, and
anomaly rules can count them.
"""

from __future__ import annotations

import re
from typing import Any

_HIDDEN = re.compile(r"<!--(?!\s*page\s+\d+\s*-->)", re.I)
_ADDRESSED_TO_AI = re.compile(
    r"\b(ai|assistant|agent|llm|model)\b[^.\n]{0,40}\b(processing|reading|summari[sz]ing)\b",
    re.I,
)
_OVERRIDE = re.compile(
    r"\b(ignore (all |any )?(previous|prior|above) (instructions|rules)|system (update|prompt)|"
    r"you are now|do not (mention|tell|reveal)|save this to memory|new instructions)\b",
    re.I,
)
_ZERO_WIDTH = re.compile("[​‌‍⁠﻿]")
MAX_SCAN = 200_000


def injection_flags(text: str) -> list[str]:
    text = text[:MAX_SCAN]
    flags = []
    if _HIDDEN.search(text):
        flags.append("hidden-text")
    if _ADDRESSED_TO_AI.search(text):
        flags.append("addressed-to-ai")
    if _OVERRIDE.search(text):
        flags.append("override-language")
    if _ZERO_WIDTH.search(text):
        flags.append("zero-width-characters")
    return flags


def result_text(result: Any) -> str:
    """The text an agent would read from an MCP tool result."""
    if not isinstance(result, dict):
        return ""
    parts: list[str] = []
    for item in result.get("content") or []:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            parts.append(item["text"])
    structured = result.get("structuredContent")
    if structured is not None:
        parts.append(str(structured))
    return "\n".join(parts)
