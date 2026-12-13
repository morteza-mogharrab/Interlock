# 0020. Model-written code runs in a layered sandbox

- Status: accepted
- Date: 2026-12-12 (Phase 4)

## Context
Agents are bad at arithmetic and good at writing small programs. A code tool removes a
class of wrong-number errors from reports, and it is the most dangerous tool an agent
can have (ASI05): arbitrary code chosen by a model that may be reading attacker text.

## Decision
The `code` MCP server (`run_python`) runs each call in a fresh interpreter with four
layers, outermost first. Only the first is a security boundary in the strict sense; the
others make escape attempts fail loudly and cheaply.

1. **Container and network.** `tool-code` sits on its own internal `sandbox` network
   shared only with the gateway (it cannot even see the other tool servers), read-only
   root, non-root user, no capabilities, `pids_limit`, memory and CPU caps.
   `make up-gvisor` (`docker-compose.gvisor.yml`) runs it, `tool-sql`, the worker and
   the agent under gVisor's user-space kernel on Linux hosts with `runsc`.
2. **Fresh process.** `python -I -S -B`, empty environment, private temporary
   directory, killed at the wall-clock timeout (5 s).
3. **Resource limits.** `setrlimit` on CPU seconds, address space (256 MiB), file size
   (0), open files, core dumps, and no new processes.
4. **Audit-hook allow-list (PEP 578).** Installed before user code runs: any audit
   event outside a short allow-list (compile, exec, attribute access, frames) raises,
   so sockets, subprocesses, `os.system`/`exec`/`fork`/`kill`, file `open`, directory
   listings, environment changes and `ctypes` all fail. Imports are limited to math,
   statistics, json, re, decimal, fractions, datetime, collections, itertools,
   functools, operator and string. User code cannot remove an audit hook.

Data goes in as JSON (`data`), the answer comes back as JSON (`result`) plus captured
stdout, both size-limited. The tool is registered with risk `compute` and is listed only
in the project analyst's version.

### Platforms
Linux (the Compose stack, CI, any production host) applies every limit: CPU time, address
space (256 MB), file size (0), open files (16), core dumps and, for a non-root user,
processes (0). If any of them cannot be set, `run()` returns an error and no code runs.

macOS is supported only for local development and `make test`. There the limits are best
effort: **RLIMIT_AS is not enforced by macOS, so there is no memory cap**, and any other
limit the kernel rejects (`sandbox.unenforced_limits()` lists them) is skipped. The
audit hook (no files, sockets, subprocesses or unlisted imports), the empty environment,
the temp directory, the CPU limit and the wall timeout still apply. Never serve the code
tool from a macOS host; run it in the Linux container.

## Consequences
Audit hooks are not a boundary against a determined attacker with an interpreter bug;
that is why layer 1 exists and why gVisor is offered. Docker Desktop on macOS cannot use
gVisor, so local runs rely on layers 1 to 4 without it. A WebAssembly runtime is the
alternative if Python's breadth is ever not needed.
