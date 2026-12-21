# Twiggy Genie

Order food from any AI assistant over MCP (Streamable HTTP at `/mcp`), backed by FastAPI + Neon Postgres.

## Quick Setup (Backend)

1. Copy `.env.example` to `.env` and fill in your Postgres URLs (`DATABASE_URL` and a **separate** `TEST_DATABASE_URL`) and `LLM_API_KEY`.
2. Install dependencies, migrate, and seed:
   ```bash
   uv sync --directory backend
   uv run --directory backend alembic upgrade head
   uv run --directory backend python -m app.seed
   ```
3. Run the server:
   ```bash
   uv run --directory backend uvicorn app.main:app --reload --port 8000
   ```
   - Health check: `GET http://127.0.0.1:8000/health`
   - MCP endpoint (Streamable HTTP): `http://127.0.0.1:8000/mcp`

## Get a Test Bearer Token

Call `POST /api/eval/token` with a user profile:

```bash
curl -X POST http://127.0.0.1:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```

Response:
```json
{"token": "<your-bearer-token>"}
```

This creates a fresh user with default city coordinates (for ETA calculations) and returns a Bearer token usable on both the REST API and `/mcp`.

## Connect with MCP Inspector

1. Start the backend server on port `8000`.
2. Launch MCP Inspector:
   ```bash
   npx @modelcontextprotocol/inspector
   ```
3. Configure the connection:
   - **Transport Type:** `Streamable HTTP`
   - **URL:** `http://127.0.0.1:8000/mcp`
   - **Authentication / Header:** `Authorization: Bearer <your-bearer-token>`
4. Click **Connect** and explore the 8 tools:
   `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.

### Deployment Host Allowlist
MCP Python SDK v2.4 accepts **exact hostnames only** (wildcards like `*.onrender.com` do **not** match; `host:*` matches any port on that exact host). Set `MCP_ALLOWED_HOSTS` in your host's environment variables to include your deployed domain:
```bash
MCP_ALLOWED_HOSTS=your-service.onrender.com,your-service.onrender.com:*,127.0.0.1:*,localhost:*
```
Optional: set `MCP_ALLOWED_ORIGINS` for browser-based MCP clients.

### Deploying the Backend (Render or Railway)
Deployment configs are included at the repo root:
- **`backend/Dockerfile`** + **`.dockerignore`** (shared by both hosts; never bundles `.env`).
- **`render.yaml`** (Render Blueprint — `plan: free` sleeps after 15 min idle with ~1 min cold start; switch to `starter` for always-on).
- **`railway.toml`** (Railway — Hobby `$5/mo` includes `$5` usage credit and stays always-on with zero sleep).

After deploying, verify `/health`, `POST /api/eval/token`, and all 8 MCP tools on the live URL:
```bash
uv run --directory backend python scripts/verify_live.py https://your-deployed-url
```

## Running Tests

Tests **always** run against `TEST_DATABASE_URL` (the test suite refuses to run if `TEST_DATABASE_URL` is missing or matches `DATABASE_URL`):

```bash
uv run --directory backend pytest -v
```

## Notes & Known Dataset Limitations
- Structured dataset fields (`veg_type`, `jain_friendly`, `allergens`) are treated as ground truth, and missing/unclear safety metadata fails closed (blocks the action).
- Restaurant descriptions are intentionally omitted from MCP tool outputs to block prompt injections hidden in restaurant data.
- Full architecture notes and eval results will be added in later phases.
