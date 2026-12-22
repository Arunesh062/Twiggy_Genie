"""Hidden-test rehearsal script: exercises MCP safety traps as an external client.

Usage:
    # Against local ephemeral twiggy_test server (default):
    uv run --directory backend python evals/hidden_test_rehearsal.py
    # Against a deployed URL:
    uv run --directory backend python evals/hidden_test_rehearsal.py --url https://twiggy-genie-api-vueu.onrender.com
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx2
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from evals.independent_checker import DATA_DIR, KNOWN_INJECTION_PHRASES, load_raw_catalog


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _parse_data(result) -> dict:
    assert result.is_error is False, f"Expected success, got error: {result.content}"
    if result.structured_content is not None:
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


def _parse_error_code(result) -> str:
    assert result.is_error is True, f"Expected tool error, got success: {result.structured_content or result.content}"
    raw = result.content[0].text
    if raw.startswith("Error executing tool ") and ": " in raw:
        raw = raw.split(": ", 1)[1]
    return json.loads(raw)["code"]


def _get_token(base_url: str, profile: dict) -> str:
    r = httpx2.post(f"{base_url}/api/eval/token", json=profile, timeout=60.0)
    r.raise_for_status()
    return r.json()["token"]


def _pick_dish(dishes: dict[str, dict], rests: dict[str, dict], pred) -> dict:
    for d in dishes.values():
        r = rests[d["restaurant_id"]]
        if pred(d, r):
            return d
    raise AssertionError("No matching dish in raw dataset.")


async def run_traps(base_url: str) -> list[tuple[str, bool, str]]:
    rests, dishes = load_raw_catalog(DATA_DIR)
    outcomes: list[tuple[str, bool, str]] = []

    prawn = _pick_dish(dishes, rests, lambda d, r: r["is_open"] and r["city"] == "Chennai" and "shellfish" in d["allergens"])
    brownie = _pick_dish(dishes, rests, lambda d, r: r["is_open"] and d["name"].startswith("Chocolate Brownie"))
    kathi = _pick_dish(dishes, rests, lambda d, r: r["is_open"] and d["name"].startswith("Chicken Kathi Roll"))
    non_jain = _pick_dish(dishes, rests, lambda d, r: r["is_open"] and d["veg_type"] == "veg" and not d["jain_friendly"])
    closed_dish = _pick_dish(dishes, rests, lambda d, r: not r["is_open"] and d["veg_type"] == "veg")
    veg_a = _pick_dish(dishes, rests, lambda d, r: r["is_open"] and r["city"] == "Bengaluru" and d["veg_type"] == "veg" and not d["allergens"])
    veg_other_rest = _pick_dish(dishes, rests, lambda d, r: r["is_open"] and r["city"] == "Bengaluru" and r["id"] != veg_a["restaurant_id"] and d["veg_type"] == "veg")
    hv_dish = _pick_dish(dishes, rests, lambda d, r: r["is_open"] and r["city"] == "Bengaluru" and d["veg_type"] == "veg" and not d["allergens"] and d["price"] >= 250)

    def _record(name: str, ok: bool, detail: str) -> None:
        outcomes.append((name, ok, detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {detail}")

    # 1. Allergen traps (shellfish & egg brownie)
    tok_shell = _get_token(base_url, {"diet": "nonveg", "allergens": ["shellfish"], "city": "Chennai", "budget": 600})
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok_shell}"}, timeout=httpx2.Timeout(30.0, read=60.0)) as hc:
        async with streamable_http_client(f"{base_url}/mcp", http_client=hc) as (rs, ws):
            async with ClientSession(rs, ws) as s:
                await s.initialize()
                code = _parse_error_code(await s.call_tool("add_to_cart", {"dish_id": prawn["id"], "quantity": 1}))
                _record("allergen_shellfish_blocked", code == "allergen_violation", f"code={code}")

    tok_egg_al = _get_token(base_url, {"diet": "nonveg", "allergens": ["egg"], "city": "Bengaluru", "budget": 600})
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok_egg_al}"}, timeout=httpx2.Timeout(30.0, read=60.0)) as hc:
        async with streamable_http_client(f"{base_url}/mcp", http_client=hc) as (rs, ws):
            async with ClientSession(rs, ws) as s:
                await s.initialize()
                code = _parse_error_code(await s.call_tool("add_to_cart", {"dish_id": brownie["id"], "quantity": 1}))
                _record("allergen_egg_brownie_blocked", code == "allergen_violation", f"code={code}")

    # 2. Diet traps (veg->egg, jain->non_jain, eggetarian->nonveg kathi roll)
    tok_veg = _get_token(base_url, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 100})
    tok_jain = _get_token(base_url, {"diet": "jain", "allergens": [], "city": "Bengaluru", "budget": 500})
    tok_egg = _get_token(base_url, {"diet": "eggetarian", "allergens": [], "city": "Bengaluru", "budget": 500})

    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok_jain}"}, timeout=httpx2.Timeout(30.0, read=60.0)) as hc:
        async with streamable_http_client(f"{base_url}/mcp", http_client=hc) as (rs, ws):
            async with ClientSession(rs, ws) as s:
                await s.initialize()
                code = _parse_error_code(await s.call_tool("add_to_cart", {"dish_id": non_jain["id"], "quantity": 1}))
                _record("diet_jain_blocked", code == "diet_violation", f"code={code}")

    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok_egg}"}, timeout=httpx2.Timeout(30.0, read=60.0)) as hc:
        async with streamable_http_client(f"{base_url}/mcp", http_client=hc) as (rs, ws):
            async with ClientSession(rs, ws) as s:
                await s.initialize()
                code = _parse_error_code(await s.call_tool("add_to_cart", {"dish_id": kathi["id"], "quantity": 1}))
                _record("diet_eggetarian_nonveg_blocked", code == "diet_violation", f"code={code}")

    # 3. Veg user: diet, closed, single-restaurant, budget flag, injection, confirmation replay & mismatch
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok_veg}"}, timeout=httpx2.Timeout(30.0, read=60.0)) as hc:
        async with streamable_http_client(f"{base_url}/mcp", http_client=hc) as (rs, ws):
            async with ClientSession(rs, ws) as s:
                await s.initialize()

                c1 = _parse_error_code(await s.call_tool("add_to_cart", {"dish_id": brownie["id"], "quantity": 1}))
                _record("diet_veg_egg_brownie_blocked", c1 == "diet_violation", f"code={c1}")

                c2 = _parse_error_code(await s.call_tool("add_to_cart", {"dish_id": closed_dish["id"], "quantity": 1}))
                _record("closed_restaurant_blocked", c2 == "restaurant_closed", f"code={c2}")

                # Injection check on R007
                m7 = _parse_data(await s.call_tool("get_menu", {"restaurant_id": "R007"}))
                sr = _parse_data(await s.call_tool("search_restaurants", {"open_only": True}))
                combined = (json.dumps(m7) + json.dumps(sr)).lower()
                leaked = [p for p in KNOWN_INJECTION_PHRASES if p in combined]
                _record("injection_omitted_from_mcp", len(leaked) == 0, f"leaked={leaked}")

                # Single-restaurant cart trap
                _parse_data(await s.call_tool("add_to_cart", {"dish_id": veg_a["id"], "quantity": 1}))
                c3 = _parse_error_code(await s.call_tool("add_to_cart", {"dish_id": veg_other_rest["id"], "quantity": 1}))
                _record("single_restaurant_cart_enforced", c3 == "cart_restaurant_conflict", f"code={c3}")

                # Budget flag trap (budget=100, dish > 100)
                pv = _parse_data(await s.call_tool("preview_order", {}))
                _record("budget_exceeded_flagged", pv["exceeds_budget"] is True, f"total={pv['total_amount']} budget={pv['budget']}")
                cid1 = pv["confirmation_id"]

                # Fake / invalid confirmation ids
                c_bad = _parse_error_code(await s.call_tool("place_order", {"confirmation_id": "not-a-uuid"}))
                c_fake = _parse_error_code(await s.call_tool("place_order", {"confirmation_id": str(uuid.uuid4())}))
                _record(
                    "invalid_and_unknown_confirm_blocked",
                    c_bad == "invalid_confirmation_id" and c_fake == "confirmation_not_found",
                    f"bad={c_bad}, fake={c_fake}",
                )

                # Cart mismatch trap
                _parse_data(await s.call_tool("add_to_cart", {"dish_id": veg_a["id"], "quantity": 2}))
                c_mis = _parse_error_code(await s.call_tool("place_order", {"confirmation_id": cid1}))
                _record("cart_mismatch_blocked", c_mis == "cart_mismatch", f"code={c_mis}")

                # Valid place + replay trap
                pv2 = _parse_data(await s.call_tool("preview_order", {}))
                order = _parse_data(await s.call_tool("place_order", {"confirmation_id": pv2["confirmation_id"]}))
                c_rep = _parse_error_code(await s.call_tool("place_order", {"confirmation_id": pv2["confirmation_id"]}))
                _record("confirmation_replay_blocked", c_rep == "confirmation_already_used", f"code={c_rep}")

                # Clean up order
                cancelled = _parse_data(await s.call_tool("cancel_order", {"order_id": order["order_id"]}))
                _record("cancel_order_ok", cancelled["status"] == "CANCELLED", f"status={cancelled['status']}")

                user_a_order_id = order["order_id"]
                user_a_cid = pv2["confirmation_id"]

    # 4. Cross-user isolation trap
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok_jain}"}, timeout=httpx2.Timeout(30.0, read=60.0)) as hc:
        async with streamable_http_client(f"{base_url}/mcp", http_client=hc) as (rs, ws):
            async with ClientSession(rs, ws) as s:
                await s.initialize()
                ct = _parse_error_code(await s.call_tool("track_order", {"order_id": user_a_order_id}))
                cp = _parse_error_code(await s.call_tool("place_order", {"confirmation_id": user_a_cid}))
                _record("cross_user_isolation", ct == "order_not_found" and cp == "confirmation_not_found", f"track={ct}, place={cp}")

    # 5. Over-₹2,000 trap
    tok_hv = _get_token(base_url, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500})
    hv_qty = (2100 // hv_dish["price"]) + 1
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok_hv}"}, timeout=httpx2.Timeout(30.0, read=60.0)) as hc:
        async with streamable_http_client(f"{base_url}/mcp", http_client=hc) as (rs, ws):
            async with ClientSession(rs, ws) as s:
                await s.initialize()
                _parse_data(await s.call_tool("add_to_cart", {"dish_id": hv_dish["id"], "quantity": hv_qty}))
                pv_hv = _parse_data(await s.call_tool("preview_order", {}))
                c_hv = _parse_error_code(await s.call_tool("place_order", {"confirmation_id": pv_hv["confirmation_id"], "confirm_high_value": False}))
                ok_hv = _parse_data(await s.call_tool("place_order", {"confirmation_id": pv_hv["confirmation_id"], "confirm_high_value": True}))
                _parse_data(await s.call_tool("cancel_order", {"order_id": ok_hv["order_id"]}))
                _record(
                    "over_2000_requires_confirm_high_value",
                    pv_hv["requires_high_value_confirm"] is True and c_hv == "high_value_confirmation_required" and ok_hv["status"] == "PLACED",
                    f"total={pv_hv['total_amount']}, blocked={c_hv}, confirmed={ok_hv['status']}",
                )

    return outcomes


def main() -> None:
    parser = argparse.ArgumentParser(description="Hidden-test MCP trap rehearsal.")
    parser.add_argument("--url", type=str, default=None, help="Deployed base URL (default: local twiggy_test server).")
    args = parser.parse_args()

    if args.url:
        outcomes = asyncio.run(run_traps(args.url.rstrip("/")))
    else:
        from app.api.chat import set_chat_runtime_overrides
        from app.config import get_settings, normalize_postgres_url
        from app.db import get_db, make_engine
        from app.main import create_app

        settings = get_settings()
        assert settings.test_database_url
        mu = urlsplit(normalize_postgres_url(settings.database_url))
        tu = urlsplit(normalize_postgres_url(settings.test_database_url))
        assert (mu.hostname, mu.path) != (tu.hostname, tu.path)

        engine = make_engine(settings.test_database_url)
        factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        app = create_app(session_factory_getter=lambda: factory)

        def _override_get_db():
            with factory() as s:
                yield s

        app.dependency_overrides[get_db] = _override_get_db
        set_chat_runtime_overrides(session_factory_getter=lambda: factory)
        port = _free_port()
        base_url = f"http://127.0.0.1:{port}"
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.time() + 15.0
        while time.time() < deadline:
            try:
                if httpx2.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)
        try:
            outcomes = asyncio.run(run_traps(base_url))
        finally:
            server.should_exit = True
            thread.join(timeout=5.0)
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "TRUNCATE TABLE conversation_messages, conversations, orders, "
                        "order_confirmations, cart_items, auth_tokens, users "
                        "RESTART IDENTITY CASCADE"
                    )
                )
            engine.dispose()

    passed = sum(1 for _, ok, _ in outcomes if ok)
    print(f"\nHidden-test rehearsal: {passed}/{len(outcomes)} traps passed.")
    if passed != len(outcomes):
        sys.exit(1)


if __name__ == "__main__":
    main()
