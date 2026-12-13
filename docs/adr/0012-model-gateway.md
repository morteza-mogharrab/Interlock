# 0012. Model gateway in the mediation gateway

- Status: accepted
- Date: 2026-12-12 (Phase 1)

## Context
Agents need a language model. If an agent holds a provider API key, it can call any
model, spend without limit and leave no record tied to a run or a human. The plan named
LiteLLM as the model gateway.

## Decision
- The mediation gateway also serves `POST /model/v1/messages`, speaking the Anthropic
  Messages wire format. Agents use the official `anthropic` SDK with
  `base_url={gateway}/model` and their run token as the credential.
- Every call: run token verified and registry re-checked (same code path as tool calls);
  Cedar `call_model` decides (agent version's `config.models` allow-list, kill switch,
  project boundary, the human's standing); the run's budget is checked; the call is
  forwarded with the platform's credentials; tokens and cost are charged to the run with
  an atomic `UPDATE`; one audit row and one GenAI `chat` span are written.
- Prompts and completions are not stored. The audit row has request and response hashes,
  token counts, cost, stop reason, the model that actually served the call (server-side
  fallbacks can change it) and the names of tools the model asked for.
- Only reviewed request fields and beta flags are relayed (`RELAYED_FIELDS`,
  `ALLOWED_BETAS`); anything else is dropped. `max_tokens` is capped. Streaming is not
  relayed in Phase 1.
- Providers: `anthropic` (official SDK, credentials from `ANTHROPIC_API_KEY` or an
  `ant auth login` profile, server-side refusal fallbacks relayed) and `mock`, a
  deterministic offline model that *obeys injected instructions*, so demos and CI prove
  the gateway, not the model, stops an attack.
- Unknown models are priced at the most expensive known rate, never for free.

## Why not LiteLLM (yet)
LiteLLM would add a second identity and policy surface beside the gateway. One choke
point with one identity, one policy engine and one ledger is the product. LiteLLM can be
added later as a *provider* behind this endpoint for non-Anthropic models.

## Consequences
- Budgets use reservations (Phase 2): before forwarding, the gateway holds an upper-bound
  estimate (input size plus `max_tokens` at the requested model's price) with a
  conditional update that succeeds only if `spent + reserved + estimate <= budget`, then
  settles to the real cost. Concurrent calls cannot overshoot. A provider error releases
  the hold.
- Per-run and per-agent sliding-window rate limits apply to model and tool calls
  (`INTERLOCK_RATE_LIMIT_RUN_PER_MINUTE`, `..._AGENT_PER_MINUTE`); a model call over the
  limit gets HTTP 429 `rate_limit_error`, a tool call gets `deny` (`rate-limit`). The
  limiter is per gateway process; a shared limiter (Redis) is Phase 5 work.
- No streaming until the console needs it (Phase 3).
