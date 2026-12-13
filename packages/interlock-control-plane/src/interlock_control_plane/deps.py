"""FastAPI dependencies shared by the control plane's routes."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session


def get_db(request: Request) -> Iterator[Session]:
    s: Session = request.app.state.sessions()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


# scope="function" commits before the response is sent. FastAPI's default for a yield
# dependency is "request", which commits after the client already has its 2xx: a client
# that acts on the reply at once (create an agent, then add its version) can then reach
# a fresh session that does not see the write yet, and a failed commit would hide behind
# a success. Every route and auth dependency must use this alias, not Depends(get_db).
DB = Annotated[Session, Depends(get_db, scope="function")]
