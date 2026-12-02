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

```bash
uv sync --dev --all-extras
uv run pytest
uv run rolit-kit --version
```

CI (`.github/workflows/ci.yml`) runs `pytest` on Python 3.11, 3.12, 3.13 and 3.14, plus `ruff check`, `ruff format --check`, `mypy` and a CLI smoke test.

![CI](https://github.com/recnos-in/rolit-agent-kit/actions/workflows/ci.yml/badge.svg)
