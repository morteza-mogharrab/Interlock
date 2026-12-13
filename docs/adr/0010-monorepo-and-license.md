# 0010. One uv workspace, Apache-2.0

- Status: accepted
- Date: 2026-12-12 (Phase 0)

## Context
Five Python packages share models and must change together; agents should be able to
depend on the SDK alone.

## Decision
A uv workspace with packages `interlock-core`, `interlock-gateway`, `interlock-control-plane`,
`interlock-sdk` and `interlock-tools`; one lock file; one container image whose command picks
the service. The SDK depends only on the MCP client so agent code stays light. The core
is Apache-2.0, built on personal time with synthetic data only.

## Consequences
Simple local development and CI. If the SDK is published to PyPI later, it ships on its
own version line.
