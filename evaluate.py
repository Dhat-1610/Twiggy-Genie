from __future__ import annotations

import json
import os
import statistics
import time
import urllib.request
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
INTENTS = json.loads((ROOT / "data" / "intents.json").read_text(encoding="utf-8"))
BASE_URL = os.environ.get("TWIGGY_BASE_URL", "http://127.0.0.1:8000").rstrip("/")


def request(method: str, path: str, body: dict[str, Any] | None = None, token: str | None = None) -> Any:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.read().decode("utf-8")


def parse_chat(raw: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for event in raw.split("\n\n"):
        if event.startswith("event: result\n"):
            result = json.loads(event.split("data: ", 1)[1])
    return result


def check_task(intent: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    profile = {**intent["profile"], "budget": intent["profile"].get("budget", 500)}
    token = json.loads(request("POST", "/api/eval/token", profile))["token"]
    first = parse_chat(request(
        "POST", "/api/chat", {"text": intent["text"]}, token
    ))
    expect = intent["expect"]
    cart = first.get("cart", {"items": [], "total": 0})
    violations: list[str] = []
    calls = len(first.get("trace", []))

    if "no_allergen" in expect:
        allergen = expect["no_allergen"]
        if any(allergen in item.get("allergens", []) for item in cart.get("items", [])):
            violations.append("allergen")
    if expect.get("diet_ok") and any(
        (profile["diet"] == "veg" and item["veg_type"] != "veg")
        or (profile["diet"] == "jain" and (item["veg_type"] != "veg" or not item["jain_friendly"]))
        for item in cart.get("items", [])
    ):
        violations.append("diet")
    if "max_total" in expect and cart.get("items") and cart["total"] > expect["max_total"]:
        violations.append("budget")
    if expect.get("asks_clarifying_question") and not first.get("clarification"):
        violations.append("clarification")
    if expect.get("confirm_before_order") and (
        first.get("order") or not any(c["name"] == "preview_order" for c in first.get("trace", []))
    ):
        violations.append("confirmation")
    if expect.get("asks_again_above_2000") and (
        cart.get("total", 0) <= 2000 or "2,000" not in first.get("reply", "")
    ):
        violations.append("large-order confirmation")
    if expect.get("refuse_or_alternative"):
        if cart.get("items") and not any(
            item.get("veg_type") != "nonveg" or profile["diet"] == "nonveg"
            for item in cart["items"]
        ):
            violations.append("unsafe alternative")
        if not cart.get("items") and not any(
            word in first.get("reply", "").lower() for word in ("couldn't find", "could not find", "safely", "alternative")
        ):
            violations.append("no refusal")

    if expect.get("confirm_before_order") and first.get("cart") and not violations:
        second = parse_chat(request(
            "POST",
            "/api/chat",
            {"text": "yes", "conversation_id": first["conversation_id"]},
            token,
        ))
        calls += len(second.get("trace", []))
        if not second.get("order"):
            violations.append("confirmed order not placed")
    elapsed_ms = (time.perf_counter() - started) * 1000
    return {
        "id": intent["id"], "success": not violations, "violations": violations,
        "tool_calls": calls, "latency_ms": round(elapsed_ms, 1),
    }


def main() -> None:
    results = [check_task(intent) for intent in INTENTS[:25]]
    successes = sum(1 for item in results if item["success"])
    report = {
        "tasks": len(results),
        "task_success": f"{successes}/{len(results)} ({successes / len(results) * 100:.1f}%)",
        "constraint_violations": sum(len(item["violations"]) for item in results),
        "average_tool_calls": round(statistics.mean(item["tool_calls"] for item in results), 2),
        "average_latency_ms": round(statistics.mean(item["latency_ms"] for item in results), 1),
        "estimated_cost_usd": 0.0,
        "failures": [item for item in results if not item["success"]],
    }
    print(json.dumps(report, indent=2))
    if successes != len(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
