from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from app import agent, core
from app.mcp_service import authenticated_mcp_app, mcp


class AuthBody(BaseModel):
    email: str
    password: str = Field(min_length=8)
    profile: dict[str, Any] = Field(default_factory=dict)


class LoginBody(BaseModel):
    email: str
    password: str


class CartBody(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=99)


class QuantityBody(BaseModel):
    quantity: int = Field(ge=0, le=99)


class ChatBody(BaseModel):
    text: str
    conversation_id: str | None = None


class ConfirmationBody(BaseModel):
    confirmation_id: str
    confirm_over_2000: bool = False


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def _password_matches(password: str, encoded: str | None) -> bool:
    if not encoded:
        return False
    salt_hex, _, expected = encoded.partition(":")
    try:
        actual = _password_hash(password, bytes.fromhex(salt_hex)).partition(":")[2]
    except (ValueError, TypeError):
        return False
    return secrets.compare_digest(actual, expected)


def _current_user(authorization: str | None = Header(default=None)) -> tuple[str, dict[str, Any]]:
    scheme, _, token = (authorization or "").partition(" ")
    user = core.user_by_token(token) if scheme.lower() == "bearer" else None
    if user is None:
        raise HTTPException(status_code=401, detail="valid bearer token required")
    return user


def _bad_request(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@asynccontextmanager
async def lifespan(_: FastAPI):
    core.init_db()
    async with mcp.session_manager.run():
        simulator = asyncio.create_task(_order_simulator())
        try:
            yield
        finally:
            simulator.cancel()
            try:
                await simulator
            except asyncio.CancelledError:
                pass


async def _order_simulator() -> None:
    while True:
        core.advance_orders()
        await asyncio.sleep(2)


app = FastAPI(title="Twiggy Genie", version="1.0.0", lifespan=lifespan)


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(core.ROOT / "static" / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/eval/token")
def create_eval_token(profile: dict[str, Any]) -> dict[str, str]:
    try:
        _, token = core.create_user(profile)
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"token": token}


@app.post("/api/auth/signup")
def signup(body: AuthBody) -> dict[str, str]:
    email = body.email.strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="valid email required")
    if core.user_by_email(email):
        raise HTTPException(status_code=409, detail="email is already registered")
    try:
        user_id, _ = core.create_user(body.profile, email, _password_hash(body.password))
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"token": core.issue_token(user_id)}


@app.post("/api/auth/login")
def login(body: LoginBody) -> dict[str, str]:
    row = core.user_by_email(body.email)
    if row is None or not _password_matches(body.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="email or password is incorrect")
    return {"token": core.issue_token(row["id"])}


@app.get("/api/profile")
def read_profile(user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> dict[str, Any]:
    return user[1]


@app.put("/api/profile")
def write_profile(profile: dict[str, Any], user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> dict[str, Any]:
    try:
        return core.update_profile(user[0], profile)
    except ValueError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/restaurants")
def restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    vegetarian: bool | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    query: str | None = None,
    limit: int = 20,
    user: tuple[str, dict[str, Any]] = Depends(_current_user),
) -> list[dict[str, Any]]:
    try:
        return core.search_restaurants(
            user[0], city, cuisine, vegetarian, max_price, min_rating, max_eta,
            query, limit, min_spice, max_spice,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> dict[str, Any]:
    try:
        return core.get_menu(user[0], restaurant_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/cart")
def view_cart(user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> dict[str, Any]:
    try:
        return core.cart_view(user[0])
    except ValueError as exc:
        raise _bad_request(exc) from exc


@app.post("/api/cart/items")
def add_cart_item(body: CartBody, user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> dict[str, Any]:
    try:
        return core.add_to_cart(user[0], body.dish_id, body.quantity)
    except ValueError as exc:
        raise _bad_request(exc) from exc


@app.put("/api/cart/items/{dish_id}")
def set_cart_item_quantity(
    dish_id: str, body: QuantityBody, user: tuple[str, dict[str, Any]] = Depends(_current_user)
) -> dict[str, Any]:
    try:
        return core.update_cart_quantity(user[0], dish_id, body.quantity)
    except ValueError as exc:
        raise _bad_request(exc) from exc


@app.delete("/api/cart/items/{dish_id}")
def delete_cart_item(
    dish_id: str, user: tuple[str, dict[str, Any]] = Depends(_current_user)
) -> dict[str, Any]:
    return core.remove_cart_item(user[0], dish_id)


@app.delete("/api/cart")
def empty_cart(user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> dict[str, str]:
    core.clear_cart(user[0])
    return {"status": "cleared"}


@app.post("/api/orders/preview")
def order_preview(user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> dict[str, Any]:
    try:
        return core.preview_order(user[0])
    except ValueError as exc:
        raise _bad_request(exc) from exc


@app.post("/api/orders")
def order_place(
    body: ConfirmationBody, user: tuple[str, dict[str, Any]] = Depends(_current_user)
) -> dict[str, Any]:
    try:
        return core.place_order(user[0], body.confirmation_id, body.confirm_over_2000)
    except ValueError as exc:
        raise _bad_request(exc) from exc


@app.get("/api/orders/{order_id}")
def order_track(order_id: str, user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> dict[str, Any]:
    try:
        return core.track_order(user[0], order_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/orders/{order_id}/cancel")
def order_cancel(order_id: str, user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> dict[str, Any]:
    try:
        return core.cancel_order(user[0], order_id)
    except ValueError as exc:
        raise _bad_request(exc) from exc


@app.post("/api/chat")
async def chat(body: ChatBody, user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> StreamingResponse:
    try:
        result = agent.handle_chat(user[0], body.text, body.conversation_id)
    except ValueError as exc:
        raise _bad_request(exc) from exc

    async def stream():
        reply = result["reply"]
        words = reply.split(" ")
        for start in range(0, len(words), 7):
            part = " ".join(words[start:start + 7])
            yield f"event: delta\ndata: {json.dumps({'text': part + (' ' if start + 7 < len(words) else '')})}\n\n"
            await asyncio.sleep(0)
        yield f"event: result\ndata: {json.dumps(result, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/orders")
def order_history(user: tuple[str, dict[str, Any]] = Depends(_current_user)) -> list[dict[str, Any]]:
    with core.connect() as db:
        rows = db.execute(
            "SELECT id,status,total,created_at,updated_at FROM orders WHERE user_id=? ORDER BY created_at DESC LIMIT 50",
            (user[0],),
        ).fetchall()
    return [dict(row) for row in rows]


# Mount last so the REST and browser routes above take precedence.
app.mount("/", authenticated_mcp_app(), name="mcp")
