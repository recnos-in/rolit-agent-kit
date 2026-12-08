# Rolit Agent Kit

Build, test and run domain agents on the Rolit APIs with one key: chat, decisions, image, video, audio, music, voice and document extraction.

| | |
|---|---|
| PyPI distribution | `rolit-agent-kit` |
| Python import | `rolit` |
| CLI | `rolit-kit` (the Rust `rolit` binary is the separate hosted-agent client) |
| Python | 3.11+ |
| License | [Apache-2.0](LICENSE) |

Status: pre-release. Nothing here is published.

## Build an agent

Everything below is importable from `rolit` directly.

```python
from pydantic import BaseModel

from rolit import Agent, Limits, Policy, Rolit, Runner, SideEffect, Tool

class SearchArgs(BaseModel):
    query: str

def search(args: SearchArgs) -> dict:
    return {"results": [f"result for {args.query}"]}

tool = Tool(
    "search",
    "Search the web for a query.",
    SearchArgs,
    search,
    scope="web",                      # keyword-only, required
    side_effect=SideEffect.READ,      # keyword-only
)

agent = Agent(
    name="researcher",
    version="1",
    model="your-model-id",            # from client.models.list()
    instructions="Answer using search.",
    tools=(tool,),
    policy=Policy(permissions=frozenset({"web"})),   # must contain every tool scope
    limits=Limits(max_steps=6),
)

with Rolit() as client:               # key from ROLIT_API_KEY
    result = Runner(client).run(agent, inputs=["What is Rolit?"])

print(result.text)
```

`Tool` takes `id`, `description`, `input_model` and `handler` positionally; `scope` and
`side_effect` are keyword-only. A tool whose scope is absent from the agent's
`Policy.permissions` is refused at call time, and an `External` tool with no approval
policy is refused before the run starts.

`Runner.run` is synchronous and owns the model loop for the whole run; from async code,
offload it (`asyncio.to_thread`) if you need the event loop to stay free.

## Keys

Keep `rk-` keys on the server and read them at runtime (`ROLIT_API_KEY`, or `Rolit(api_key=...)`).

- **Least capability.** Give each agent a key holding only the capabilities it calls. A key with `allowed_models` can only chat.
- **Short expiry.** Agent deployment keys should expire, so a leaked key stops working on its own.
- **Rotate by create-then-revoke.** Create the successor, deploy it, and keep both keys until traffic has moved. Revoke the predecessor last.

`rolit-kit doctor` checks all of this with read-only calls:

```bash
rolit-kit doctor                         # capabilities from /llm/limits vs what the agent uses
ROLIT_SESSION_TOKEN=... rolit-kit doctor --rotate-from rk-old1   # successor defaults to this key
```

Expiry and rotation checks read key metadata (`last_used_at`, `expires_at`), which needs a signed-in session token because `rk-` keys cannot list keys. Add `--workspace <id>` for organization keys. Doctor reports it is safe to revoke only once the successor's `last_used_at` is later than the predecessor's.

## Webhooks

The backend signs deliveries with [Standard Webhooks](https://www.standardwebhooks.com/) (`webhook-id`, `webhook-timestamp`, `webhook-signature`). `rolit.durable.WebhookReceiver` verifies them, checks the timestamp is within 5 minutes, deduplicates by event ID per tenant, and then applies the event:

```python
verifier = WebhookVerifier([current_secret, previous_secret])  # whsec_... from the endpoint
receiver = WebhookReceiver(verifier, run_store, resolve_tenant, apply)
receiver.handle(request.headers, raw_body)  # raises WebhookError; use its `.status`
```

Pass the raw request body, not re-serialized JSON. While a secret rotates, list both secrets.

## Retention

Nothing expires unless you configure `Retention(max_age_seconds=...)`. Pass an `AuditSink` to record each deletion. A record holds IDs only, never content.

| Store | Explicit deletion | `purge_expired()` deletes | What remains |
|---|---|---|---|
| Sessions (`SqliteSessionStore`, `PostgresSessionStore`) | `delete_session` | sessions created before the cutoff, with their events | the audit record |
| Runs (`SqliteRunStore`, `PostgresRunStore`) | `delete_run` (terminal runs only, otherwise `RunActive`) | terminal runs last updated before the cutoff: checkpoint, events and action journal | a tombstone row (ID, status, timestamps), so the run cannot be re-created or resumed and its effects cannot run again |

Webhook and replay-window claims, and scheduler fires, hold IDs only and are kept, because deduplication depends on them. Call `purge_expired()` from your own scheduler. Artifacts and voice call data live in the backend: delete call data with `client.voice.calls.delete_data(call_id)`.

## Run the project's checks

```bash
uv sync --dev --all-extras
uv run pytest
uv run rolit-kit --version
```

CI (`.github/workflows/ci.yml`) runs `pytest` on Python 3.11, 3.12, 3.13 and 3.14, plus `ruff check`, `ruff format --check`, `mypy` and a CLI smoke test.

![CI](https://github.com/recnos-in/rolit-agent-kit/actions/workflows/ci.yml/badge.svg)
