"""v1.0 production backends (ADR 0022): KMS signing, S3 Object Lock anchors, a rate
limiter shared by several gateway replicas, and Temporal Cloud connections. AWS is
simulated with moto; nothing leaves the machine."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from interlock_core import keys as keymod  # noqa: E402
from interlock_core.keys import JwksVerifierKeys, KmsSigner, jwks, signer  # noqa: E402
from interlock_core.tokens import issue_run_token, verify_run_token  # noqa: E402

REGION = "ca-central-1"


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with moto.mock_aws():
        keymod._KMS_CLIENTS.clear()
        keymod._KMS_JWKS.clear()
        yield
    keymod._KMS_CLIENTS.clear()
    keymod._KMS_JWKS.clear()


def _kms_key() -> str:
    kms = boto3.client("kms", region_name=REGION)
    return str(kms.create_key(KeySpec="RSA_2048", KeyUsage="SIGN_VERIFY")["KeyMetadata"]["KeyId"])


def _token(settings, signer_) -> str:
    return issue_run_token(
        settings,
        signer_,
        agent_id="a1",
        agent_slug="document-agent",
        agent_version=1,
        tenant="aurora-energy",
        run_id="r1",
        project="AURORA",
        on_behalf_of="pm.aurora@aurora-energy.example",
    )


def test_kms_signs_run_tokens_and_publishes_its_key(aws, settings, sessions) -> None:
    from interlock_core.db import session_scope

    old, new = _kms_key(), _kms_key()
    kms_settings = settings.model_copy(
        update={"signing_backend": "kms", "kms_key_ids": f"{new},{old}", "aws_region": REGION}
    )
    with session_scope(sessions) as s:
        active = signer(s, kms_settings)
        assert isinstance(active, KmsSigner) and active.key_id == new
        doc = jwks(s, kms_settings)
    kids = {k["kid"] for k in doc["keys"]}
    assert {keymod.kms_kid(new), keymod.kms_kid(old)} <= kids  # the retired key stays published
    token = _token(kms_settings, active)
    claims = verify_run_token(kms_settings, JwksVerifierKeys(static=doc), token)
    assert claims.run_id == "r1" and claims.project == "AURORA"
    # A token signed by the retired key still verifies until it expires.
    legacy = _token(kms_settings, KmsSigner(old, keymod.kms_client(kms_settings)))
    assert verify_run_token(kms_settings, JwksVerifierKeys(static=doc), legacy).run_id == "r1"


def test_kms_backend_needs_a_key(settings, sessions) -> None:
    from interlock_core.db import session_scope

    with session_scope(sessions) as s, pytest.raises(RuntimeError, match="KMS_KEY_IDS"):
        signer(s, settings.model_copy(update={"signing_backend": "kms"}))


def test_control_plane_jwks_serves_kms_keys(aws, settings, sessions) -> None:
    from fastapi.testclient import TestClient

    from interlock_control_plane.app import create_app

    key = _kms_key()
    kms_settings = settings.model_copy(
        update={"signing_backend": "kms", "kms_key_ids": key, "aws_region": REGION}
    )
    with TestClient(create_app(kms_settings, session_factory=sessions)) as c:
        kids = {k["kid"] for k in c.get("/.well-known/jwks.json").json()["keys"]}
        assert keymod.kms_kid(key) in kids
        run = c.post(
            "/v1/runs",
            json={"agent_slug": "document-agent", "project": "AURORA", "objective": "x"},
            headers={"Authorization": "Bearer dev-pm"},
        )
        assert run.status_code == 201, run.text
        import jwt

        assert jwt.get_unverified_header(run.json()["token"])["kid"] == keymod.kms_kid(key)


def test_anchors_go_to_s3_with_object_lock(aws, settings, sessions, tmp_path: Path) -> None:
    from interlock_control_plane.admin import create_anchor, verify_anchors
    from interlock_core import audit
    from interlock_core.db import session_scope

    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(
        Bucket="interlock-anchors-test",
        CreateBucketConfiguration={"LocationConstraint": REGION},
        ObjectLockEnabledForBucket=True,
    )
    s3_settings = settings.model_copy(
        update={
            "anchor_backend": "s3",
            "anchor_s3_bucket": "interlock-anchors-test",
            "aws_region": REGION,
        }
    )
    with session_scope(sessions) as s:
        audit.append(
            s,
            audit.AuditRecord(
                tenant="aurora-energy",
                agent="human:test",
                action="test/event",
                resource="r",
                decision="allow",
            ),
        )
    with session_scope(sessions) as s:
        made = create_anchor(s, s3_settings, tmp_path)
    assert made["file"].startswith("s3://interlock-anchors-test/anchors/anchor-")
    head = s3.head_object(Bucket="interlock-anchors-test", Key=made["file"].split("/", 3)[3])
    assert head["ObjectLockMode"] == "COMPLIANCE"
    with session_scope(sessions) as s:
        results = verify_anchors(s, tmp_path, s3_settings)
    assert [r["ok"] for r in results] == [True]
    versions = s3.list_object_versions(Bucket="interlock-anchors-test")["Versions"]
    with pytest.raises(Exception, match=r"AccessDenied|locked|WORM|Object"):
        s3.delete_object(
            Bucket="interlock-anchors-test",
            Key=versions[0]["Key"],
            VersionId=versions[0]["VersionId"],
        )


def test_replicas_share_one_rate_limit(sessions) -> None:
    from interlock_gateway.limits import DbLimiter

    clock = [600.0]  # the start of a minute
    a, b = DbLimiter(sessions, now=lambda: clock[0]), DbLimiter(sessions, now=lambda: clock[0])
    allowed = [lim.allow("run:r1", 4) for lim in (a, b, a, b, a, b)]
    assert allowed == [True, True, True, True, False, False]
    assert a.allow("run:other", 4)  # keys are independent
    clock[0] += 60  # next minute: last minute's six calls still weigh fully at its start
    assert not b.allow("run:r1", 4)
    clock[0] += 59  # almost a minute later the old window barely counts
    assert a.allow("run:r1", 4)


def test_gateway_uses_the_shared_limiter_when_asked(settings, sessions, keys) -> None:
    from fastapi.testclient import TestClient

    from interlock_gateway.app import create_app
    from interlock_gateway.limits import DbLimiter, SlidingWindowLimiter

    with TestClient(create_app(settings, session_factory=sessions, keys=keys)) as c:
        assert isinstance(c.app.state.gw.limiter, SlidingWindowLimiter)
    shared = settings.model_copy(update={"rate_limit_backend": "db"})
    with TestClient(create_app(shared, session_factory=sessions, keys=keys)) as c:
        assert isinstance(c.app.state.gw.limiter, DbLimiter)


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        ({"temporal_api_key": "tc-key"}, {"api_key": "tc-key", "tls": True}),
        ({"temporal_tls": True}, {"tls": True}),
        ({}, {"tls": False}),
    ],
)
async def test_temporal_cloud_connections(settings, monkeypatch, update, expected) -> None:
    from interlock_core import temporal

    seen = {}

    async def fake_connect(address, **kw):
        seen.update(kw, address=address)
        return object()

    monkeypatch.setattr(temporal.Client, "connect", fake_connect)
    cfg = settings.model_copy(
        update={"temporal_address": "ns.a1b2c.tmprl.cloud:7233", "temporal_namespace": "ns.a1b2c"}
        | update
    )
    await temporal.connect(cfg)
    assert seen["namespace"] == "ns.a1b2c"
    for k, v in expected.items():
        assert seen[k] == v
    if "api_key" not in expected:
        assert "api_key" not in seen
    assert os.environ.get("INTERLOCK_TEMPORAL_API_KEY") is None


def test_production_seed_has_no_demo_data(settings, engine) -> None:
    """With seed_demo off only the bootstrap admin exists: no synthetic people, projects
    or agents, and no database signing key when KMS signs."""
    from sqlalchemy import func, select

    from interlock_control_plane.seed import seed
    from interlock_core.db import make_session_factory, session_scope
    from interlock_core.models import Agent, AppUser, Project, SigningKey

    sessions = make_session_factory(engine)
    prod = settings.model_copy(
        update={
            "seed_demo": False,
            "bootstrap_admin": " First.Admin@Example.com ",
            "signing_backend": "kms",
        }
    )
    with session_scope(sessions) as s:
        seed(s, prod)
        seed(s, prod)  # idempotent
    with session_scope(sessions) as s:
        users = s.execute(select(AppUser)).scalars().all()
        assert [u.email for u in users] == ["first.admin@example.com"]
        assert "admin" in users[0].roles
        assert s.execute(select(func.count()).select_from(Project)).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(Agent)).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(SigningKey)).scalar_one() == 0
