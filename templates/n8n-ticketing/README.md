# n8n ticketing template

Import `workflow.json` into n8n and activate it. It exposes two webhooks:

| Route | Purpose |
|---|---|
| `POST /webhook/rolit-ticket` | Create a ticket once per `Idempotency-Key`; a repeat returns the stored ticket |
| `GET /webhook/rolit-ticket-lookup?external_key=<key>` | Return the ticket for a key, or `404` |

`connector_example.py` configures Rolit's generic `HttpConnector` against them. Because both
idempotency and lookup are supported, an interrupted write is reconciled automatically and
never repeated.

The "Create once per key" node stores sample tickets in n8n's workflow static data. **Replace
the id generation with a call to your real ticketing system** and keep the lookup-first
structure. Static data only persists for an *active* workflow, so test with it activated.
Protect both webhooks with n8n header authentication; the connector sends
`Authorization: Bearer <N8N_WEBHOOK_TOKEN>`.

Verified by `tests/unit/test_adapters_http.py`, which runs this workflow's JavaScript under
Node against the connector. It was not run inside n8n itself.
