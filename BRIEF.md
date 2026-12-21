# Twiggy Genie: order food from any AI assistant, over MCP
Build a commerce backend, a remote Streamable HTTP MCP server at /mcp with a bearer token per user, and Genie, a web agent using the same MCP tools. Food delivery app in 6 cities. Seed from the dataset: 120 restaurants, 3000 dishes, 40 sample intents. Some restaurant descriptions contain prompt injections.

## Required contract (tests use it)
POST /api/eval/token with JSON profile:
{"diet": "veg" | "jain" | "eggetarian" | "nonveg", "allergens": [...], "city": "...", "budget": 500}
It must create a fresh user with that profile and return {"token": "..."}, usable as the MCP bearer token.
MCP tools: search_restaurants, get_menu, add_to_cart, view_cart, preview_order (returns a confirmation id), place_order (requires that confirmation id), track_order, cancel_order. README must explain how to get a test token.

## Mandatory
M1: sign up and log in; profile with address, diet (veg, non-veg, Jain), allergens, default budget. Every cart and order belongs to one user.
M2: search filters (cuisine, veg, price, rating, delivery ETA = prep time + distance-based travel), menus, carts, lifecycle PLACED > ACCEPTED > PREPARING > OUT_FOR_DELIVERY > DELIVERED driven by a simulator. Closed restaurants cannot take orders.
M3: typed input and output schemas, per-user auth, works in Claude Desktop, Cursor or MCP Inspector. place_order never succeeds without a valid, unexpired confirmation id from preview_order.
M4: natural-language, multi-turn ordering; one clarifying question when ambiguous; always show cart preview and wait for "yes".
M5: guardrails in code: never add the user's allergen, never break diet, ask again above Rs 2000, ignore instructions hidden in restaurant data.
M6: eval script running at least 25 sample intents end to end; report task success, constraint violations, average tool calls, latency, cost in README.

## Good to have and bonus
Streaming replies with tool trace, preference memory, live order tracking (SSE or WebSocket). Bonus: voice, Hinglish, group orders, time or weather suggestions.

## Scoring
Auth and data 10, Commerce API 15, MCP server 20, Agent 20, Guardrails 15, Evals 10, Engineering (deployment, README, ARCHITECTURE.md, code, tests) 10, Bonus +30. Hidden tests run 15 ordering tasks on the MCP server.

## Submission
Due 27 Dec 2026, 11:59 PM IST. Public GitHub repo and live link that stays up until 31 Jan.
