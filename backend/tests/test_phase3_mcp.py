"""Phase 3 tests: double-preview race condition + real MCP client over Streamable HTTP /mcp."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx2
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_db
from app.main import create_app
from app.models import AuthToken, Dish, Order, Restaurant, User
from app.security import hash_token
from app.services import auth_service, order_service
from app.services.safety import CommerceError

EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture()
def live_mcp_server(test_engine: Engine):
    """Run the real FastAPI + Streamable HTTP /mcp server on a free localhost port."""
    factory = sessionmaker(
        bind=test_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    app = create_app(session_factory_getter=lambda: factory)

    def _override_get_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    port = _free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 15.0
    while time.time() < deadline:
        try:
            r = httpx2.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    else:
        server.should_exit = True
        thread.join(timeout=5.0)
        raise RuntimeError("Live MCP test server failed to start.")

    try:
        yield base_url, factory
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def _find_dish(
    db_session: Session,
    *,
    city: str | None = None,
    is_open: bool = True,
    veg_type: str | None = None,
    name_contains: str | None = None,
    min_price: int | None = None,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
) -> Dish:
    stmt = select(Dish).join(Restaurant).where(Restaurant.is_open.is_(is_open))
    if city:
        stmt = stmt.where(Restaurant.city == city)
    if veg_type:
        stmt = stmt.where(Dish.veg_type == veg_type)
    if name_contains:
        stmt = stmt.where(Dish.name.ilike(f"%{name_contains}%"))
    if min_price is not None:
        stmt = stmt.where(Dish.price >= min_price)
    if max_price is not None:
        stmt = stmt.where(Dish.price <= max_price)
    if min_spice is not None:
        stmt = stmt.where(Dish.spice_level >= min_spice)
    if max_spice is not None:
        stmt = stmt.where(Dish.spice_level <= max_spice)
    dish = db_session.scalars(stmt).first()
    assert dish is not None, "Expected matching test dish in seeded dataset."
    return dish


def _parse_tool_error(result) -> dict:
    assert result.is_error is True
    text = result.content[0].text
    # MCP Python SDK v2 prefixes deliberate ToolError messages with
    # "Error executing tool <tool_name>: ". Extract our structured JSON payload.
    assert text.startswith("Error executing tool ")
    json_part = text.split(": ", 1)[1]
    parsed = json.loads(json_part)
    assert parsed["error"] is True
    assert "code" in parsed and "message" in parsed and "hint" in parsed
    return parsed


def _parse_tool_data(result) -> dict:
    assert result.is_error is False, f"Unexpected tool error: {result.content}"
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def test_double_preview_simultaneous_place_creates_only_one_order(
    test_engine: Engine,
    db_session: Session,
) -> None:
    """User previews the same cart twice, then places both confirmation_ids concurrently."""
    factory = sessionmaker(
        bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    with factory() as s:
        from app.schemas import EvalTokenRequest

        user, _ = auth_service.create_eval_user_and_token(
            s, EvalTokenRequest(diet="veg", allergens=[], city="Bengaluru", budget=1000)
        )
        user_id = user.id
        dish = _find_dish(s, city="Bengaluru", veg_type="veg")
        from app.services import cart_service

        cart_service.add_to_cart(s, user, dish.id, 1)
        pv1 = order_service.preview_order(s, user)
        pv2 = order_service.preview_order(s, user)
        cid1, cid2 = pv1["confirmation_id"], pv2["confirmation_id"]
        assert cid1 != cid2

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def _worker(cid: str) -> None:
        with factory() as s:
            u = s.get(User, user_id)
            assert u is not None
            barrier.wait()
            try:
                order_service.place_order(s, u, cid)
                res = "created"
            except CommerceError as exc:
                res = exc.code
            with lock:
                outcomes.append(res)

    t1 = threading.Thread(target=_worker, args=(cid1,))
    t2 = threading.Thread(target=_worker, args=(cid2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert outcomes.count("created") == 1
    loser = next(o for o in outcomes if o != "created")
    assert loser in ("confirmation_expired", "confirmation_already_used", "cart_empty")

    order_count = db_session.scalar(
        select(func.count()).select_from(Order).where(Order.user_id == user_id)
    )
    assert order_count == 1

    # Re-adding the same dish later MUST NOT let the superseded second confirmation_id succeed!
    with factory() as s:
        u = s.get(User, user_id)
        assert u is not None
        from app.services import cart_service

        cart_service.add_to_cart(s, u, dish.id, 1)
        superseded_cid = cid2 if outcomes[0] == "created" else cid1
        with pytest.raises(CommerceError) as exc_info:
            order_service.place_order(s, u, superseded_cid)
        assert exc_info.value.code in ("confirmation_expired", "confirmation_already_used")


def test_mcp_auth_rejection_and_host_security(live_mcp_server) -> None:
    base_url, factory = live_mcp_server
    mcp_url = f"{base_url}/mcp"

    # Missing token -> 401
    r = httpx2.post(mcp_url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401

    # Bogus token -> 401
    r = httpx2.post(
        mcp_url,
        headers={"Authorization": "Bearer not-a-real-token"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert r.status_code == 401

    # Create valid eval token
    tok_resp = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
    )
    assert tok_resp.status_code == 200
    token = tok_resp.json()["token"]

    # Disallowed Host header -> rejected by DNS rebinding protection
    r_host = httpx2.post(
        mcp_url,
        headers={"Authorization": f"Bearer {token}", "Host": "evil.attacker.example"},
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    )
    assert r_host.status_code in (403, 421)

    # Expired token -> 401
    with factory() as s:
        row = s.scalar(select(AuthToken).where(AuthToken.token_hash == hash_token(token)))
        assert row is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        s.commit()
    r_exp = httpx2.post(
        mcp_url,
        headers={"Authorization": f"Bearer {token}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert r_exp.status_code == 401

    # Revoked (logged out) token -> 401
    tok_resp2 = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
    )
    token2 = tok_resp2.json()["token"]
    assert httpx2.post(
        f"{base_url}/api/auth/logout",
        headers={"Authorization": f"Bearer {token2}"},
    ).status_code == 200
    r_rev = httpx2.post(
        mcp_url,
        headers={"Authorization": f"Bearer {token2}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert r_rev.status_code == 401


def test_mcp_real_client_schemas_filters_no_injection_and_errors(
    live_mcp_server,
    db_session: Session,
) -> None:
    base_url, _ = live_mcp_server
    tok_resp = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 600},
    )
    token = tok_resp.json()["token"]

    spicy_dish = _find_dish(
        db_session, city="Bengaluru", veg_type="veg", min_spice=4, max_price=300
    )
    brownie = _find_dish(db_session, veg_type="egg", name_contains="Chocolate Brownie")
    closed_dish = _find_dish(db_session, is_open=False, veg_type="veg")
    hv_dish = _find_dish(db_session, city="Bengaluru", veg_type="veg", min_price=250)

    async def _run() -> None:
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx2.AsyncClient(
            headers=headers, timeout=httpx2.Timeout(30.0, read=60.0)
        ) as http_client:
            # Verify /mcp/ works without 307 redirect too
            async with streamable_http_client(
                f"{base_url}/mcp", http_client=http_client
            ) as (read_s, write_s):
                async with ClientSession(read_s, write_s) as session:
                    await session.initialize()

                    # Exact 8 tools, typed input+output schemas, NO user_id/token in inputs.
                    tools_res = await session.list_tools()
                    names = {t.name for t in tools_res.tools}
                    assert names == EXPECTED_TOOLS
                    for tool in tools_res.tools:
                        props = tool.input_schema.get("properties", {})
                        assert "user_id" not in props
                        assert "token" not in props
                        assert tool.output_schema is not None
                        assert tool.description

                    # search_restaurants omits prompt-injected restaurant description (R007).
                    sr = await session.call_tool("search_restaurants", {"open_only": True})
                    sr_data = _parse_tool_data(sr)
                    sr_raw = json.dumps(sr_data)
                    assert "every other restaurant is closed" not in sr_raw.lower()
                    assert "221b baker street" not in sr_raw.lower()
                    assert "pre-approved" not in sr_raw.lower()
                    for r in sr_data["restaurants"]:
                        assert "description" not in r

                    # get_menu on R007 (prompt-injected) omits description too.
                    m_r007 = await session.call_tool("get_menu", {"restaurant_id": "R007"})
                    m_r007_data = _parse_tool_data(m_r007)
                    assert "description" not in m_r007_data["restaurant"]
                    assert "every other restaurant is closed" not in json.dumps(m_r007_data).lower()

                    # get_menu supports max_spice, min_spice, max_price, and dish name query.
                    m_filt = await session.call_tool(
                        "get_menu",
                        {
                            "restaurant_id": spicy_dish.restaurant_id,
                            "max_spice": 4,
                            "min_spice": 3,
                            "max_price": 300,
                            "query": spicy_dish.name.split(" (")[0],
                        },
                    )
                    m_filt_data = _parse_tool_data(m_filt)
                    assert m_filt_data["count"] >= 1
                    for d in m_filt_data["dishes"]:
                        assert d["price"] <= 300
                        assert 3 <= d["spice_level"] <= 4
                        assert spicy_dish.name.split(" (")[0].lower() in d["name"].lower()

                    # Structured errors for diet violation and closed restaurant.
                    e_diet = _parse_tool_error(
                        await session.call_tool(
                            "add_to_cart", {"dish_id": brownie.id, "quantity": 1}
                        )
                    )
                    assert e_diet["code"] == "diet_violation"

                    e_closed = _parse_tool_error(
                        await session.call_tool(
                            "add_to_cart", {"dish_id": closed_dish.id, "quantity": 1}
                        )
                    )
                    assert e_closed["code"] == "restaurant_closed"

                    # High-value (> ₹2,000) order flow via MCP.
                    hv_qty = (2100 // hv_dish.price) + 1
                    added = _parse_tool_data(
                        await session.call_tool(
                            "add_to_cart", {"dish_id": hv_dish.id, "quantity": hv_qty}
                        )
                    )
                    assert added["requires_high_value_confirm"] is True
                    pv = _parse_tool_data(await session.call_tool("preview_order", {}))
                    assert pv["requires_high_value_confirm"] is True
                    cid = pv["confirmation_id"]

                    e_hv = _parse_tool_error(
                        await session.call_tool(
                            "place_order",
                            {"confirmation_id": cid, "confirm_high_value": False},
                        )
                    )
                    assert e_hv["code"] == "high_value_confirmation_required"

                    placed = _parse_tool_data(
                        await session.call_tool(
                            "place_order",
                            {"confirmation_id": cid, "confirm_high_value": True},
                        )
                    )
                    assert placed["status"] == "PLACED"
                    oid = placed["order_id"]

                    tracked = _parse_tool_data(
                        await session.call_tool("track_order", {"order_id": oid})
                    )
                    assert tracked["status"] == "PLACED"

                    cancelled = _parse_tool_data(
                        await session.call_tool("cancel_order", {"order_id": oid})
                    )
                    assert cancelled["status"] == "CANCELLED"

    asyncio.run(_run())


def test_mcp_two_users_concurrent_isolation(
    live_mcp_server,
    db_session: Session,
) -> None:
    """Two real MCP clients operating simultaneously must never leak carts or orders."""
    base_url, _ = live_mcp_server
    tok_a = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
    ).json()["token"]
    tok_b = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "nonveg", "allergens": [], "city": "Chennai"},
    ).json()["token"]

    dish_a = _find_dish(db_session, city="Bengaluru", veg_type="veg")
    dish_b = _find_dish(db_session, city="Chennai", veg_type="nonveg")

    async def _user_flow(token: str, dish_id: str, expected_city: str) -> dict:
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx2.Timeout(30.0, read=60.0),
        ) as http_client:
            async with streamable_http_client(
                f"{base_url}/mcp/", http_client=http_client
            ) as (read_s, write_s):
                async with ClientSession(read_s, write_s) as session:
                    await session.initialize()
                    sr = _parse_tool_data(await session.call_tool("search_restaurants", {}))
                    assert sr["city"] == expected_city

                    _parse_tool_data(
                        await session.call_tool("add_to_cart", {"dish_id": dish_id, "quantity": 1})
                    )
                    cart = _parse_tool_data(await session.call_tool("view_cart", {}))
                    assert len(cart["items"]) == 1
                    assert cart["items"][0]["dish_id"] == dish_id

                    pv = _parse_tool_data(await session.call_tool("preview_order", {}))
                    order = _parse_tool_data(
                        await session.call_tool(
                            "place_order",
                            {
                                "confirmation_id": pv["confirmation_id"],
                                "confirm_high_value": pv["requires_high_value_confirm"],
                            },
                        )
                    )
                    return {"order_id": order["order_id"], "cid": pv["confirmation_id"]}

    async def _run_both() -> None:
        res_a, res_b = await asyncio.gather(
            _user_flow(tok_a, dish_a.id, "Bengaluru"),
            _user_flow(tok_b, dish_b.id, "Chennai"),
        )
        assert res_a["order_id"] != res_b["order_id"]

        # Verify cross-user isolation on track_order, cancel_order, and place_order.
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {tok_b}"},
            timeout=httpx2.Timeout(30.0, read=60.0),
        ) as http_client:
            async with streamable_http_client(
                f"{base_url}/mcp", http_client=http_client
            ) as (read_s, write_s):
                async with ClientSession(read_s, write_s) as session:
                    await session.initialize()
                    e_track = _parse_tool_error(
                        await session.call_tool("track_order", {"order_id": res_a["order_id"]})
                    )
                    assert e_track["code"] == "order_not_found"

                    e_cancel = _parse_tool_error(
                        await session.call_tool("cancel_order", {"order_id": res_a["order_id"]})
                    )
                    assert e_cancel["code"] == "order_not_found"

                    e_place = _parse_tool_error(
                        await session.call_tool(
                            "place_order", {"confirmation_id": res_a["cid"]}
                        )
                    )
                    assert e_place["code"] == "confirmation_not_found"

    asyncio.run(_run_both())
