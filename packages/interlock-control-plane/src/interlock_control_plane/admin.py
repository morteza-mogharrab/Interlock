"""``interlock-admin``: operator commands that do not belong behind an HTTP endpoint.

    interlock-admin anchor [--dir .anchors]      sign the current head of the audit chain
    interlock-admin verify-anchors [--dir ...]   check every anchor against the ledger
    interlock-admin rotate-key                   start signing run tokens with a new key
    interlock-admin seed                         (re)seed the synthetic tenant

Why anchors: the hash chain proves no row was changed *relative to the rows after it*,
but someone with database access could rewrite the whole tail and recompute hashes. A
signed anchor taken periodically and stored outside the database (Phase 5: S3 Object
Lock) pins the chain head at a point in time, so a rewritten tail no longer matches.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jwt
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from interlock_core import audit
from interlock_core.config import Settings, get_settings
from interlock_core.db import make_engine, make_session_factory, session_scope
from interlock_core.keys import JwksVerifierKeys, active_key, generate_signing_key, jwks
from interlock_core.models import AuditEvent, SigningKey

ANCHOR_TYPE = "interlock-audit-anchor+jwt"


def create_anchor(s: Session, settings: Settings, directory: Path) -> dict[str, Any]:
    head = s.execute(
        select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(1)
    ).scalar_one_or_none()
    if head is None:
        raise SystemExit("audit ledger is empty; nothing to anchor")
    count = s.execute(select(func.count()).select_from(AuditEvent)).scalar_one()
    result = audit.verify_chain(s)
    if not result.ok:
        raise SystemExit(
            f"refusing to anchor a broken chain (first bad seq {result.first_bad_seq})"
        )
    key = active_key(s)
    claims = {
        "iss": settings.token_issuer,
        "sub": "audit-chain",
        "jti": str(uuid.uuid4()),
        "iat": int(datetime.now(UTC).timestamp()),
        "seq": head.seq,
        "hash": head.hash,
        "events": count,
    }
    token = jwt.encode(
        claims, key.private_pem, algorithm="RS256", headers={"kid": key.kid, "typ": ANCHOR_TYPE}
    )
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"anchor-{head.seq:010d}.jwt"
    path.write_text(token + "\n")
    return {"file": str(path), **claims}


def verify_anchors(s: Session, directory: Path) -> list[dict[str, Any]]:
    keys = JwksVerifierKeys(static=jwks(s))
    chain = audit.verify_chain(s)
    out: list[dict[str, Any]] = []
    for path in sorted(directory.glob("anchor-*.jwt")):
        token = path.read_text().strip()
        entry: dict[str, Any] = {"file": path.name}
        try:
            claims = jwt.decode(
                token,
                keys.resolve(token),
                algorithms=["RS256"],
                options={"require": ["seq", "hash", "iat"]},
            )
        except (jwt.PyJWTError, LookupError, ValueError) as exc:
            out.append(entry | {"ok": False, "reason": f"bad signature: {exc}"})
            continue
        row = s.execute(
            select(AuditEvent).where(AuditEvent.seq == claims["seq"])
        ).scalar_one_or_none()
        if row is None:
            entry |= {"ok": False, "reason": f"event #{claims['seq']} is missing"}
        elif row.hash != claims["hash"]:
            entry |= {"ok": False, "reason": f"event #{claims['seq']} hash differs from anchor"}
        elif not chain.ok and chain.first_bad_seq is not None and chain.first_bad_seq <= row.seq:
            entry |= {"ok": False, "reason": f"chain broken at #{chain.first_bad_seq}"}
        else:
            entry |= {"ok": True, "seq": claims["seq"]}
        out.append(entry)
    return out


def rotate_key(s: Session) -> str:
    s.execute(update(SigningKey).values(active=False))
    key = generate_signing_key()
    s.add(key)
    s.flush()
    return key.kid


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="interlock-admin")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("anchor", "verify-anchors"):
        p = sub.add_parser(name)
        p.add_argument("--dir", default=None, help="anchor directory (INTERLOCK_ANCHOR_DIR)")
    sub.add_parser("rotate-key")
    sub.add_parser("seed")
    args = parser.parse_args(argv)

    settings = get_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    directory = Path(getattr(args, "dir", None) or settings.anchor_dir)
    with session_scope(factory) as s:
        if args.cmd == "anchor":
            print(json.dumps(create_anchor(s, settings, directory), indent=2))
        elif args.cmd == "verify-anchors":
            results = verify_anchors(s, directory)
            for r in results:
                print(
                    ("OK   " if r["ok"] else "FAIL ")
                    + r["file"]
                    + ("" if r["ok"] else f"  {r['reason']}")
                )
            if not results:
                print(f"no anchors in {directory}")
            if not all(r["ok"] for r in results):
                sys.exit(1)
        elif args.cmd == "rotate-key":
            print(f"new signing key {rotate_key(s)}; previous keys stay published for verification")
        elif args.cmd == "seed":
            from interlock_control_plane.seed import seed

            seed(s, settings)
            print("seeded")


if __name__ == "__main__":
    main()
