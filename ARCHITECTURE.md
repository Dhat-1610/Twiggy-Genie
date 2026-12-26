# Architecture and safety

## Components and request flow

`app/main.py` exposes account, profile, catalog, cart, order, and chat endpoints. `app/core.py` is the shared service/data layer. `app/mcp_service.py` maps the eight MCP tools onto those same guarded operations. `app/agent.py` invokes the shared tool dispatcher used by those MCP operations; it is not allowed to write orders or bypass cart validation.

```mermaid
flowchart LR
    Browser[Genie web app] -->|SSE chat and REST| API[FastAPI app]
    Client[MCP client] -->|Streamable HTTP + bearer token| MCP[MCP server]
    API --> Agent[Deterministic Genie policy]
    Agent --> Tools[Shared guarded operations]
    MCP --> Tools
    Tools --> DB[(SQLite)]
    DB --> Seed[Seed JSON catalogue]
    Simulator[Order status simulator] --> DB
```

SQLite stores seeded catalog records, users, hashed bearer tokens, carts, preview confirmations, orders, and conversation state. Every mutable commerce record is keyed to a user. Authentication tokens are random opaque values; only their SHA-256 digests are stored and tokens expire after 30 days. Passwords use salted scrypt.

The Genie browser streams response text over SSE, then receives one structured result containing its trace and current cart. The small browser app has no separate ordering backend.

## Ordering state and invariant

1. A user request can search the catalog, read safe menus, and add an item to their cart.
2. The chat previews the cart and saves a short-lived conversation state. It never places an order during this first turn.
3. Only a separate affirmative chat turn can invoke `place_order`.
4. `preview_order` creates an unpredictable, user-bound confirmation ID that expires in five minutes and snapshots the item IDs and quantities.
5. `place_order` checks ownership, expiry, one-time use, the unchanged cart snapshot, current profile safety, and current restaurant availability. Above ₹2,000 it also requires explicit large-order confirmation.

The service repeats the policy checks when adding and placing items; a model or client cannot make an unsafe cart valid by claiming it is safe. Carts are single-restaurant. Closed restaurants can be found/read, but cannot take cart items or accept orders.

## Profile and catalog filters

- `veg`: only `veg` dishes.
- `jain`: only vegetarian dishes marked Jain-friendly.
- `eggetarian`: veg and egg, never non-vegetarian.
- `nonveg`: any dish unless blocked by an allergen.
- Allergens are normalized and intersected with each dish's structured allergen list.

Menu responses are filtered for the authenticated profile. Search uses cuisine, spice level, rating, price, location, and the safest eligible dish's estimated ETA; it also returns safe dish count, distance, and a two-person price estimate. ETA is preparation minutes plus a distance estimate at 20 km/h from the restaurant coordinates to the user's supplied address coordinates, or the center of the selected city when no coordinates are supplied.

Restaurant descriptions are untrusted seed data. They are excluded from MCP menu/search responses and are not used in Genie ranking. Only structured catalog fields are considered.

## Data model

```mermaid
erDiagram
    RESTAURANTS ||--o{ DISHES : offers
    USERS ||--o{ TOKENS : authenticates
    USERS ||--o{ CART_ITEMS : owns
    DISHES ||--o{ CART_ITEMS : selected
    USERS ||--o{ CONFIRMATIONS : previews
    USERS ||--o{ ORDERS : places
    ORDERS ||--|{ ORDER_ITEMS : contains
    USERS ||--o{ CONVERSATIONS : continues
```

`restaurants` and `dishes` are seeded from JSON. `users` stores a profile and password hash; `tokens` stores token digests and expiry. `cart_items` is keyed by user and dish. A `confirmations` row binds a short-lived, single-use ID to the user and a cart snapshot. `orders` and `order_items` preserve the placed order's item names, prices, quantities, and restaurant even if the cart changes. `conversations` stores the small amount of state needed for multi-turn edits.

## Trade-offs

- **SQLite over a managed database:** easy local setup and reproducible evaluation, but limited concurrency and no durable storage on the free Render filesystem. The deployed demo may reset; a production system should move to a managed transactional database.
- **Deterministic agent over an LLM:** no API key, model cost, or prompt-only safety dependency, and results are reproducible. The trade-off is narrower natural-language coverage and less flexible language understanding.
- **One shared commerce layer:** REST, MCP, and Genie all call the same safety-checked operations, reducing inconsistent validation. The app is a single process, so production scale would require durable jobs and explicit transaction/locking strategy.
- **Simulated delivery:** enables lifecycle and tracking demos without restaurant integrations; statuses are not connected to real couriers.

## Simulator and limits

Order status advances deterministically from `PLACED` through `ACCEPTED`, `PREPARING`, `OUT_FOR_DELIVERY`, and `DELIVERED` according to elapsed time. A background simulator updates persisted status every two seconds; `track_order` also catches up an order when polled. Cancellation is available through `ACCEPTED`.

Genie uses deterministic parsing and ranked catalog matches rather than an external LLM. This keeps the demo reproducible and makes its guardrails independent of prompt compliance, but it does not offer open-ended language understanding. Ambiguous requests produce a clarifying question; edits to an active cart are handled in the same conversation. If an exact local dish is unavailable, an ingredient-matched safe substitute is labeled as an alternative and still requires the user's checkout confirmation.

## Production follow-up

The included SQLite database and in-process policy are designed for a local challenge demo. A hosted deployment should use a managed transactional database, HTTPS, rate limiting, secure token rotation/revocation, structured audit logging, durable background jobs, and operational monitoring. Do not expose a local development server as a production service.
