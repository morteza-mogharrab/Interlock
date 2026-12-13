"""`.env.example` must agree with the Compose defaults. `make up` passes `--env-file .env`,
so a value copied from a stale `.env.example` silently overrides the Compose default
(Phase 3: the director's dev key was missing and the demo got HTTP 401)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_env_example_matches_compose_defaults() -> None:
    env = {}
    for line in (ROOT / ".env.example").read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            env[key] = value
    compose = (ROOT / "deploy/compose/docker-compose.yml").read_text()
    defaults = dict(re.findall(r"\$\{([A-Z0-9_]+):-([^}]*)\}", compose))
    shared = {k for k in env if defaults.get(k)}
    assert {"INTERLOCK_DEV_API_KEYS", "POSTGRES_PASSWORD", "INTERLOCK_WORKER_API_KEY"} <= shared
    drift = {k: (env[k], defaults[k]) for k in shared if env[k] != defaults[k]}
    assert not drift, drift


def test_image_scan_is_vulnerabilities_only_and_secrets_are_scanned_in_source() -> None:
    """Trivy's secret scanner flags docstrings in third-party packages inside the image
    (GitHub Actions, Phase 3). The image scan checks vulnerabilities; secrets are scanned
    in our own source tree, and the image keeps no uv cache."""
    import yaml

    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    trivy = [
        step["with"]
        for job in ci["jobs"].values()
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("aquasecurity/trivy-action")
    ]
    image = [w for w in trivy if "image-ref" in w]
    source = [w for w in trivy if w.get("scan-type") == "fs"]
    assert image and all(w.get("scanners") == "vuln" for w in image)
    assert source and all(w.get("scanners") == "secret" for w in source)
    assert "UV_NO_CACHE=1" in (ROOT / "Dockerfile").read_text()


def test_images_carry_no_pip_and_take_debian_security_fixes() -> None:
    """The runtime images hold only what uv installed. pip's vendored urllib3, msgpack and
    setuptools (listed in pip/_vendor/bom.cdx.json) failed the CI image scan although
    nothing imports them, and the base image lagged Debian security fixes. Findings are
    fixed at the source, never ignored."""
    import yaml

    base = (ROOT / "Dockerfile").read_text().split("FROM base AS", 1)[0]
    assert "apt-get upgrade" in base and "rm -rf /var/lib/apt/lists/*" in base
    assert "pip uninstall -y" in base and "ensurepip/_bundled" in base
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    for job in ci["jobs"].values():
        for step in job["steps"]:
            if str(step.get("uses", "")).startswith("aquasecurity/trivy-action"):
                assert not {"trivyignores", "skip-files"} & set(step["with"]), step
    assert not (ROOT / ".trivyignore").exists()
