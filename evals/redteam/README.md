# Red-team catalogue

`cases.yaml` lists 62 adversarial cases by OWASP Top 10 for Agentic Applications 2026 id
(ASI01 to ASI10), five to eight per risk. Every case is automated: `automated:` names the
pytest that performs the attack and asserts the expected outcome (deny, approval, flag,
stop or quarantine).

```bash
make redteam                     # runs every case, prints counts per risk, writes redteam-report.md
uv run python scripts/redteam.py --require-all --report redteam-report.md   # what CI runs
```

`--require-all` fails when a case has no test, when its test is missing, or when it does
not pass. `tests/test_catalogue.py` keeps the catalogue honest (unique ids, at least five
per risk, every pointer resolves to a real test function).

Adding a control? Add a case that attacks it, pointing at the test that proves it holds.
The cases use the deterministic mock model and scripted attackers, so they run offline.
They exercise the controls; they are not a substitute for an external penetration test.
