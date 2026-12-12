"""Run model-written Python with no network, no files, no processes and hard limits.

Layers, outermost first (ADR 0020). Only the first is a real security boundary; the
others make an escape attempt loud and cheap to stop.

1. **The container** (Compose ``tool-code``): its own internal network shared only with
   the gateway, read-only root, non-root user, no capabilities, a pids limit, and the
   gVisor runtime with ``make up-gvisor``.
2. **A fresh interpreter per call**: ``python -I -S``, empty environment, a private
   temporary directory, killed at the wall-clock timeout.
3. **Resource limits** (``setrlimit``): CPU seconds, address space, file size, open files,
   no new processes.
4. **Audit hooks** (PEP 578) installed before user code runs: any socket, subprocess,
   ``os.system``/``exec``/``fork``, ``ctypes``, file ``open`` or import outside a short
   allow-list raises and ends the run. User code cannot remove an audit hook.

Data goes in as JSON (``data``), the answer comes back as JSON (``result``), plus
captured stdout, both truncated.
"""

from __future__ import annotations

import json
import os
import resource
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ALLOWED_MODULES = (
    "math",
    "statistics",
    "json",
    "re",
    "decimal",
    "fractions",
    "datetime",
    "collections",
    "itertools",
    "functools",
    "operator",
    "string",
)
MAX_CODE = 20_000
MAX_DATA = 200_000
MAX_OUTPUT = 20_000

_RUNNER = textwrap.dedent(
    """
    import sys, json, io, contextlib
    ALLOWED = set(sys.argv[1].split(","))
    for _m in ALLOWED:
        __import__(_m)
    _payload = json.loads(sys.stdin.read())
    _out = io.StringIO()
    # Allow-list: every other audit event (sockets, processes, files, directory
    # listings, ctypes, environment, signals, ...) ends the run.
    _ALLOWED_EVENTS = {"compile", "exec", "object.__setattr__", "object.__delattr__",
                       "object.__getattr__", "sys._getframe", "sys._getframemodulename",
                       "sys.excepthook", "builtins.id", "time.sleep"}
    def _hook(event, args):
        if event == "import":
            name = (args[0] or "").split(".")[0]
            if name not in ALLOWED and name not in sys.builtin_module_names:
                raise PermissionError(f"import of {args[0]!r} is not allowed")
            return
        if event not in _ALLOWED_EVENTS:
            raise PermissionError(f"{event} is not allowed")
    sys.addaudithook(_hook)
    _ns = {"data": _payload["data"], "result": None, "__builtins__": __builtins__}
    try:
        with contextlib.redirect_stdout(_out):
            exec(compile(_payload["code"], "<agent code>", "exec"), _ns)
        _res = {"ok": True, "result": _ns.get("result")}
    except BaseException as _e:  # noqa: BLE001
        _res = {"ok": False, "error": f"{type(_e).__name__}: {_e}"}
    _res["stdout"] = _out.getvalue()
    try:
        _text = json.dumps(_res, default=str)
    except (TypeError, ValueError) as _e:
        _text = json.dumps({"ok": False, "error": f"result is not JSON: {_e}", "stdout": ""})
    sys.__stdout__.write(_text)
    """
)


@dataclass(frozen=True)
class Limits:
    wall_seconds: float = 5.0
    cpu_seconds: int = 3
    memory_mb: int = 256
    file_bytes: int = 0  # the runner writes nothing; stdout is a pipe


# Linux (the Compose stack, CI) applies every limit and refuses to run code if one fails.
# macOS, used only for local development and tests, does not enforce RLIMIT_AS and may
# reject others, so there the limits are best effort and the skipped ones are reported in
# ``unenforced_limits()``. The audit hook, the empty environment, the temp directory and
# the wall timeout apply everywhere (ADR 0020).
STRICT_LIMITS = sys.platform.startswith("linux")


def _limit_table(limits: Limits) -> list[tuple[str, int, int]]:
    mem = limits.memory_mb * 1024 * 1024
    table = [
        ("cpu", resource.RLIMIT_CPU, limits.cpu_seconds),
        ("memory", resource.RLIMIT_AS, mem),
        ("file size", resource.RLIMIT_FSIZE, limits.file_bytes),
        ("open files", resource.RLIMIT_NOFILE, 16),
        ("core dumps", resource.RLIMIT_CORE, 0),
    ]
    if hasattr(resource, "RLIMIT_NPROC") and os.getuid() != 0:
        table.append(("processes", resource.RLIMIT_NPROC, 0))
    return table


def _apply_limits(limits: Limits, strict: bool) -> None:  # pragma: no cover - in the child
    for _name, which, value in _limit_table(limits):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            if strict:
                raise
    os.setsid()


def unenforced_limits(limits: Limits | None = None) -> list[str]:
    """Limits this platform rejects (always empty on Linux, where a failure is fatal).

    Probed in a throwaway child so the caller's own limits are untouched."""
    if STRICT_LIMITS:
        return []
    table = _limit_table(limits or Limits())
    probe = (
        "import resource, sys\n"
        "bad = []\n"
        f"for name, which, value in {[(n, w, v) for n, w, v in table]!r}:\n"
        "    try:\n"
        "        resource.setrlimit(which, (value, value))\n"
        "    except (ValueError, OSError):\n"
        "        bad.append(name)\n"
        "print(','.join(bad))\n"
    )
    out = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-I", "-S", "-c", probe], capture_output=True, text=True, check=False
    )
    return [n for n in out.stdout.strip().split(",") if n]


def run(code: str, data: Any = None, limits: Limits | None = None) -> dict[str, Any]:
    """Run ``code`` with ``data`` bound; it should set ``result``. Never raises."""
    limits = limits or Limits()
    if len(code) > MAX_CODE:
        return {"ok": False, "error": f"code is longer than {MAX_CODE} characters"}
    payload = json.dumps({"code": code, "data": data})
    if len(payload) > MAX_DATA + MAX_CODE:
        return {"ok": False, "error": f"data is larger than {MAX_DATA} bytes"}
    with tempfile.TemporaryDirectory(prefix="interlock-code-") as tmp:
        runner = Path(tmp) / "runner.py"
        runner.write_text(_RUNNER)
        runner.chmod(0o500)
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [sys.executable, "-I", "-S", "-B", str(runner), ",".join(ALLOWED_MODULES)],
                input=payload,
                capture_output=True,
                text=True,
                timeout=limits.wall_seconds,
                cwd=tmp,
                env={},
                preexec_fn=lambda: _apply_limits(limits, STRICT_LIMITS),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"timed out after {limits.wall_seconds:g} s"}
        except (OSError, subprocess.SubprocessError) as exc:
            # Fail closed: the sandbox could not be set up, so no code runs.
            return {"ok": False, "error": f"sandbox could not start: {exc}"}
    if proc.returncode != 0 and not proc.stdout:
        reason = "killed by a resource limit" if proc.returncode < 0 else "crashed"
        return {"ok": False, "error": f"{reason} (exit {proc.returncode})"}
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        return {"ok": False, "error": "no result"}
    if not isinstance(out, dict):
        return {"ok": False, "error": "no result"}
    out["stdout"] = str(out.get("stdout", ""))[:MAX_OUTPUT]
    if len(json.dumps(out.get("result"), default=str)) > MAX_OUTPUT:
        out = {"ok": False, "error": f"result is larger than {MAX_OUTPUT} bytes", "stdout": ""}
    return out
