# Twiggy Genie

Twiggy Genie is a runnable food-commerce demo with a SQLite-backed commerce API, a per-user authenticated MCP server using Streamable HTTP, and a browser chat that uses the same guarded commerce operations.

## Run locally

Requires Python 3.10+.

```powershell
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000), create an account, and set a city, diet, allergies, budget, and optional delivery address. Signup logs you in immediately; to test login afterward, use **Log out** and then enter the same email/password. The first server startup imports all 120 restaurants and 3,000 dishes from `data/` into `data/twiggy.sqlite3`.

## Deploy a demo on Render

The included `render.yaml` defines a free Singapore web service. Push this repository to GitHub, sign in to [Render](https://render.com), choose **New → Blueprint**, and select the repository. Render builds the service and provides its public `onrender.com` URL; the health check is `/health`.

This free demo stores SQLite at `/tmp/twiggy.sqlite3`. Free instances may sleep, and their local files are ephemeral, so accounts, carts, and orders can reset after a restart or redeploy. Do not use this configuration for real customer data. A persistent database and production account protections are required before launch.

The REST API and MCP share this server. `/health` is unauthenticated; commerce APIs and every MCP request require a user bearer token.

### Test token

The evaluation contract creates a fresh user on every request:

```powershell
$profile = @{ diet = "veg"; allergens = @("peanut"); city = "Bengaluru"; budget = 500 } | ConvertTo-Json
$token = (Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/eval/token -ContentType "application/json" -Body $profile).token
```

Pass `Authorization: Bearer $token` to API calls or as the MCP HTTP `Authorization` header. Signup and login are available at `/api/auth/signup` and `/api/auth/login`; authenticated users can read/update their profile at `/api/profile`.

### Connect an MCP client

Endpoint: `http://127.0.0.1:8000/mcp` (Streamable HTTP). Configure the client's remote MCP server URL and add this header:

```text
Authorization: Bearer <token>
```

For example, the MCP Inspector can connect to that URL after starting the server and setting the Authorization header. The server exposes `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, and `cancel_order`. Tools use structured input/output schemas. Restaurant descriptions are intentionally not returned to tools; selection uses structured catalog fields only.

### Tests and eval

```powershell
python -m pytest -q
python scripts/evaluate.py
```

Run the app in another terminal before the eval script. It exercises the first 25 sample requests over HTTP, sends an explicit `yes` for confirmable orders, and reports task success, constraint violations, average tool calls, latency, and estimated model cost. Genie is a deterministic rules-based agent (no model/API key); its model cost is therefore **$0**. Treat latency and success figures as local measurements, not hosted-service benchmarks.

**Latest local evaluation (25 sample intents, local run):** 25/25 task success (100%), 0 constraint violations, 13.68 average tool calls, 69.7 ms average latency, and $0 estimated model cost. These figures are specific to this local environment and the deterministic agent.

## API outline

- `POST /api/eval/token` — create a test user and return `{ "token": "..." }`.
- `POST /api/auth/signup`, `POST /api/auth/login`, `GET/PUT /api/profile`.
- `GET /api/restaurants`, `GET /api/restaurants/{id}/menu`.
- `GET /api/cart`, `POST /api/cart/items`, `DELETE /api/cart`.
- `POST /api/orders/preview`, `POST /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/cancel`.
- `POST /api/chat` — authenticated SSE response with streamed text, final response, and tool trace.

Order placement requires a five-minute `confirmation_id` created for the user's unchanged cart by `preview_order`. Totals above ₹2,000 additionally require `confirm_over_2000: true`.

## Project layout

- `app/core.py` — persistence, profile enforcement, catalog queries, carts, confirmations, orders, simulator.
- `app/mcp_service.py` — MCP schemas/tools and bearer-authenticated Streamable HTTP transport.
- `app/agent.py` — multi-turn Genie policy and deterministic request interpretation.
- `app/main.py` — REST API, authentication, and SSE chat route.
- `static/index.html` — signup/login, profile, streaming chat, tool trace, and live cart panel.
- `scripts/evaluate.py` — repeatable HTTP evaluation against sample intents.
- `tests/test_contract.py` — focused API, isolation, dietary-safety, and confirmation tests.
- `ARCHITECTURE.md` — data flow and security decisions.

The local database is for evaluation and development. For a public deployment, set `TWIGGY_DB_PATH` to durable storage and place the service behind HTTPS; configure rate limits, backups, and production-grade account recovery before real users.
