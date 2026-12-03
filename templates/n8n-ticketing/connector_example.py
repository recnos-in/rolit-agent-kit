"""Wire the n8n workflow in as a Rolit connector. Copy into your project's agent.py."""

import os

from rolit.adapters.http import HttpConnector, HttpConnectorConfig

connector = HttpConnector(HttpConnectorConfig(
    name="n8n-tickets",
    base_url=os.environ["N8N_BASE_URL"],                 # e.g. https://n8n.example.com
    allowed_hosts=(os.environ["N8N_HOST"],),             # explicit destination, e.g. n8n.example.com
    create_path="/webhook/rolit-ticket",
    lookup_path="/webhook/rolit-ticket-lookup?external_key={key}",
    token_env="N8N_WEBHOOK_TOKEN",                       # name of the env var; value never in code
    idempotency_header="Idempotency-Key",
))
# connector.supports_idempotency and connector.supports_lookup are both True, so the runner
# can reconcile an ambiguous write by lookup instead of asking a person.
