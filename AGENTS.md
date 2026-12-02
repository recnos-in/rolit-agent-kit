# Rolit Agent Kit

Python SDK (`rolit-agent-kit` on PyPI, `import rolit`, CLI `rolit-kit`) for the Rolit AI APIs. The backend is the sibling repo `Rolit-Backend`. The existing Rust CLI (`rolit-cli`, binary `rolit`) is a different product: never name anything here `rolit` on PATH.

## Source of truth
- Release scope, gates and contracts: `openspec/changes/agent-kit-1-0/`.
- Backend dependencies (WS1): `Rolit-Backend/openspec/changes/agent-kit-backend-contracts/`.
- Design background: `Rolit-Backend/docs/43-*.md` and `docs/44-*.md`. Where they disagree with the openspec change, the change governs and the docs are updated.

## Rules
- One release, 1.0. No stubs: a capability that cannot pass its gate blocks the release or is cut by a recorded decision.
- The wire contract is §4.1/§4.2 of doc 44. Parse against literal shapes, tolerate unknown fields, never treat `retryable` as true by default.
- Never retry a paid write after an ambiguous response. Surface `AmbiguousExecutionError`.
- Never log or serialize `rk-` keys or signed URLs. Keys stay server-side.
- Tests: `pytest`. Contract tests run against recorded fixtures; staging smoke tests are marked `staging` and skipped without `ROLIT_API_KEY`.
- Lint and types: `ruff check`, `mypy`.

## Layout
`src/rolit/{client,resources,modal,agents,memory,durable,evals,adapters,ui,cli}`; `web/` holds the TypeScript client, React hooks and browser reference app; `templates/` the workflow templates; `tests/{unit,contract,conformance}`.
