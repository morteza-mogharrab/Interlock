"""Audit anchoring and key rotation (interlock-admin)."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select, text

from interlock_control_plane.admin import create_anchor, rotate_key, verify_anchors
from interlock_core import audit
from interlock_core.db import session_scope
from interlock_core.keys import active_key, jwks
from interlock_core.models import AuditEvent


def _events(sessions, n: int) -> None:
    with session_scope(sessions) as s:
        for i in range(n):
            audit.append(
                s,
                audit.AuditRecord(
                    tenant="t",
                    agent="agent:a",
                    action="tools/call",
                    resource=f"r{i}",
                    decision="allow",
                ),
            )


def test_anchor_round_trip(sessions, settings, tmp_path: Path) -> None:
    _events(sessions, 3)
    with session_scope(sessions) as s:
        anchor = create_anchor(s, settings, tmp_path)
        assert anchor["events"] == 3
        _events_in = verify_anchors(s, tmp_path)
    assert [r["ok"] for r in _events_in] == [True]


def test_rewritten_tail_no_longer_matches_anchor(sessions, settings, engine, tmp_path) -> None:
    """Even a consistent rewrite (hashes recomputed) is caught by an anchor."""
    _events(sessions, 3)
    with session_scope(sessions) as s:
        create_anchor(s, settings, tmp_path)
        rows = s.execute(select(AuditEvent).order_by(AuditEvent.seq)).scalars().all()
        prev = rows[1].hash
        forged = rows[2]
        forged.resource = "something-else"
        new_hash = audit.compute_hash(prev, forged)
        s.expunge_all()
    if engine.dialect.name == "postgresql":
        return  # the append-only trigger already refuses the UPDATE; covered elsewhere
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE audit_event SET resource='something-else', hash=:h WHERE seq=:q"),
            {"h": new_hash, "q": forged.seq},
        )
    with session_scope(sessions) as s:
        assert audit.verify_chain(s).ok  # the chain alone cannot see a consistent rewrite...
        results = verify_anchors(s, tmp_path)
    assert results[0]["ok"] is False and "differs" in results[0]["reason"]  # ...the anchor can


def test_tampered_anchor_signature_fails(sessions, settings, tmp_path) -> None:
    _events(sessions, 1)
    with session_scope(sessions) as s:
        info = create_anchor(s, settings, tmp_path)
    path = Path(info["file"])
    head, payload, sig = path.read_text().strip().split(".")
    path.write_text(f"{head}.{payload}.{sig[:-4]}AAAA")
    with session_scope(sessions) as s:
        assert verify_anchors(s, tmp_path)[0]["ok"] is False


def test_key_rotation_keeps_old_keys_published(sessions) -> None:
    with session_scope(sessions) as s:
        old = active_key(s).kid
        new = rotate_key(s)
    with session_scope(sessions) as s:
        assert active_key(s).kid == new != old
        assert {k["kid"] for k in jwks(s)["keys"]} >= {old, new}
