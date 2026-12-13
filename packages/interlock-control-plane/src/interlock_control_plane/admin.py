"""``interlock-admin``: operator commands that do not belong behind an HTTP endpoint.

    interlock-admin anchor [--dir .anchors]      sign the current head of the audit chain
    interlock-admin verify-anchors [--dir ...]   check every anchor against the ledger
    interlock-admin rotate-key                   start signing run tokens with a new key
    interlock-admin seed                         (re)seed the synthetic tenant
    interlock-admin apply workload.yaml          apply a workload through the API (v1.0)

Why anchors: the hash chain proves no row was changed *relative to the rows after it*,
but someone with database access could rewrite the whole tail and recompute hashes. A
signed anchor taken periodically and stored outside the database (in production, an S3
bucket with Object Lock: INTERLOCK_ANCHOR_BACKEND=s3) pins the chain head at a point in
time, so a rewritten tail no longer matches.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from interlock_core import audit
from interlock_core.config import Settings, get_settings
from interlock_core.db import make_engine, make_session_factory, session_scope
from interlock_core.keys import JwksVerifierKeys, generate_signing_key, jwks, signer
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
    claims = {
        "iss": settings.token_issuer,
        "sub": "audit-chain",
        "jti": str(uuid.uuid4()),
        "iat": int(datetime.now(UTC).timestamp()),
        "seq": head.seq,
        "hash": head.hash,
        "events": count,
    }
    token = signer(s, settings).sign_jwt(claims, headers={"typ": ANCHOR_TYPE})
    name = f"anchor-{head.seq:010d}.jwt"
    where = anchor_store(settings, directory).put(name, token)
    return {"file": where, **claims}


class DirAnchors:
    """Anchors as files in a directory (dev, or a volume you back up elsewhere)."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def put(self, name: str, token: str) -> str:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / name
        path.write_text(token + "\n")
        return str(path)

    def items(self) -> list[tuple[str, str]]:
        return [
            (p.name, p.read_text().strip()) for p in sorted(self.directory.glob("anchor-*.jwt"))
        ]


class S3Anchors:
    """Anchors in S3 with Object Lock (compliance mode): write once, and nobody can delete
    or overwrite them before the retention date, not even the account root (ADR 0022)."""

    def __init__(self, bucket: str, prefix: str, retention_days: int, client: Any) -> None:
        self.bucket, self.prefix, self.days, self._s3 = bucket, prefix, retention_days, client

    def put(self, name: str, token: str) -> str:
        key = f"{self.prefix}{name}"
        self._s3.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=(token + "\n").encode(),
            ContentType="application/jwt",
            ObjectLockMode="COMPLIANCE",
            ObjectLockRetainUntilDate=datetime.now(UTC) + timedelta(days=self.days),
            ChecksumAlgorithm="SHA256",
        )
        return f"s3://{self.bucket}/{key}"

    def items(self) -> list[tuple[str, str]]:
        out = []
        pages = self._s3.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=self.prefix
        )
        for page in pages:
            for obj in page.get("Contents", []):
                name = obj["Key"][len(self.prefix) :]
                if name.startswith("anchor-") and name.endswith(".jwt"):
                    body = self._s3.get_object(Bucket=self.bucket, Key=obj["Key"])["Body"]
                    out.append((name, body.read().decode().strip()))
        return sorted(out)


def anchor_store(settings: Settings, directory: Path, client: Any = None) -> DirAnchors | S3Anchors:
    if settings.anchor_backend == "s3":
        if not settings.anchor_s3_bucket:
            raise SystemExit("INTERLOCK_ANCHOR_BACKEND=s3 needs INTERLOCK_ANCHOR_S3_BUCKET")
        if client is None:
            import boto3

            client = boto3.client("s3", region_name=settings.aws_region or None)
        return S3Anchors(
            settings.anchor_s3_bucket,
            settings.anchor_s3_prefix,
            settings.anchor_retention_days,
            client,
        )
    return DirAnchors(directory)


def verify_anchors(
    s: Session, directory: Path, settings: Settings | None = None
) -> list[dict[str, Any]]:
    settings = settings or get_settings()
    keys = JwksVerifierKeys(static=jwks(s, settings))
    chain = audit.verify_chain(s)
    out: list[dict[str, Any]] = []
    for name, token in anchor_store(settings, directory).items():
        entry: dict[str, Any] = {"file": name}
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


def _apply(args: argparse.Namespace) -> None:
    import httpx

    from interlock_control_plane.workload import WorkloadError, apply

    if not args.control_plane or not args.token:
        sys.exit(
            "apply needs --control-plane and --token (or INTERLOCK_CP_URL, INTERLOCK_ADMIN_TOKEN)"
        )
    headers = {"Authorization": f"Bearer {args.token}"}
    with httpx.Client(base_url=args.control_plane, headers=headers, timeout=30) as http:
        try:
            report = apply(args.manifest, http, approve_manifests=args.approve_manifests)
        except WorkloadError as exc:
            sys.exit(f"apply failed: {exc}")
    print("\n".join(report.lines()))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="interlock-admin")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("anchor", "verify-anchors"):
        p = sub.add_parser(name)
        p.add_argument("--dir", default=None, help="anchor directory (INTERLOCK_ANCHOR_DIR)")
    sub.add_parser("rotate-key")
    sub.add_parser("seed")
    p = sub.add_parser("apply", help="apply a workload manifest through the control-plane API")
    p.add_argument("manifest", type=Path)
    p.add_argument("--control-plane", default=os.environ.get("INTERLOCK_CP_URL", ""))
    p.add_argument(
        "--token",
        default=os.environ.get("INTERLOCK_ADMIN_TOKEN", ""),
        help="an admin's bearer token (OIDC access token or dev key); INTERLOCK_ADMIN_TOKEN",
    )
    p.add_argument(
        "--approve-manifests",
        action="store_true",
        help="approve tool manifests the gateway has observed but nobody approved yet",
    )
    args = parser.parse_args(argv)
    if args.cmd == "apply":
        _apply(args)
        return

    settings = get_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    directory = Path(getattr(args, "dir", None) or settings.anchor_dir)
    with session_scope(factory) as s:
        if args.cmd == "anchor":
            print(json.dumps(create_anchor(s, settings, directory), indent=2))
        elif args.cmd == "verify-anchors":
            results = verify_anchors(s, directory, settings)
            for r in results:
                print(
                    ("OK   " if r["ok"] else "FAIL ")
                    + r["file"]
                    + ("" if r["ok"] else f"  {r['reason']}")
                )
            if not results:
                print("no anchors found")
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
