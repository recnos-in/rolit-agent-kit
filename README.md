# Rolit Agent Kit

Build, test and run domain agents on the Rolit APIs with one key: chat, decisions, image, video, audio, music, voice and document extraction.

| | |
|---|---|
| PyPI distribution | `rolit-agent-kit` |
| Python import | `rolit` |
| CLI | `rolit-kit` (the Rust `rolit` binary is the separate hosted-agent client) |
| Python | 3.11+ |
| License | [Apache-2.0](LICENSE) |

Status: pre-release. Nothing here is published. The contract and release gate are in [`openspec/changes/agent-kit-1-0`](openspec/changes/agent-kit-1-0).

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest
rolit-kit --version
```
