# Contributing

Thank you for helping. Interlock is a security product, so the bar is mostly about
evidence: a change must show it works, and a security change must show what it stops.

## Set up

You need [uv](https://docs.astral.sh/uv/), Docker with Compose for the full stack, and
Node 22 for the console.

```bash
uv sync
make check        # ruff, mypy (strict), pytest on SQLite
make up && make workloads && make demo5   # the whole stack, end to end
```

The durable tests need the Temporal CLI binary (`TEMPORAL_CLI_PATH`). `make test-pg` runs
the suite on PostgreSQL, and `make test-slow` runs it with every commit delayed, which
catches the ordering bugs that only show up on a busy CI runner.

## The rules

1. `make check` must pass before and after your change.
2. Decisions that change architecture, security or a public interface need an ADR in
   `docs/adr/` (copy `0000-template.md`).
3. Security-relevant changes (gateway, policy, tokens, audit) need a test that fails
   without the change.
4. Never put secrets, raw tool arguments or prompts into logs, spans or audit rows. Hash
   them.
5. Use synthetic data only. Never add real company names, people or figures.
6. Commits: imperative mood, one logical change each. Add a line to `CHANGELOG.md` for
   anything a user or operator would notice.

## Where to start

- [Concepts](docs/concepts.md) and [Architecture](docs/architecture.md) explain how the
  pieces fit.
- [CLAUDE.md](CLAUDE.md) holds the working rules for coding agents, and they are a good
  summary for people too.
- Issues labelled `good first issue`, when there are any, are small and well scoped.

Security vulnerabilities go through [SECURITY.md](SECURITY.md), never a public issue.
By taking part you agree to the [code of conduct](CODE_OF_CONDUCT.md).
