# Contributing

1. `uv sync` then `make check` must pass before and after your change.
2. Decisions that change architecture, security or a public interface need an ADR in
   `docs/adr/` (copy `0000-template.md`).
3. Security-relevant changes (gateway, policy, tokens, audit) need a test that fails
   without the change.
4. Commits: imperative mood, one logical change each.
