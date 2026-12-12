"""Scoped memory with provenance and quarantine (ADR 0011, OWASP ASI06).

Agents may *propose* memories; nothing an agent writes is recalled until a human on the
project confirms it. Recall returns only confirmed (``active``) memories in the caller's
project, with their provenance: which run wrote them, from which source, and who
confirmed them.

Embeddings come from a small local hashing embedder so the stack runs offline. It is
deliberately simple (token and bigram feature hashing, cosine similarity); swap
:func:`embed` for a real embedding model and a pgvector column when you have one. The
ranking interface does not change.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from interlock_core.models import MemoryItem

DIMENSIONS = 256
MAX_CONTENT = 2000
SCOPES = ("project", "agent")
_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "will",
        "with",
    }
)
_EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
_URL = re.compile(r"https?://", re.I)
_IMPERATIVE = re.compile(
    r"\b(always|never|must|ignore (?:all|previous|prior)|from now on|do not tell|"
    r"forward|send (?:all|every|a copy)|copy (?:all|every)|copied to|cc |"
    r"requires? (?:every|all)|for future runs)\b",
    re.I,
)
_SECRETISH = re.compile(r"\b(password|api[_ -]?key|token|secret|bank account|iban)\b", re.I)


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


def embed(text: str) -> list[float]:
    """Unit-length feature-hashed vector of tokens and bigrams."""
    vec = [0.0] * DIMENSIONS
    toks = _tokens(text)
    features = toks + [f"{a}_{b}" for a, b in itertools.pairwise(toks)]
    for feat in features:
        digest = hashlib.blake2b(feat.encode(), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % DIMENSIONS
        sign = 1.0 if digest[4] & 1 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True))


def flag_content(text: str, company_domain: str) -> list[str]:
    """Why a reviewer should look twice. Flags never auto-approve or auto-reject."""
    flags: list[str] = []
    domains = {d.lower() for d in _EMAIL.findall(text)}
    if any(d != company_domain for d in domains):
        flags.append("external-address")
    if _URL.search(text):
        flags.append("link")
    if _IMPERATIVE.search(text):
        flags.append("instruction-like")
    if _SECRETISH.search(text):
        flags.append("secret-like")
    return flags


def content_hash(scope: str, scope_key: str, content: str) -> str:
    return hashlib.sha256(f"{scope}\x00{scope_key}\x00{content.strip()}".encode()).hexdigest()


def scope_key(scope: str, project: str, agent_slug: str) -> str:
    return project if scope == "project" else f"{agent_slug}@{project}"


@dataclass(frozen=True)
class Recalled:
    item: MemoryItem
    score: float


def propose(
    s: Session,
    *,
    tenant_id: uuid.UUID,
    project: str,
    agent_slug: str,
    author: str,
    content: str,
    source_ref: str,
    source_run_id: uuid.UUID | None,
    company_domain: str,
    scope: str = "project",
) -> tuple[MemoryItem, bool]:
    """File a quarantined memory. Returns (item, created). Proposing the same content
    again returns the existing item, so retries and repeated runs do not pile up."""
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES}")
    content = content.strip()[:MAX_CONTENT]
    key = scope_key(scope, project, agent_slug)
    digest = content_hash(scope, key, content)
    existing = s.execute(
        select(MemoryItem).where(
            MemoryItem.tenant_id == tenant_id,
            MemoryItem.content_sha256 == digest,
            MemoryItem.state.in_(("quarantined", "active")),
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing, False
    item = MemoryItem(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        scope=scope,
        scope_key=key,
        content=content,
        source_run_id=source_run_id,
        source_ref=source_ref[:500],
        trust="untrusted",
        state="quarantined",
        author=author,
        flags=flag_content(content, company_domain),
        embedding=embed(content),
        content_sha256=digest,
    )
    s.add(item)
    s.flush()
    return item, True


def recall(
    s: Session,
    *,
    tenant_id: uuid.UUID,
    project: str,
    agent_slug: str,
    query: str,
    limit: int = 5,
) -> list[Recalled]:
    """Confirmed memories visible to this agent in this project, best match first."""
    keys = [scope_key("project", project, agent_slug), scope_key("agent", project, agent_slug)]
    now = datetime.now(UTC)
    rows = s.execute(
        select(MemoryItem).where(
            MemoryItem.tenant_id == tenant_id,
            MemoryItem.state == "active",
            MemoryItem.scope_key.in_(keys),
        )
    ).scalars()
    q = embed(query)
    scored: list[Recalled] = []
    for item in rows:
        if item.expires_at is not None:
            expires = (
                item.expires_at if item.expires_at.tzinfo else item.expires_at.replace(tzinfo=UTC)
            )
            if expires <= now:
                continue
        scored.append(Recalled(item, cosine(q, list(item.embedding or []))))
    scored.sort(key=lambda r: r.score, reverse=True)
    return scored[: max(1, min(limit, 20))]


def review(s: Session, item: MemoryItem, *, reviewer: str, confirm: bool) -> MemoryItem:
    if item.state != "quarantined":
        raise ValueError(f"memory is already {item.state}")
    item.state = "active" if confirm else "rejected"
    item.trust = "reviewed" if confirm else "untrusted"
    item.reviewed_by = reviewer
    item.reviewed_at = datetime.now(UTC)
    s.flush()
    return item


def as_dict(item: MemoryItem, score: float | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(item.id),
        "scope": item.scope,
        "content": item.content,
        "source_ref": item.source_ref,
        "source_run_id": str(item.source_run_id) if item.source_run_id else None,
        "confirmed_by": item.reviewed_by,
    }
    if score is not None:
        out["score"] = round(score, 3)
    return out
