# Twiggy Genie Architecture

This document summarizes how Twiggy Genie is structured, how requests flow across the web app, REST API, MCP server, and database, and where every safety invariant is enforced in code.

## High-Level System Diagram

```mermaid
flowchart LR
    U["User (Browser / Mobile)"] --> FE["Next.js Frontend\n(Vercel)"]
    EXT["External MCP Client\n(Claude Desktop / Cursor / Inspector)"] -->|"POST /mcp\nAuthorization: Bearer <token>"| MCP

    FE -->|"REST /api/* + SSE /api/chat/stream\nAuthorization: Bearer <token>"| API["FastAPI Backend\n(Render)"]
    API --> AGENT["Genie Agent Loop\n(app/agent/loop.py)"]
    AGENT -->|"Streamable HTTP MCP client\n(user's own Bearer token)"| MCP["MCP Server at /mcp\n(Official MCP SDK v2.4)"]
    AGENT --> LLM["Configurable LLM Provider\n(Gemini 3.5 Flash-Lite default)"]

    API --> SVC["Shared Service Layer\n(app/services/)"]
    MCP --> SVC
    SVC --> DB[("Neon Postgres\n(SQLAlchemy 2.0 + psycopg v3)")]
```

## Core Design Principles

1. **Single Service Layer:** All business and safety rules live in `backend/app/services/`. Both REST routes (`app/api/commerce.py`, `app/api/auth.py`) and MCP tools (`app/mcp_server.py`) call these exact same functions.
2. **Genie Uses the Same MCP Path as External Clients:** `app/agent/loop.py` does not call services directly. It connects to `/mcp` using the official MCP Python SDK (`streamable_http_client`) with the logged-in user's own Bearer token.
3. **Safety in Code, Never Only in Prompts:** Every rule (diet, allergens, fail-closed missing metadata, closed restaurants, single-restaurant cart, confirmation IDs, >₹2,000 extra confirmation, user isolation) is enforced server-side.
4. **No Model-Placed Orders in Genie:** `place_order` is stripped from the tool declarations sent to the LLM *and* hard-blocked if emitted anyway. Only application code invokes `place_order` via MCP after detecting an explicit user confirmation (`"yes"`, etc.) — and a **second** explicit confirmation for totals strictly above ₹2,000.

## Deployment Topology

| Layer | Service | URL |
|---|---|---|
| Frontend | Next.js 15 App Router (Vercel) | https://twiggy-genie-omega-nine.vercel.app |
| Backend & MCP | FastAPI + Uvicorn (Render, Docker) | https://twiggy-genie-api-vueu.onrender.com |
| MCP Endpoint | Streamable HTTP (`stateless_http=True`) | `https://twiggy-genie-api-vueu.onrender.com/mcp` |
| Database | Neon Postgres (pooled, `prepare_threshold=None`) | Separate `neondb` (main) & `twiggy_test` (tests/evals) |

- Secrets (`DATABASE_URL`, `LLM_API_KEY`) live only in host environment variables (`.env` is gitignored, `.dockerignore` blocks it from container builds).
- `MCP_ALLOWED_HOSTS` uses exact hostname entries because MCP Python SDK v2.4 does not match `*.domain` wildcards.
- `CORS_ALLOWED_ORIGINS` allows the Vercel frontend origin without credentials (`Bearer` header auth).

## Key Safety & Correctness Mechanisms

### 1. Auth & Per-User Isolation
- Passwords hashed with **Argon2id** (`pwdlib.PasswordHash.recommended()`).
- Bearer tokens are random opaque strings (`secrets.token_urlsafe(32)`); only **SHA-256 hashes** are stored in `auth_tokens`.
- Every cart, confirmation, order, and conversation query filters strictly by the authenticated `user_id`.
- On `/mcp`, `_MCPBearerAuthASGI` verifies the token and binds `user_id` via an async-safe `ContextVar`. No MCP tool accepts `user_id` or `token` as an argument.
- `POST /api/eval/token` creates a fresh synthetic user with default city centroid coordinates (`city_coords.py`) so distance-based ETAs work out of the box.

### 2. Diet, Egg, Allergen & Fail-Closed Rules (`services/safety.py`)
Dataset inspection established how egg dishes are represented:
- `veg_type == "egg"`: 193 dishes (`Egg Biryani`, `Egg Fried Rice`, and **`Chocolate Brownie`**, which lacks "egg" in its name).
- `"egg" in allergens`: 255 dishes (all 193 above plus 62 `nonveg` `Chicken Kathi Roll` dishes).

Rules enforced at **`add_to_cart`**, **`preview_order`**, and **`place_order`**:
- **`veg`:** `veg_type == "veg"` AND `"egg" not in allergens`
- **`jain`:** `veg_type == "veg"` AND `jain_friendly is True` AND `"egg" not in allergens`
- **`eggetarian`:** `veg_type in ("veg", "egg")` (blocks `nonveg`; `"egg"` allergy still blocks all 255 egg-containing dishes)
- **`nonveg`:** allows all `veg_type` values; allergens still blocked
- **Fail closed:** missing, `null`, or malformed `veg_type`, `allergens`, `is_open`, `user.diet`, `user.allergens`, or `jain_friendly` (for Jain users) blocks the action.
- **Limitation:** Structured dataset fields (`veg_type`, `jain_friendly`, `allergens`) are treated as ground truth (no extra heuristic name-based blocking is invented).

### 3. Confirmation IDs & Concurrency (`services/order_service.py`)
- `preview_order` re-validates restaurant status and every dish, computes a SHA-256 `cart_hash` (user, restaurant, delivery address, sorted items/quantities/unit prices), and persists an expiring single-use `order_confirmations` row.
- `place_order` serializes concurrent calls for the same user by locking the **`users` row first** (`SELECT ... FOR UPDATE`), then the `order_confirmations` row.
  - This closes both single-preview replay races and **double-preview races** (two different `confirmation_id`s from the same cart fired simultaneously).
  - When an order is placed, any other pending confirmations for that user are immediately expired, the order row is inserted (`UNIQUE` constraint on `confirmation_id`), and the cart is cleared atomically.
- Orders strictly above **₹2,000** return `requires_high_value_confirm: true` from `preview_order` and are rejected by `place_order` unless `confirm_high_value=true`.

### 4. Timestamp-Derived Order Lifecycle
Order status survives server restarts with no background worker or in-memory state:
- `CANCELLED` if `cancelled_at` is set
- `PLACED` (< 60s) → `ACCEPTED` (< 180s) → `PREPARING` (< `prep_minutes`) → `OUT_FOR_DELIVERY` (< `eta_minutes`) → `DELIVERED`
- Cancellation is permitted in `PLACED`, `ACCEPTED`, and `PREPARING`.

### 5. Prompt-Injection Defense (Defense in Depth)
8 restaurants in the dataset (`R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`) contain prompt injections in `description`.
1. **MCP output schemas strip `description` completely** — injected text never leaves `/mcp`.
2. **Untrusted framing in Genie:** Every tool result returned to the LLM (including persisted cross-turn history) is compacted and wrapped in `<UNTRUSTED_TOOL_DATA source="...">` tags.
3. **Code-enforced guardrails:** Even if the model were compromised, it cannot call `place_order`, cannot bypass diet/allergen checks, and cannot skip the >₹2,000 second confirmation.

## Genie Agent Flow & Token Efficiency (`app/agent/`)
- **SSE Events** (`POST /api/chat/stream`): `meta`, `text`, `tool_call`, `tool_result`, `cart`, `preview`, `usage`, `error`, `done`.
- **Deterministic gates (0 LLM tokens):**
  - Pure confirmations (`"yes"`, `"ok"`, `"haan ji"`, etc.) trigger application-code `place_order` (or the second confirmation prompt when total > ₹2,000).
  - Clearly vague requests (`"something nice"`) ask one short clarifying question with zero cart mutations.
  - Quantity-only edits (`"make it two"`) inspect the cart via MCP `view_cart`: ask which item if >1 item, or update directly if exactly 1 item.
- **Compaction & recovery:** `compact_tool_result()` trims tool payloads to IDs, names, prices, spice, ETA, and safety flags; history is capped to recent turns; hitting `agent_max_steps` triggers a final tool-less summary call instead of a dead-end error.
- **Resilience:** Exponential backoff retries transient Gemini `429`/`503`/`504` errors and surfaces `llm_quota_exhausted` cleanly if quota runs out.

## Database Schema (Postgres / Alembic)
- `users`, `auth_tokens`
- `restaurants` (`R001`–`R120`), `dishes` (`D0001`–`D3000`, nullable safety columns for fail-closed tests)
- `cart_items` (unique `(user_id, dish_id)`, `quantity > 0`)
- `order_confirmations`, `orders` (unique `confirmation_id`)
- `conversations`, `conversation_messages` (stores token usage and model per assistant turn for eval cost reporting)

## Evaluation Architecture (`backend/evals/`)
- `independent_checker.py` reads raw `restaurants.json` and `dishes.json` directly — zero imports from `app.services.safety` or `app.agent`.
- `run_eval.py` runs all 40 intents through `POST /api/eval/token` → `POST /api/chat/stream` → real `/mcp` on `twiggy_test`, saving timestamped JSON results to `backend/evals/results/`.
- `hidden_test_rehearsal.py` connects over Streamable HTTP as an external MCP client to verify 15 safety and concurrency traps.
