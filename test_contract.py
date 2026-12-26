from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import agent, core
from app.main import app


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    original_db_path = core.DB_PATH
    core.DB_PATH = tmp_path_factory.mktemp("twiggy") / "test.sqlite3"
    core.init_db()
    with TestClient(app) as test_client:
        yield test_client
    core.DB_PATH = original_db_path


def make_token(client: TestClient, diet: str = "veg", allergens: list[str] | None = None) -> str:
    response = client.post(
        "/api/eval/token",
        json={"diet": diet, "allergens": allergens or [], "city": "Bengaluru", "budget": 500},
    )
    assert response.status_code == 200
    return response.json()["token"]


def test_eval_token_auth_and_user_cart_isolation(client: TestClient):
    first = make_token(client, allergens=["peanut"])
    second = make_token(client)
    headers = {"Authorization": f"Bearer {first}"}
    unsafe = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0010", "quantity": 1})
    assert unsafe.status_code == 400
    safe = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1})
    assert safe.status_code == 200
    quantity = client.put("/api/cart/items/D0001", headers=headers, json={"quantity": 3})
    assert quantity.json()["items"][0]["quantity"] == 3
    client.delete("/api/cart/items/D0001", headers=headers).raise_for_status()
    other_cart = client.get("/api/cart", headers={"Authorization": f"Bearer {second}"})
    assert other_cart.status_code == 200
    assert other_cart.json()["items"] == []


def test_signup_logs_in_and_login_reports_bad_password_as_auth_error(client: TestClient):
    profile = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}
    signup = client.post(
        "/api/auth/signup",
        json={"email": "genie@example.test", "password": "correct-horse", "profile": profile},
    )
    assert signup.status_code == 200
    assert client.get(
        "/api/profile", headers={"Authorization": f"Bearer {signup.json()['token']}"}
    ).status_code == 200
    login = client.post(
        "/api/auth/login", json={"email": "genie@example.test", "password": "correct-horse"}
    )
    assert login.status_code == 200
    wrong_password = client.post(
        "/api/auth/login", json={"email": "genie@example.test", "password": "x"}
    )
    assert wrong_password.status_code == 401


def test_order_requires_a_fresh_preview_confirmation(client: TestClient):
    token = make_token(client)
    headers = {"Authorization": f"Bearer {token}"}
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1}).raise_for_status()
    missing = client.post("/api/orders", headers=headers, json={"confirmation_id": "not-real"})
    assert missing.status_code == 400
    preview = client.post("/api/orders/preview", headers=headers)
    assert preview.status_code == 200
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1}).raise_for_status()
    stale = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview.json()["confirmation_id"]},
    )
    assert stale.status_code == 400
    assert "cart changed" in stale.json()["detail"]
    preview = client.post("/api/orders/preview", headers=headers)
    placed = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview.json()["confirmation_id"]},
    )
    assert placed.status_code == 200
    assert placed.json()["status"] == "PLACED"
    reused = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview.json()["confirmation_id"]},
    )
    assert reused.status_code == 400


def test_order_simulator_advances_status(client: TestClient):
    token = make_token(client)
    headers = {"Authorization": f"Bearer {token}"}
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1}).raise_for_status()
    preview = client.post("/api/orders/preview", headers=headers).json()
    order = client.post(
        "/api/orders", headers=headers, json={"confirmation_id": preview["confirmation_id"]}
    ).json()
    with core.connect() as db:
        db.execute(
            "UPDATE orders SET created_at=? WHERE id=?",
            ((core.utcnow() - timedelta(seconds=50)).isoformat(), order["order_id"]),
        )
    core.advance_orders()
    tracked = client.get(f"/api/orders/{order['order_id']}", headers=headers)
    assert tracked.json()["status"] == "OUT_FOR_DELIVERY"


def test_closed_restaurant_cannot_accept_items(client: TestClient):
    token = make_token(client)
    response = client.post(
        "/api/cart/items",
        headers={"Authorization": f"Bearer {token}"},
        json={"dish_id": "D0301", "quantity": 1},
    )
    assert response.status_code == 400
    assert "closed" in response.json()["detail"]


def test_mcp_requires_auth_and_publishes_all_typed_tools(client: TestClient):
    request = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {},
    }
    no_auth = client.post(
        "/mcp", json=request,
        headers={"Accept": "application/json, text/event-stream", "Host": "localhost:8000"},
    )
    assert no_auth.status_code == 401
    token = make_token(client, allergens=["peanut"])
    response = client.post(
        "/mcp",
        json=request,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "Host": "localhost:8000",
        },
    )
    assert response.status_code == 200
    tools = response.json()["result"]["tools"]
    assert {tool["name"] for tool in tools} == {
        "search_restaurants", "get_menu", "add_to_cart", "view_cart",
        "preview_order", "place_order", "track_order", "cancel_order",
    }
    assert all(tool.get("inputSchema") and tool.get("outputSchema") for tool in tools)


def test_chat_edit_updates_cart_but_does_not_place_order(client: TestClient):
    user_id, _ = core.create_user({
        "diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500,
    })
    first = agent.handle_chat(user_id, "a spicy vegetarian dinner under 500")
    assert first.get("cart", {}).get("items")
    second = agent.handle_chat(user_id, "make it two", first["conversation_id"])
    assert second["cart"]["items"][0]["quantity"] == 2
    assert "order" not in second
    assert any(call["name"] == "preview_order" for call in second["trace"])


def test_agent_returns_a_dish_for_cuisine_and_budget_request(client: TestClient):
    user_id, _ = core.create_user({
        "diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500,
    })
    result = agent.handle_chat(user_id, "south indian cuisine under 500")
    assert result.get("cart", {}).get("items")
    item = result["cart"]["items"][0]
    menu = core.get_menu(user_id, item["restaurant_id"])
    assert menu["restaurant"]["cuisine"] == "South Indian"
    assert item["price"] < 500


def test_profile_address_is_validated_and_used_for_eta(client: TestClient):
    user_id, _ = core.create_user({
        "diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500,
    })
    with core.connect() as db:
        restaurant = db.execute("SELECT lat,lng FROM restaurants WHERE id='R001'").fetchone()
    with pytest.raises(ValueError, match="coordinates"):
        core.update_profile(user_id, {
            "diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500,
            "address": {"lat": 1000, "lng": 77},
        })
    profile = core.update_profile(user_id, {
        "diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500,
        "address": {"lat": restaurant["lat"], "lng": restaurant["lng"]},
    })
    assert profile["address"]["lat"] == restaurant["lat"]
    assert core.get_menu(user_id, "R001")["restaurant"]["travel_minutes"] == 5


def test_explore_filters_return_spice_safe_dish_counts(client: TestClient):
    token = make_token(client, allergens=["peanut"])
    response = client.get(
        "/api/restaurants?city=Bengaluru&max_price=300&min_spice=4&limit=100",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.json()
    restaurant = response.json()[0]
    menu = client.get(
        f"/api/restaurants/{restaurant['id']}/menu",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    matches = [
        dish for dish in menu["dishes"]
        if dish["price"] <= 300 and dish["spice_level"] >= 4
    ]
    assert restaurant["safe_dish_count"] == len(matches)
    assert restaurant["price_for_two"] == min(dish["price"] for dish in matches) * 2
    assert restaurant["distance_km"] > 0


def test_explore_combines_cuisine_rating_and_vegetarian_filters(client: TestClient):
    token = make_token(client, diet="nonveg")
    headers = {"Authorization": f"Bearer {token}"}
    response = client.get(
        "/api/restaurants?city=Bengaluru&cuisine=North%20Indian&min_rating=4.5&vegetarian=true&limit=100",
        headers=headers,
    )
    assert response.status_code == 200
    restaurants = response.json()
    assert restaurants
    assert all(item["cuisine"] == "North Indian" and item["rating"] >= 4.5 for item in restaurants)
    restaurant = restaurants[0]
    menu = client.get(f"/api/restaurants/{restaurant['id']}/menu", headers=headers).json()
    vegetarian_dishes = [dish for dish in menu["dishes"] if dish["veg_type"] == "veg"]
    assert restaurant["safe_dish_count"] == len(vegetarian_dishes)
