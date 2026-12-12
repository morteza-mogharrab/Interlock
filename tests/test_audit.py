from __future__ import annotations

import itertools

from sqlalchemy import select, text

from interlock_core import audit
from interlock_core.db import session_scope
from interlock_core.models import AuditEvent


def _rec(i: int) -> audit.AuditRecord:
    return audit.AuditRecord(
        tenant="t",
        agent="agent:a",
        action="tools/call",
        resource=f"documents/read_document#{i}",
        decision="allow",
        policy_ids=("p",),
        detail={"i": i},
    )


def test_chain_appends_and_verifies(sessions) -> None:
    with session_scope(sessions) as s:
        for i in range(5):
            audit.append(s, _rec(i))
    with session_scope(sessions) as s:
        events = s.execute(select(AuditEvent).order_by(AuditEvent.seq)).scalars().all()
        assert events[0].prev_hash == audit.GENESIS_HASH
        assert all(b.prev_hash == a.hash for a, b in itertools.pairwise(events))
        result = audit.verify_chain(s)
    assert result.ok and result.checked == 5


def test_tampered_row_is_detected(sessions, engine) -> None:
    with session_scope(sessions) as s:
        for i in range(4):
            audit.append(s, _rec(i))
    # Tests build tables with create_all (no trigger) so tampering is possible here;
    # test_migrations.py checks the trigger that blocks it in real deployments.
    with engine.begin() as conn:
        conn.execute(text("UPDATE audit_event SET decision='deny' WHERE seq=2"))
    with session_scope(sessions) as s:
        result = audit.verify_chain(s)
    assert not result.ok
    assert result.first_bad_seq == 2


def test_deleted_row_is_detected(sessions, engine) -> None:
    with session_scope(sessions) as s:
        for i in range(4):
            audit.append(s, _rec(i))
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM audit_event WHERE seq=2"))
    with session_scope(sessions) as s:
        result = audit.verify_chain(s)
    assert not result.ok and result.first_bad_seq == 3


def test_hash_is_stable_across_reload(sessions) -> None:
    with session_scope(sessions) as s:
        e = audit.append(s, _rec(1))
        h = e.hash
    with session_scope(sessions) as s:
        again = s.execute(select(AuditEvent)).scalar_one()
        assert audit.compute_hash(again.prev_hash, again) == h


def test_concurrent_appends_never_fork_the_chain(sessions) -> None:
    """Parallel writers (e.g. specialist runs) each read the chain head under a lock."""
    import threading

    from interlock_core.db import session_scope as scope

    errors: list[BaseException] = []

    def write(n: int) -> None:
        try:
            for i in range(10):
                with scope(sessions) as s:
                    audit.append(
                        s,
                        audit.AuditRecord(
                            tenant="aurora-energy",
                            agent=f"agent-{n}",
                            action="test/concurrent",
                            resource=f"r{i}",
                            decision="allow",
                        ),
                    )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    with session_scope(sessions) as s:
        result = audit.verify_chain(s)
    assert result.ok, result
