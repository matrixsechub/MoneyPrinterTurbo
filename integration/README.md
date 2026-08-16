# MoneyPrinterTurbo Integration Layer

Additive integration pack for MatrixSecHub / Pearl OS workflows.

Branch: `cursor/86e2uwfu8/mpt-integration-layer`  
Governance: **no deploys without operator approval**, **no secrets in code**, branch-only PR for Command Review.

> ClickUp task `86e2uwfu8` was not readable from this agent session (Zapier ClickUp plan/account limit). Spec reconstructed from the `#msh-ops` dispatch summary.

## What's included

| # | Target | Path |
|---|---|---|
| 1 | Docker Compose (API + Web UI + n8n bridge) | `integration/docker-compose.yml` |
| 2 | n8n webhook bridge (FastAPI, job queue, callback) | `integration/n8n_bridge/` |
| 3 | Pearl OS video preset (gold subs, Inter, branded outro) | `integration/presets/pearl_os.json` |
| 4 | Cloudflare Workers API proxy (Hono, bearer auth) | `integration/workers/api-proxy/` |
| 5 | Setup script (WSL2) | `integration/scripts/setup-wsl2.sh` |
| 6 | Tests (7) | `test/test_integration_layer.py` |
| 7 | This README | `integration/README.md` |

Root `docker-compose.yml` remains unchanged for upstream compatibility. Use the integration compose file when you need the bridge service.

## Quick start (WSL2)

```bash
bash integration/scripts/setup-wsl2.sh
# fill config.toml + integration/.env locally
docker compose -f integration/docker-compose.yml up --build -d
curl http://127.0.0.1:8090/health
```

Services (bound to localhost):

- Web UI: `http://127.0.0.1:8501`
- MPT API: `http://127.0.0.1:8080/docs`
- n8n bridge: `http://127.0.0.1:8090/health`

## n8n webhook bridge

FastAPI service that:

1. Accepts `POST /webhook/generate` from n8n
2. Merges the Pearl OS preset (unless overridden)
3. Queues the job and calls MPT `POST /api/v1/videos`
4. Polls `GET /api/v1/tasks/{task_id}`
5. Optionally `POST`s results to `callback_url`

Auth: set `N8N_BRIDGE_SHARED_SECRET` and send `Authorization: Bearer <secret>` or `X-Bridge-Token`.

Example payload:

```json
{
  "video_subject": "Pearl OS operator briefing",
  "preset": "pearl_os",
  "callback_url": "https://n8n.example/webhook/mpt-complete",
  "overrides": { "video_count": 1 },
  "metadata": { "workflow": "content-factory" }
}
```

Run standalone:

```bash
export MPT_API_BASE=http://127.0.0.1:8080
uvicorn integration.n8n_bridge.main:app --host 127.0.0.1 --port 8090
```

## Pearl OS preset

`integration/presets/pearl_os.json` applies:

- Gold subtitle color `#f5c451` on ink `#0b0b0b`
- `Inter-SemiBold.ttf` (installed by the WSL2 setup script into `resource/fonts/`)
- Portrait `9:16`
- Branded outro metadata + SVG asset at `presets/assets/pearl_os_outro.svg`

## Cloudflare Workers API proxy

Hono worker under `integration/workers/api-proxy`:

- `GET /health` — unauthenticated health
- `/api/*` — requires `Authorization: Bearer $PROXY_BEARER_TOKEN`, proxies to `MPT_UPSTREAM_URL`

```bash
cd integration/workers/api-proxy
npm install
# Local only:
# npx wrangler dev
# Deploy is intentionally blocked in package.json until operator approval.
```

Configure secrets out-of-band (`wrangler secret put PROXY_BEARER_TOKEN`, etc.). Do not commit tokens.

## Tests

```bash
python -m pytest test/test_integration_layer.py -q
```

Seven coverage points: compose services, bridge health + webhook queue, preset loading/branding, Workers auth reject/accept, WSL2 setup script presence.

## Secrets & deploy policy

- Use `integration/.env.example` → local `.env` (gitignored pattern via untracked `.env`)
- Never commit API keys, bearer tokens, or Cloudflare account credentials
- `npm run deploy` in the Workers package exits non-zero on purpose
- Production deploy / Workers publish requires explicit operator approval
