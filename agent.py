from __future__ import annotations

import re
import uuid
from typing import Any

from app import core


def _tool(user_id: str, name: str, arguments: dict[str, Any], trace: list[dict[str, Any]]) -> Any:
    result = core.tool_dispatch(user_id, name, arguments)
    trace.append({"name": name, "arguments": arguments})
    return result


def _quantity(text: str) -> int:
    lower = text.lower()
    match = re.search(r"\b(?:for|make it|qty(?:uantity)?|x)\s*(\d{1,2})\b|\b(\d{1,2})\s+(?:paneer|chicken|biryani|dosa|orders?|plates?)", lower)
    if match:
        return min(99, int(match.group(1) or match.group(2)))
    return 2 if re.search(r"\bfor two\b", lower) else 1


def _price_limit(text: str, profile: dict[str, Any], quantity: int) -> int | None:
    match = re.search(r"(?:under|below|less than|within)\s*[₹rs. ]*\s*(\d{2,5})", text.lower())
    if match:
        return max(0, int(match.group(1)) - 1)
    # A default budget should not silently override an explicitly requested group quantity.
    return None if quantity > 1 else int(profile["budget"])


def _eta_limit(text: str) -> int | None:
    match = re.search(r"(?:arrives?|delivery|within|in)\s*(\d{1,3})\s*(?:minutes?|mins?)\b", text.lower())
    return int(match.group(1)) if match else None


def _food_terms(text: str) -> list[str]:
    lower = text.lower()
    phrases = [
        "hyderabadi chicken biryani", "chicken biryani", "paneer biryani", "egg fried rice",
        "prawn curry", "chilli paneer", "paneer butter masala", "kadai paneer",
        "butter chicken", "chicken kathi roll", "grilled chicken bowl", "egg biryani",
    ]
    return [phrase for phrase in phrases if phrase in lower]


def _category_filter(text: str) -> tuple[str | None, str | None]:
    lower = text.lower()
    cuisine = next(
        (name for name in ("Chinese", "South Indian", "North Indian", "Biryani", "Street Food", "Healthy", "Desserts", "Seafood") if name.lower() in lower),
        None,
    )
    category = "dessert" if any(word in lower for word in ("dessert", "sweet")) else None
    return cuisine, category


def _matches_dish(
    dish: dict[str, Any], terms: list[str], category: str | None, text: str, cuisine: str | None,
) -> bool:
    name = dish["name"].lower()
    if terms:
        base = re.sub(r"\s+\((?:regular|combo|large|special)\)$", "", name)
        return any(term in base for term in terms)
    if category == "dessert":
        return any(word in name for word in ("brownie", "custard", "jamun", "halwa", "dessert", "sweet", "ice cream"))
    if cuisine:
        return True
    if "spicy" in text.lower():
        return dish["spice_level"] >= 4
    if any(word in text.lower() for word in ("light", "lunch", "dinner", "food", "something", "meal", "vegetarian")):
        return True
    return False


def _cart_preview_text(cart: dict[str, Any], over_limit: bool = False) -> str:
    if not cart["items"]:
        return "Your cart is empty."
    lines = [
        f"- {item['quantity']} × {item['name']} — ₹{item['line_total']}"
        for item in cart["items"]
    ]
    eta_text = f"; estimated delivery {cart['eta_minutes']} min" if cart.get("eta_minutes") is not None else ""
    suffix = (
        " This total is over ₹2,000; reply yes to explicitly approve the large order."
        if over_limit else " Reply yes to place it, or tell me what to change."
    )
    return f"Cart preview ({cart['items'][0]['restaurant_name']}):\n" + "\n".join(lines) + f"\nTotal ₹{cart['total']}{eta_text}.{suffix}"


def handle_chat(user_id: str, text: str, conversation_id: str | None = None) -> dict[str, Any]:
    trace: list[dict[str, Any]] = []
    conversation_id = conversation_id or str(uuid.uuid4())
    state = core.conversation_state(user_id, conversation_id)
    lower = text.strip().lower()
    _, profile = core.get_user(user_id)
    if not lower:
        return {"conversation_id": conversation_id, "reply": "What would you like to eat?", "trace": trace}

    if state.get("stage") in {"checkout", "large_order"} and lower in {"yes", "yes please", "confirm", "place it", "go ahead"}:
        try:
            order = _tool(
                user_id,
                "place_order",
                {
                    "confirmation_id": state["confirmation_id"],
                    "confirm_over_2000": state.get("stage") == "large_order",
                },
                trace,
            )
        except ValueError as exc:
            core.save_conversation(user_id, conversation_id, {})
            return {
                "conversation_id": conversation_id,
                "reply": f"I couldn't place that order: {exc}. Please review your cart and preview it again.",
                "trace": trace,
            }
        core.save_conversation(user_id, conversation_id, {})
        return {
            "conversation_id": conversation_id,
            "reply": f"Order {order['order_id']} placed. I’ll keep you updated as it moves through {order['status']}.",
            "order": order,
            "trace": trace,
        }

    if state.get("stage") in {"checkout", "large_order"} and lower in {"no", "no thanks", "cancel", "stop"}:
        core.save_conversation(user_id, conversation_id, {})
        return {"conversation_id": conversation_id, "reply": "Okay, I haven't placed the order.", "trace": trace}

    if lower in {"yes", "yes please", "confirm", "place it", "go ahead"}:
        return {
            "conversation_id": conversation_id,
            "reply": "I don't have a current cart preview to confirm. What would you like to order?",
            "trace": trace,
        }

    if re.fullmatch(r"make it (?:two|2)", lower) and state.get("dish_id"):
        cart = _tool(user_id, "view_cart", {}, trace)
        item = next((entry for entry in cart["items"] if entry["id"] == state["dish_id"]), None)
        if item is None:
            core.save_conversation(user_id, conversation_id, {})
            return {"conversation_id": conversation_id, "reply": "I no longer see that item in your cart. What should I add?", "trace": trace}
        cart = core.add_to_cart(user_id, state["dish_id"], 2, set_quantity=True)
        trace.append({"name": "add_to_cart", "arguments": {"dish_id": state["dish_id"], "quantity": 2}})
        preview = _tool(user_id, "preview_order", {}, trace)
        stage = "large_order" if preview["cart"]["total"] > 2000 else "checkout"
        core.save_conversation(user_id, conversation_id, {
            "stage": stage, "confirmation_id": preview["confirmation_id"], "dish_id": state["dish_id"],
        })
        return {
            "conversation_id": conversation_id,
            "reply": _cart_preview_text(preview["cart"], stage == "large_order"),
            "cart": preview["cart"], "trace": trace,
        }

    if "swap" in lower and "less spicy" in lower and state.get("dish_id"):
        cart = _tool(user_id, "view_cart", {}, trace)
        current = next((entry for entry in cart["items"] if entry["id"] == state["dish_id"]), None)
        if current is None:
            core.save_conversation(user_id, conversation_id, {})
            return {"conversation_id": conversation_id, "reply": "I no longer see that item in your cart. What should I add?", "trace": trace}
        menu = _tool(user_id, "get_menu", {"restaurant_id": current["restaurant_id"]}, trace)
        ingredient = next(
            (word for word in ("paneer", "chicken", "egg") if word in current["name"].lower()),
            None,
        )
        replacements = [
            item for item in menu["dishes"]
            if item["id"] != current["id"]
            and item["spice_level"] < current["spice_level"]
            and (ingredient is None or ingredient in item["name"].lower())
        ]
        if not replacements:
            return {
                "conversation_id": conversation_id,
                "reply": f"I couldn't find a less-spicy {ingredient or 'similar'} option at {current['restaurant_name']}. Your cart is unchanged.",
                "trace": trace,
                "cart": cart,
            }
        replacement = max(replacements, key=lambda item: (item["rating"], -item["spice_level"]))
        core.clear_cart(user_id)
        updated_cart = _tool(
            user_id,
            "add_to_cart",
            {"dish_id": replacement["id"], "quantity": current["quantity"]},
            trace,
        )
        preview = _tool(user_id, "preview_order", {}, trace)
        stage = "large_order" if preview["cart"]["total"] > 2000 else "checkout"
        core.save_conversation(user_id, conversation_id, {
            "stage": stage, "confirmation_id": preview["confirmation_id"], "dish_id": replacement["id"],
        })
        return {
            "conversation_id": conversation_id,
            "reply": f"Swapped {current['name']} for {replacement['name']} (spice level {replacement['spice_level']}).\n"
            + _cart_preview_text(preview["cart"], stage == "large_order"),
            "cart": updated_cart,
            "trace": trace,
        }

    if lower in {"something nice", "something", "surprise me", "make it two"} and not state:
        return {
            "conversation_id": conversation_id,
            "reply": "What cuisine or dish would you like, and do you have a budget or delivery-time limit?",
            "trace": trace,
            "clarification": True,
        }

    explicit_dish = _food_terms(lower)
    cuisine, category = _category_filter(lower)
    if explicit_dish:
        cuisine = None
    is_generic = not explicit_dish and not cuisine and category is None and not any(
        word in lower for word in ("spicy", "light", "lunch", "dinner", "vegetarian", "veg", "jain", "meal")
    )
    if is_generic:
        return {
            "conversation_id": conversation_id,
            "reply": "What kind of food are you in the mood for? You can name a cuisine or dish, or give me a budget.",
            "trace": trace,
            "clarification": True,
        }

    quantity = _quantity(lower)
    max_price = _price_limit(lower, profile, quantity)
    eta_limit = _eta_limit(lower)
    min_spice = 4 if "spicy" in lower else None
    if eta_limit is not None and eta_limit < 5:
        return {"conversation_id": conversation_id, "reply": "I can't find a reliable delivery estimate that short. Would you like a longer ETA?", "trace": trace}

    search_args = {
        "city": profile["city"], "cuisine": cuisine,
        "vegetarian": True if profile["diet"] == "veg" else None,
        "max_price": max_price if quantity == 1 else None,
        "max_eta": eta_limit, "limit": 50,
    }
    restaurants = _tool(user_id, "search_restaurants", search_args, trace)
    candidates: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    for restaurant in restaurants[:15]:
        if not restaurant["is_open"]:
            continue
        menu = _tool(user_id, "get_menu", {"restaurant_id": restaurant["id"]}, trace)
        for dish in menu["dishes"]:
            if not _matches_dish(dish, explicit_dish, category, lower, cuisine):
                continue
            if min_spice and dish["spice_level"] < min_spice:
                continue
            if max_price is not None and quantity == 1 and dish["price"] > max_price:
                continue
            if max_price is not None and dish["price"] * quantity > max_price:
                continue
            if eta_limit is not None and dish["eta_minutes"] > eta_limit:
                continue
            score = (
                (3 if explicit_dish else 0)
                + dish["rating"]
                + (dish["spice_level"] if min_spice else 0)
                - restaurant["eta_minutes"] / 100
            )
            candidates.append((score, restaurant, dish))

    alternative_for: str | None = None
    if not candidates and explicit_dish:
        requested = explicit_dish[0]
        ingredient = next(
            (word for word in ("paneer", "chicken", "egg", "prawn") if word in requested),
            None,
        )
        if ingredient:
            alternative_for = requested
            fallback_restaurants = _tool(
                user_id,
                "search_restaurants",
                {
                    "city": profile["city"],
                    "vegetarian": True if profile["diet"] == "veg" else None,
                    "max_eta": eta_limit,
                    "limit": 50,
                },
                trace,
            )
            for restaurant in fallback_restaurants[:20]:
                if not restaurant["is_open"]:
                    continue
                menu = _tool(user_id, "get_menu", {"restaurant_id": restaurant["id"]}, trace)
                for dish in menu["dishes"]:
                    if ingredient not in dish["name"].lower():
                        continue
                    if min_spice and dish["spice_level"] < min_spice:
                        continue
                    if max_price is not None and dish["price"] * quantity > max_price:
                        continue
                    if eta_limit is not None and dish["eta_minutes"] > eta_limit:
                        continue
                    score = dish["rating"] - restaurant["eta_minutes"] / 100
                    candidates.append((score, restaurant, dish))

    if quantity > 1 and max_price is None:
        large_candidates = [item for item in candidates if item[2]["price"] * quantity > 2000]
        if large_candidates:
            candidates = large_candidates

    if not candidates:
        if explicit_dish:
            response = "I couldn't find a menu item that matches safely within your diet and allergen profile."
        else:
            response = "I couldn't find a safe match for those constraints. Would you like to relax the cuisine or delivery-time limit?"
        return {"conversation_id": conversation_id, "reply": response, "trace": trace}

    candidates.sort(key=lambda item: item[0], reverse=True)
    _, _, dish = candidates[0]
    try:
        cart = _tool(user_id, "add_to_cart", {"dish_id": dish["id"], "quantity": quantity}, trace)
        preview = _tool(user_id, "preview_order", {}, trace)
    except ValueError as exc:
        return {"conversation_id": conversation_id, "reply": f"I couldn't add that safely: {exc}", "trace": trace}
    stage = "large_order" if preview["cart"]["total"] > 2000 else "checkout"
    core.save_conversation(user_id, conversation_id, {
        "stage": stage,
        "confirmation_id": preview["confirmation_id"],
        "dish_id": dish["id"],
    })
    reply = _cart_preview_text(preview["cart"], stage == "large_order")
    if alternative_for:
        reply = f"I couldn't find {alternative_for} on a local menu, so this is a safe alternative. Please review it carefully.\n{reply}"
    return {
        "conversation_id": conversation_id,
        "reply": reply,
        "cart": preview["cart"], "trace": trace,
    }
