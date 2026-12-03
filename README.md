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

## Run the project's checks

```bash
uv sync --dev --all-extras
uv run pytest
uv run rolit-kit --version
```

CI (`.github/workflows/ci.yml`) runs `pytest` on Python 3.11, 3.12, 3.13 and 3.14, plus `ruff check`, `ruff format --check`, `mypy` and a CLI smoke test.

![CI](https://github.com/recnos-in/rolit-agent-kit/actions/workflows/ci.yml/badge.svg)
