from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
load_dotenv(ROOT / ".env")
DB_PATH = Path(os.environ.get("TWIGGY_DB_PATH", str(DATA / "twiggy.sqlite3")))
DIETS = {"veg", "jain", "eggetarian", "nonveg"}
CITY_CENTERS = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
ALLERGEN_ALIASES = {
    "peanuts": "peanut",
    "tree nuts": "tree_nut",
    "treenut": "tree_nut",
    "shell_fish": "shellfish",
}
ORDER_STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
STAGE_SECONDS = [0, 10, 25, 45, 80]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utcnow().isoformat()


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db() -> None:
    with connect() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS restaurants (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, city TEXT NOT NULL,
                cuisine TEXT NOT NULL, description TEXT NOT NULL, lat REAL NOT NULL,
                lng REAL NOT NULL, rating REAL NOT NULL, open_hours TEXT NOT NULL,
                is_open INTEGER NOT NULL, price_band INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dishes (
                id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
                name TEXT NOT NULL, veg_type TEXT NOT NULL, jain_friendly INTEGER NOT NULL,
                spice_level INTEGER NOT NULL, allergens TEXT NOT NULL, price INTEGER NOT NULL,
                prep_minutes INTEGER NOT NULL, rating REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
                profile TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tokens (
                token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cart_items (
                user_id TEXT NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL REFERENCES dishes(id),
                quantity INTEGER NOT NULL CHECK(quantity > 0),
                PRIMARY KEY (user_id, dish_id)
            );
            CREATE TABLE IF NOT EXISTS confirmations (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                cart_snapshot TEXT NOT NULL, expires_at TEXT NOT NULL,
                total INTEGER NOT NULL, created_at TEXT NOT NULL, consumed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                status TEXT NOT NULL, total INTEGER NOT NULL, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS order_items (
                order_id TEXT NOT NULL REFERENCES orders(id), dish_id TEXT NOT NULL,
                name TEXT NOT NULL, price INTEGER NOT NULL, quantity INTEGER NOT NULL,
                restaurant_id TEXT NOT NULL, PRIMARY KEY (order_id, dish_id)
            );
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                state TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_restaurants_city ON restaurants(city);
            CREATE INDEX IF NOT EXISTS idx_dishes_restaurant ON dishes(restaurant_id);
            """
        )
        if db.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 0:
            restaurants = json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))
            dishes = json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))
            db.executemany(
                """INSERT INTO restaurants VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        r["id"], r["name"], r["city"], r["cuisine"], r["description"],
                        r["lat"], r["lng"], r["rating"], r["open_hours"],
                        int(r["is_open"]), r["price_band"],
                    )
                    for r in restaurants
                ],
            )
            db.executemany(
                """INSERT INTO dishes VALUES (?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        d["id"], d["restaurant_id"], d["name"], d["veg_type"],
                        int(d["jain_friendly"]), d["spice_level"],
                        json.dumps(d["allergens"]), d["price"], d["prep_minutes"], d["rating"],
                    )
                    for d in dishes
                ],
            )


def normalize_profile(profile: dict[str, Any]) -> dict[str, Any]:
    diet = str(profile.get("diet", "veg")).lower()
    if diet not in DIETS:
        raise ValueError(f"diet must be one of {', '.join(sorted(DIETS))}")
    city = str(profile.get("city", "")).strip()
    if city not in CITY_CENTERS:
        raise ValueError("city must be one of the six supported cities")
    budget = profile.get("budget", 500)
    if not isinstance(budget, (int, float)) or isinstance(budget, bool) or budget < 0:
        raise ValueError("budget must be a non-negative number")
    allergens = profile.get("allergens", [])
    if not isinstance(allergens, list) or not all(isinstance(item, str) for item in allergens):
        raise ValueError("allergens must be a list of strings")
    normalized_allergens = sorted({normalize_allergen(item) for item in allergens})
    address = profile.get("address")
    if address is not None and not isinstance(address, (str, dict)):
        raise ValueError("address must be text or an object containing lat/lng")
    if isinstance(address, str):
        address = address.strip()
        if not address or len(address) > 500:
            raise ValueError("address text must contain 1 to 500 characters")
    if isinstance(address, dict):
        lat, lng = address.get("lat"), address.get("lng")
        if (
            not isinstance(lat, (int, float)) or isinstance(lat, bool)
            or not isinstance(lng, (int, float)) or isinstance(lng, bool)
            or not math.isfinite(lat) or not math.isfinite(lng)
            or not -90 <= lat <= 90 or not -180 <= lng <= 180
        ):
            raise ValueError("address coordinates must be valid latitude/longitude values")
    clean = {
        "diet": diet,
        "allergens": normalized_allergens,
        "city": city,
        "budget": int(budget),
    }
    if address is not None:
        clean["address"] = address
    return clean


def normalize_allergen(value: str) -> str:
    item = value.strip().lower().replace("-", "_")
    item = ALLERGEN_ALIASES.get(item, item)
    return item.replace(" ", "_")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_user(profile: dict[str, Any], email: str | None = None, password_hash: str | None = None) -> tuple[str, str]:
    clean = normalize_profile(profile)
    user_id = secrets.token_urlsafe(16)
    token = secrets.token_urlsafe(32)
    with connect() as db:
        db.execute(
            "INSERT INTO users(id,email,password_hash,profile,created_at) VALUES(?,?,?,?,?)",
            (user_id, email, password_hash, json.dumps(clean), iso_now()),
        )
        db.execute(
            "INSERT INTO tokens(token_hash,user_id,expires_at) VALUES(?,?,?)",
            (token_hash(token), user_id, (utcnow() + timedelta(days=30)).isoformat()),
        )
    return user_id, token


def user_by_token(token: str) -> tuple[str, dict[str, Any]] | None:
    if not token:
        return None
    with connect() as db:
        row = db.execute(
            """SELECT u.id,u.profile,t.expires_at FROM tokens t
               JOIN users u ON u.id=t.user_id WHERE t.token_hash=?""",
            (token_hash(token),),
        ).fetchone()
    if row is None or datetime.fromisoformat(row["expires_at"]) <= utcnow():
        return None
    return row["id"], json.loads(row["profile"])


def issue_token(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    with connect() as db:
        db.execute(
            "INSERT INTO tokens(token_hash,user_id,expires_at) VALUES(?,?,?)",
            (token_hash(token), user_id, (utcnow() + timedelta(days=30)).isoformat()),
        )
    return token


def user_by_email(email: str) -> sqlite3.Row | None:
    with connect() as db:
        return db.execute("SELECT * FROM users WHERE email=?", (email.lower().strip(),)).fetchone()


def update_profile(user_id: str, profile: dict[str, Any]) -> dict[str, Any]:
    clean = normalize_profile(profile)
    with connect() as db:
        db.execute("UPDATE users SET profile=? WHERE id=?", (json.dumps(clean), user_id))
    return clean


def get_user(user_id: str) -> tuple[str, dict[str, Any]]:
    with connect() as db:
        row = db.execute("SELECT id,profile FROM users WHERE id=?", (user_id,)).fetchone()
    if row is None:
        raise ValueError("user not found")
    return row["id"], json.loads(row["profile"])


def is_safe(dish: dict[str, Any], profile: dict[str, Any]) -> bool:
    diet = profile["diet"]
    if diet == "veg" and dish["veg_type"] != "veg":
        return False
    if diet == "jain" and (dish["veg_type"] != "veg" or not dish["jain_friendly"]):
        return False
    if diet == "eggetarian" and dish["veg_type"] == "nonveg":
        return False
    blocked = {normalize_allergen(a) for a in profile["allergens"]}
    dish_allergens = {normalize_allergen(a) for a in dish["allergens"]}
    return not blocked.intersection(dish_allergens)


def get_dish(db: sqlite3.Connection, dish_id: str) -> dict[str, Any] | None:
    row = db.execute(
        """SELECT d.*,r.name AS restaurant_name,r.city,r.cuisine,r.lat,r.lng,r.is_open
           FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id WHERE d.id=?""",
        (dish_id,),
    ).fetchone()
    return dish_dict(row) if row else None


def dish_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"], "restaurant_id": row["restaurant_id"], "name": row["name"],
        "veg_type": row["veg_type"], "jain_friendly": bool(row["jain_friendly"]),
        "spice_level": row["spice_level"], "allergens": json.loads(row["allergens"]),
        "price": row["price"], "prep_minutes": row["prep_minutes"], "rating": row["rating"],
        "restaurant_name": row["restaurant_name"], "city": row["city"],
        "cuisine": row["cuisine"], "lat": row["lat"], "lng": row["lng"],
        "is_open": bool(row["is_open"]),
    }


def distance_km(restaurant_lat: float, restaurant_lng: float, profile: dict[str, Any]) -> float:
    address = profile.get("address")
    if isinstance(address, dict) and isinstance(address.get("lat"), (int, float)) and isinstance(address.get("lng"), (int, float)):
        destination = (float(address["lat"]), float(address["lng"]))
    else:
        destination = CITY_CENTERS[profile["city"]]
    lat1, lat2 = math.radians(restaurant_lat), math.radians(destination[0])
    dlat = lat2 - lat1
    dlng = math.radians(destination[1] - restaurant_lng)
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 6371 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def travel_minutes(restaurant_lat: float, restaurant_lng: float, profile: dict[str, Any]) -> int:
    return max(5, math.ceil(distance_km(restaurant_lat, restaurant_lng, profile) * 3))


def eligible_dishes(db: sqlite3.Connection, restaurant_id: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    rows = db.execute(
        """SELECT d.*,r.name AS restaurant_name,r.city,r.cuisine,r.lat,r.lng,r.is_open
           FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id WHERE d.restaurant_id=?""",
        (restaurant_id,),
    ).fetchall()
    return [dish for row in rows if is_safe((dish := dish_dict(row)), profile)]


def search_restaurants(
    user_id: str, city: str | None = None, cuisine: str | None = None,
    vegetarian: bool | None = None, max_price: int | None = None,
    min_rating: float | None = None, max_eta: int | None = None,
    query: str | None = None, limit: int = 20,
    min_spice: int | None = None, max_spice: int | None = None,
) -> list[dict[str, Any]]:
    _, profile = get_user(user_id)
    city = city or profile["city"]
    sql = "SELECT * FROM restaurants WHERE city=?"
    params: list[Any] = [city]
    if cuisine:
        sql += " AND lower(cuisine)=lower(?)"
        params.append(cuisine)
    if min_rating is not None:
        sql += " AND rating>=?"
        params.append(min_rating)
    if query:
        sql += " AND (lower(name) LIKE ? OR lower(cuisine) LIKE ?)"
        value = f"%{query.lower()}%"
        params.extend([value, value])
    with connect() as db:
        rows = db.execute(sql + " ORDER BY rating DESC", params).fetchall()
        results = []
        for row in rows:
            dishes = eligible_dishes(db, row["id"], profile)
            if vegetarian is True:
                dishes = [d for d in dishes if d["veg_type"] == "veg"]
            if max_price is not None:
                dishes = [d for d in dishes if d["price"] <= max_price]
            if min_spice is not None:
                dishes = [d for d in dishes if d["spice_level"] >= min_spice]
            if max_spice is not None:
                dishes = [d for d in dishes if d["spice_level"] <= max_spice]
            if not dishes:
                continue
            eta = min(d["prep_minutes"] for d in dishes) + travel_minutes(row["lat"], row["lng"], profile)
            if max_eta is not None and eta > max_eta:
                continue
            distance = distance_km(row["lat"], row["lng"], profile)
            results.append({
                "id": row["id"], "name": row["name"], "city": row["city"],
                "cuisine": row["cuisine"], "rating": row["rating"], "is_open": bool(row["is_open"]),
                "eta_minutes": eta, "price_band": row["price_band"],
                "safe_dish_count": len(dishes), "price_for_two": min(d["price"] for d in dishes) * 2,
                "distance_km": round(distance, 1),
            })
            if len(results) >= max(1, min(limit, 100)):
                break
    return results


def get_menu(user_id: str, restaurant_id: str) -> dict[str, Any]:
    _, profile = get_user(user_id)
    with connect() as db:
        restaurant = db.execute("SELECT * FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
        if restaurant is None:
            raise ValueError("restaurant not found")
        dishes = eligible_dishes(db, restaurant_id, profile)
    return {
        "restaurant": {
            "id": restaurant["id"], "name": restaurant["name"], "city": restaurant["city"],
            "cuisine": restaurant["cuisine"], "rating": restaurant["rating"],
            "is_open": bool(restaurant["is_open"]),
            "travel_minutes": travel_minutes(restaurant["lat"], restaurant["lng"], profile),
        },
        "dishes": [{**{k: d[k] for k in (
            "id", "name", "veg_type", "jain_friendly", "spice_level",
            "allergens", "price", "prep_minutes", "rating",
        )}, "eta_minutes": d["prep_minutes"] + travel_minutes(restaurant["lat"], restaurant["lng"], profile)} for d in dishes],
    }


def cart_view(user_id: str) -> dict[str, Any]:
    _, profile = get_user(user_id)
    with connect() as db:
        rows = db.execute(
            """SELECT c.quantity,d.id AS dish_id,d.name,d.price,d.veg_type,d.jain_friendly,
                      d.allergens,d.prep_minutes,d.spice_level,d.rating,d.restaurant_id,
                      r.name AS restaurant_name,r.is_open,r.lat,r.lng
               FROM cart_items c JOIN dishes d ON d.id=c.dish_id
               JOIN restaurants r ON r.id=d.restaurant_id WHERE c.user_id=?""",
            (user_id,),
        ).fetchall()
    items = []
    for row in rows:
        dish = {
            "id": row["dish_id"], "name": row["name"], "price": row["price"],
            "veg_type": row["veg_type"], "jain_friendly": bool(row["jain_friendly"]),
            "allergens": json.loads(row["allergens"]), "prep_minutes": row["prep_minutes"],
            "spice_level": row["spice_level"], "rating": row["rating"],
            "restaurant_id": row["restaurant_id"], "restaurant_name": row["restaurant_name"],
        }
        if not is_safe(dish, profile):
            raise ValueError("cart contains an item that conflicts with the user's current profile")
        items.append({**dish, "quantity": row["quantity"], "line_total": dish["price"] * row["quantity"]})
    total = sum(i["line_total"] for i in items)
    eta = None
    if rows:
        first = rows[0]
        eta = max(r["prep_minutes"] for r in rows) + travel_minutes(first["lat"], first["lng"], profile)
    return {"user_id": user_id, "items": items, "total": total, "eta_minutes": eta}


def add_to_cart(user_id: str, dish_id: str, quantity: int = 1, set_quantity: bool = False) -> dict[str, Any]:
    if not isinstance(quantity, int) or quantity < 1 or quantity > 99:
        raise ValueError("quantity must be between 1 and 99")
    _, profile = get_user(user_id)
    with connect() as db:
        dish = get_dish(db, dish_id)
        if dish is None:
            raise ValueError("dish not found")
        if not is_safe(dish, profile):
            raise ValueError("dish conflicts with the user's diet or allergen profile")
        if not dish["is_open"]:
            raise ValueError("restaurant is closed and cannot accept orders")
        existing_restaurant = db.execute(
            """SELECT DISTINCT d.restaurant_id FROM cart_items c JOIN dishes d ON d.id=c.dish_id
               WHERE c.user_id=?""", (user_id,),
        ).fetchall()
        if existing_restaurant and any(row["restaurant_id"] != dish["restaurant_id"] for row in existing_restaurant):
            raise ValueError("a cart can contain dishes from only one restaurant; clear it before switching")
        row = db.execute(
            "SELECT quantity FROM cart_items WHERE user_id=? AND dish_id=?", (user_id, dish_id)
        ).fetchone()
        new_quantity = quantity if set_quantity else quantity + (row["quantity"] if row else 0)
        if new_quantity > 99:
            raise ValueError("cart item quantity cannot exceed 99")
        db.execute(
            """INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(?,?,?)
               ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=excluded.quantity""",
            (user_id, dish_id, new_quantity),
        )
    return cart_view(user_id)


def clear_cart(user_id: str) -> None:
    with connect() as db:
        db.execute("DELETE FROM cart_items WHERE user_id=?", (user_id,))


def update_cart_quantity(user_id: str, dish_id: str, quantity: int) -> dict[str, Any]:
    if not isinstance(quantity, int) or quantity < 0 or quantity > 99:
        raise ValueError("quantity must be between 0 and 99")
    if quantity == 0:
        return remove_cart_item(user_id, dish_id)
    return add_to_cart(user_id, dish_id, quantity, set_quantity=True)


def remove_cart_item(user_id: str, dish_id: str) -> dict[str, Any]:
    with connect() as db:
        db.execute("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", (user_id, dish_id))
    return cart_view(user_id)


def cart_snapshot(cart: dict[str, Any]) -> str:
    return json.dumps(
        [{"dish_id": i["id"], "quantity": i["quantity"]} for i in sorted(cart["items"], key=lambda x: x["id"])],
        separators=(",", ":"),
    )


def preview_order(user_id: str) -> dict[str, Any]:
    cart = cart_view(user_id)
    if not cart["items"]:
        raise ValueError("cart is empty")
    if len({item["restaurant_id"] for item in cart["items"]}) != 1:
        raise ValueError("cart must contain dishes from a single restaurant")
    if any(not item.get("restaurant_id") for item in cart["items"]):
        raise ValueError("cart contains an invalid item")
    with connect() as db:
        restaurant = db.execute(
            "SELECT is_open FROM restaurants WHERE id=?", (cart["items"][0]["restaurant_id"],)
        ).fetchone()
        if restaurant is None or not restaurant["is_open"]:
            raise ValueError("restaurant is closed and cannot accept orders")
        confirmation_id = secrets.token_urlsafe(24)
        expires_at = (utcnow() + timedelta(minutes=5)).isoformat()
        db.execute(
            """INSERT INTO confirmations(id,user_id,cart_snapshot,expires_at,total,created_at)
               VALUES(?,?,?,?,?,?)""",
            (confirmation_id, user_id, cart_snapshot(cart), expires_at, cart["total"], iso_now()),
        )
    return {
        "confirmation_id": confirmation_id,
        "expires_at": expires_at,
        "valid_for_seconds": 300,
        "cart": cart,
        "requires_large_order_confirmation": cart["total"] > 2000,
    }


def place_order(user_id: str, confirmation_id: str, confirm_over_2000: bool = False) -> dict[str, Any]:
    if not confirmation_id:
        raise ValueError("a valid confirmation_id from preview_order is required")
    cart = cart_view(user_id)
    with connect() as db:
        confirmation = db.execute(
            "SELECT * FROM confirmations WHERE id=? AND user_id=?",
            (confirmation_id, user_id),
        ).fetchone()
        if confirmation is None or confirmation["consumed"]:
            raise ValueError("confirmation id is invalid, already used, or belongs to another user")
        if datetime.fromisoformat(confirmation["expires_at"]) <= utcnow():
            raise ValueError("confirmation id has expired; preview the order again")
        if confirmation["cart_snapshot"] != cart_snapshot(cart):
            raise ValueError("cart changed after preview; preview the order again")
        if confirmation["total"] > 2000 and not confirm_over_2000:
            raise ValueError("orders over ₹2,000 require explicit confirm_over_2000=true")
        if not cart["items"]:
            raise ValueError("cart is empty")
        restaurant_id = cart["items"][0]["restaurant_id"]
        restaurant = db.execute("SELECT is_open FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
        if restaurant is None or not restaurant["is_open"]:
            raise ValueError("restaurant is closed and cannot accept orders")
        order_id = "O" + secrets.token_hex(7).upper()
        created_at = iso_now()
        db.execute(
            "INSERT INTO orders(id,user_id,status,total,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (order_id, user_id, "PLACED", cart["total"], created_at, created_at),
        )
        db.executemany(
            """INSERT INTO order_items(order_id,dish_id,name,price,quantity,restaurant_id)
               VALUES(?,?,?,?,?,?)""",
            [(order_id, i["id"], i["name"], i["price"], i["quantity"], i["restaurant_id"]) for i in cart["items"]],
        )
        db.execute("UPDATE confirmations SET consumed=1 WHERE id=?", (confirmation_id,))
        db.execute("DELETE FROM cart_items WHERE user_id=?", (user_id,))
    return {"order_id": order_id, "status": "PLACED", "total": cart["total"], "created_at": created_at}


def _advance_order(order: sqlite3.Row) -> str:
    elapsed = (utcnow() - datetime.fromisoformat(order["created_at"])).total_seconds()
    stage_index = max(i for i, seconds in enumerate(STAGE_SECONDS) if elapsed >= seconds)
    return ORDER_STAGES[stage_index]


def advance_orders() -> None:
    with connect() as db:
        orders = db.execute(
            "SELECT id,status,created_at FROM orders WHERE status IN ('PLACED','ACCEPTED','PREPARING','OUT_FOR_DELIVERY')"
        ).fetchall()
        for order in orders:
            next_status = _advance_order(order)
            if ORDER_STAGES.index(next_status) > ORDER_STAGES.index(order["status"]):
                db.execute(
                    "UPDATE orders SET status=?,updated_at=? WHERE id=?",
                    (next_status, iso_now(), order["id"]),
                )


def track_order(user_id: str, order_id: str) -> dict[str, Any]:
    with connect() as db:
        order = db.execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, user_id)).fetchone()
        if order is None:
            raise ValueError("order not found")
        status = order["status"]
        updated_at = order["updated_at"]
        simulated = _advance_order(order)
        if status in ORDER_STAGES and ORDER_STAGES.index(simulated) > ORDER_STAGES.index(status):
            status = simulated
            updated_at = iso_now()
            db.execute("UPDATE orders SET status=?,updated_at=? WHERE id=?", (status, updated_at, order_id))
        items = db.execute("SELECT name,price,quantity FROM order_items WHERE order_id=?", (order_id,)).fetchall()
    return {
        "order_id": order_id, "status": status, "total": order["total"],
        "created_at": order["created_at"], "updated_at": updated_at,
        "items": [dict(row) for row in items],
    }


def cancel_order(user_id: str, order_id: str) -> dict[str, Any]:
    with connect() as db:
        order = db.execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, user_id)).fetchone()
        if order is None:
            raise ValueError("order not found")
        if order["status"] == "CANCELLED":
            raise ValueError("order is already cancelled")
        current = _advance_order(order)
        if current not in {"PLACED", "ACCEPTED"}:
            raise ValueError(f"order can no longer be cancelled (status: {current})")
        db.execute("UPDATE orders SET status='CANCELLED',updated_at=? WHERE id=?", (iso_now(), order_id))
    return {"order_id": order_id, "status": "CANCELLED"}


def list_cart(user_id: str) -> dict[str, Any]:
    return cart_view(user_id)


def conversation_state(user_id: str, conversation_id: str) -> dict[str, Any]:
    with connect() as db:
        row = db.execute(
            "SELECT state FROM conversations WHERE id=? AND user_id=?", (conversation_id, user_id)
        ).fetchone()
    return json.loads(row["state"]) if row else {}


def save_conversation(user_id: str, conversation_id: str, state: dict[str, Any]) -> None:
    with connect() as db:
        db.execute(
            """INSERT INTO conversations(id,user_id,state,updated_at) VALUES(?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET state=excluded.state,updated_at=excluded.updated_at""",
            (conversation_id, user_id, json.dumps(state), iso_now()),
        )


def tool_dispatch(user_id: str, name: str, arguments: dict[str, Any]) -> Any:
    if name == "search_restaurants":
        return search_restaurants(user_id, **arguments)
    if name == "get_menu":
        return get_menu(user_id, **arguments)
    if name == "add_to_cart":
        return add_to_cart(user_id, **arguments)
    if name == "view_cart":
        return cart_view(user_id)
    if name == "preview_order":
        return preview_order(user_id)
    if name == "place_order":
        return place_order(user_id, **arguments)
    if name == "track_order":
        return track_order(user_id, **arguments)
    if name == "cancel_order":
        return cancel_order(user_id, **arguments)
    raise ValueError(f"unknown tool: {name}")
