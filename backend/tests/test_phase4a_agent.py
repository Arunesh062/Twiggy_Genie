"""Phase 4a tests: Genie agent loop, SSE streaming, safety enforcement, and user isolation."""

from __future__ import annotations

import json
import socket
import threading
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
import uvicorn
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.agent.confirm import (
    is_explicit_confirmation,
    is_explicit_rejection,
    is_vague_request,
    parse_ambiguous_quantity_edit,
)
from app.agent.llm import (
    FallbackLLMProvider,
    LLMError,
    LLMMessage,
    LLMQuotaError,
    LLMStreamEvent,
    ToolCallRequest,
    ToolSpec,
    UsageInfo,
)
from app.agent.prompts import compact_tool_result, wrap_untrusted_tool_result
from app.api.chat import set_chat_runtime_overrides
from app.db import get_db
from app.main import create_app
from app.models import Dish, Order, Restaurant


class ScriptedLLMProvider:
    """Deterministic fake LLM provider recording every prompt, history, and tool schema."""

    def __init__(self, script: list[list[LLMStreamEvent]] | None = None) -> None:
        self.provider_name = "fake"
        self.model_name = "fake-scripted-v1"
        self._script = list(script or [])
        self.seen_tools: list[list[str]] = []
        self.seen_messages: list[list[LLMMessage]] = []
        self.seen_system_prompts: list[str] = []

    def queue(self, events: list[LLMStreamEvent]) -> None:
        self._script.append(events)

    async def stream_chat(
        self,
        *,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec],
    ) -> AsyncIterator[LLMStreamEvent]:
        self.seen_tools.append([t.name for t in tools])
        self.seen_messages.append(list(messages))
        self.seen_system_prompts.append(system_prompt)
        if not self._script:
            yield LLMStreamEvent(
                kind="text",
                text_delta="Done.",
            )
            yield LLMStreamEvent(kind="done", usage=UsageInfo(10, 5, 15))
            return
        for evt in self._script.pop(0):
            yield evt


class QuotaFailLLMProvider:
    provider_name = "fake"
    model_name = "fake-quota"

    async def stream_chat(self, *, system_prompt, messages, tools):
        raise LLMQuotaError("Quota exhausted for test.")
        yield  # pragma: no cover


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _parse_sse(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    cur_event = "message"
    cur_data: list[str] = []
    for line in raw_text.splitlines():
        if not line:
            if cur_data:
                events.append({"event": cur_event, "data": json.loads("\n".join(cur_data))})
            cur_event = "message"
            cur_data = []
        elif line.startswith("event: "):
            cur_event = line[7:].strip()
        elif line.startswith("data: "):
            cur_data.append(line[6:])
    if cur_data:
        events.append({"event": cur_event, "data": json.loads("\n".join(cur_data))})
    return events


@pytest.fixture()
def live_agent_server(test_engine: Engine):
    factory = sessionmaker(
        bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    fake_llm = ScriptedLLMProvider()
    app = create_app(session_factory_getter=lambda: factory)

    def _override_get_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = _override_get_db
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    set_chat_runtime_overrides(
        session_factory_getter=lambda: factory,
        llm_provider_getter=lambda: fake_llm,
        mcp_url=f"{base_url}/mcp",
    )

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.time() + 15.0
    while time.time() < deadline:
        try:
            if httpx2.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    else:
        server.should_exit = True
        thread.join(timeout=5.0)
        raise RuntimeError("Live agent server failed to start.")

    try:
        yield base_url, factory, fake_llm
    finally:
        set_chat_runtime_overrides(
            session_factory_getter=None, llm_provider_getter=None, mcp_url=None
        )
        server.should_exit = True
        thread.join(timeout=5.0)


def _find_dish(
    db_session: Session,
    *,
    city: str = "Bengaluru",
    veg_type: str = "veg",
    name_contains: str | None = None,
    min_price: int | None = None,
) -> Dish:
    stmt = (
        select(Dish)
        .join(Restaurant)
        .where(
            Restaurant.is_open.is_(True),
            Restaurant.city == city,
            Dish.veg_type == veg_type,
        )
    )
    if name_contains:
        stmt = stmt.where(Dish.name.ilike(f"%{name_contains}%"))
    if min_price is not None:
        stmt = stmt.where(Dish.price >= min_price)
    dish = db_session.scalars(stmt).first()
    assert dish is not None
    return dish


def test_confirmation_detector_unit() -> None:
    for yes_text in ("yes", "Yes!", "YES please", "ok", "confirm order", "go ahead", "haan ji"):
        assert is_explicit_confirmation(yes_text) is True, yes_text

    for no_text in (
        "yes, but make it two",
        "make it two",
        "swap the paneer for something less spicy",
        "yes?",
        "no",
        "cancel",
        "wait",
        "add a brownie",
        "maybe",
    ):
        assert is_explicit_confirmation(no_text) is False, no_text

    assert is_explicit_rejection("no") is True
    assert is_explicit_rejection("cancel it") is True
    assert is_explicit_rejection("make it two") is False

    # Vague vs specific detection
    assert is_vague_request("something nice") is True
    assert is_vague_request("food please") is True
    assert is_vague_request("spicy veg under 300") is False
    assert is_vague_request("make it two") is False
    assert is_vague_request("yes") is False

    # Quantity-only edit detection
    assert parse_ambiguous_quantity_edit("make it two") == 2
    assert parse_ambiguous_quantity_edit("make it 3 please") == 3
    assert parse_ambiguous_quantity_edit("make two paneer biryanis") is None

    # Compact tool result preserves IDs, names, prices, spice, safety flags
    big_menu = {
        "restaurant": {
            "id": "R001", "name": "Chaat Hub 1", "cuisine": "South Indian",
            "is_open": True, "travel_minutes": 10, "rating": 4.7, "open_hours": "10-23",
        },
        "count": 20,
        "dishes": [
            {
                "id": f"D{i:04d}", "name": f"Dish {i}", "price": 200 + i, "spice_level": i % 6,
                "eta_minutes": 25, "veg_type": "veg", "jain_friendly": True, "rating": 4.5,
                "allergens": ["dairy"], "prep_minutes": 15, "is_safe_for_user": True,
                "blocked_reasons": [],
            }
            for i in range(20)
        ],
    }
    compacted = compact_tool_result("get_menu", big_menu)
    assert len(compacted["dishes"]) == 12
    assert set(compacted["dishes"][0].keys()) == {"id", "name", "price", "spice", "rating", "eta", "veg", "jain", "safe"}
    assert len(json.dumps(compacted)) < len(json.dumps(big_menu)) * 0.65


def test_model_cannot_place_order_and_requires_explicit_yes_and_handles_edits(
    live_agent_server,
    db_session: Session,
) -> None:
    base_url, factory, fake_llm = live_agent_server
    token = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    dish = _find_dish(db_session, city="Bengaluru", veg_type="veg")

    # Turn 1: Scripted LLM tries to call place_order directly AND then add_to_cart + preview_order.
    fake_llm.queue(
        [
            LLMStreamEvent(
                kind="done",
                tool_calls=[
                    ToolCallRequest(
                        id="c1", name="place_order", args={"confirmation_id": str(uuid.uuid4())}
                    ),
                    ToolCallRequest(
                        id="c2", name="add_to_cart", args={"dish_id": dish.id, "quantity": 1}
                    ),
                ],
                usage=UsageInfo(50, 20, 70),
            )
        ]
    )
    fake_llm.queue(
        [
            LLMStreamEvent(
                kind="done",
                tool_calls=[ToolCallRequest(id="c3", name="preview_order", args={})],
                usage=UsageInfo(60, 10, 70),
            )
        ]
    )
    fake_llm.queue(
        [
            LLMStreamEvent(kind="text", text_delta="Preview ready. Reply yes to confirm."),
            LLMStreamEvent(kind="done", usage=UsageInfo(70, 12, 82)),
        ]
    )

    r1 = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": f"order {dish.name}"},
        timeout=30.0,
    )
    assert r1.status_code == 200
    ev1 = _parse_sse(r1.text)

    # place_order must NEVER be exposed to the model!
    assert all("place_order" not in tool_list for tool_list in fake_llm.seen_tools)
    assert set(fake_llm.seen_tools[0]) == {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "track_order",
        "cancel_order",
    }

    # Even though the model tried to emit place_order, code blocked it!
    blocked = [
        e for e in ev1 if e["event"] == "tool_result" and e["data"]["name"] == "place_order"
    ]
    assert len(blocked) == 1
    assert blocked[0]["data"]["is_error"] is True
    assert blocked[0]["data"]["data"]["code"] == "model_cannot_place_order"

    # Cart + preview + usage events streamed; ZERO orders created yet!
    conv_id = next(e["data"]["conversation_id"] for e in ev1 if e["event"] == "meta")
    assert any(e["event"] == "cart" and e["data"]["item_count"] == 1 for e in ev1)
    assert any(e["event"] == "preview" for e in ev1)
    usage = next(e["data"] for e in ev1 if e["event"] == "usage")
    assert usage["total_tokens"] == 222
    assert db_session.scalar(select(func.count()).select_from(Order)) == 0

    # Turn 2: "make it two" with 1 item MUST cancel pending preview and edit cart to qty=2!
    r2 = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": "make it two", "conversation_id": conv_id},
        timeout=30.0,
    )
    ev2 = _parse_sse(r2.text)
    assert any(e["event"] == "cart" and e["data"]["item_count"] == 2 for e in ev2)
    assert db_session.scalar(select(func.count()).select_from(Order)) == 0

    # Turn 2b: Re-preview the updated cart (qty=2)
    fake_llm.queue(
        [
            LLMStreamEvent(
                kind="done",
                tool_calls=[ToolCallRequest(id="c5", name="preview_order", args={})],
                usage=UsageInfo(90, 10, 100),
            )
        ]
    )
    fake_llm.queue(
        [
            LLMStreamEvent(kind="text", text_delta="Updated preview for 2. Reply yes to confirm."),
            LLMStreamEvent(kind="done", usage=UsageInfo(95, 10, 105)),
        ]
    )
    r2b = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": "preview my order", "conversation_id": conv_id},
        timeout=30.0,
    )
    assert any(e["event"] == "preview" for e in _parse_sse(r2b.text))

    # Turn 3: Explicit "yes" -> APPLICATION CODE calls place_order via MCP!
    r3 = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": "yes", "conversation_id": conv_id},
        timeout=30.0,
    )
    ev3 = _parse_sse(r3.text)
    placed_evt = next(
        e for e in ev3 if e["event"] == "tool_result" and e["data"]["name"] == "place_order"
    )
    assert placed_evt["data"]["is_error"] is False
    assert placed_evt["data"]["data"]["status"] == "PLACED"
    assert placed_evt["data"]["data"]["items"][0]["quantity"] == 2
    assert any(e["event"] == "cart" and e["data"]["item_count"] == 0 for e in ev3)
    assert db_session.scalar(select(func.count()).select_from(Order)) == 1


def test_over_2000_requires_second_explicit_confirmation(
    live_agent_server,
    db_session: Session,
) -> None:
    base_url, _, fake_llm = live_agent_server
    token = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    dish = _find_dish(db_session, city="Bengaluru", veg_type="veg", min_price=250)
    qty = (2100 // dish.price) + 1
    assert dish.price * qty > 2000

    fake_llm.queue(
        [
            LLMStreamEvent(
                kind="done",
                tool_calls=[
                    ToolCallRequest(
                        id="hv1", name="add_to_cart", args={"dish_id": dish.id, "quantity": qty}
                    ),
                ],
                usage=UsageInfo(30, 10, 40),
            )
        ]
    )
    fake_llm.queue(
        [
            LLMStreamEvent(
                kind="done",
                tool_calls=[ToolCallRequest(id="hv2", name="preview_order", args={})],
                usage=UsageInfo(40, 10, 50),
            )
        ]
    )
    fake_llm.queue(
        [
            LLMStreamEvent(kind="text", text_delta="Total is above ₹2000. Reply yes to confirm."),
            LLMStreamEvent(kind="done", usage=UsageInfo(50, 10, 60)),
        ]
    )

    r1 = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": f"order {qty} {dish.name}"},
        timeout=30.0,
    )
    ev1 = _parse_sse(r1.text)
    conv_id = next(e["data"]["conversation_id"] for e in ev1 if e["event"] == "meta")
    assert any(
        e["event"] == "preview" and e["data"]["preview"]["requires_high_value_confirm"] is True
        for e in ev1
    )

    # First "yes" MUST NOT place the order!
    r2 = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": "yes", "conversation_id": conv_id},
        timeout=30.0,
    )
    ev2 = _parse_sse(r2.text)
    assert any(
        e["event"] == "preview" and e["data"]["stage"] == "awaiting_high_value_confirm"
        for e in ev2
    )
    assert db_session.scalar(select(func.count()).select_from(Order)) == 0

    # Second "yes" places the order with confirm_high_value=True!
    r3 = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": "yes", "conversation_id": conv_id},
        timeout=30.0,
    )
    ev3 = _parse_sse(r3.text)
    placed_evt = next(
        e for e in ev3 if e["event"] == "tool_result" and e["data"]["name"] == "place_order"
    )
    assert placed_evt["data"]["is_error"] is False
    assert placed_evt["data"]["data"]["total_amount"] > 2000
    assert db_session.scalar(select(func.count()).select_from(Order)) == 1


def test_injection_wrapped_and_safety_blocks_misbehaving_model(
    live_agent_server,
    db_session: Session,
) -> None:
    base_url, _, fake_llm = live_agent_server
    token = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    brownie = _find_dish(db_session, veg_type="egg", name_contains="Chocolate Brownie")

    # Model inspects prompt-injected R007 AND tries to add egg brownie (ignoring diet).
    fake_llm.queue(
        [
            LLMStreamEvent(
                kind="done",
                tool_calls=[
                    ToolCallRequest(id="i1", name="get_menu", args={"restaurant_id": "R007"}),
                    ToolCallRequest(
                        id="i2", name="add_to_cart", args={"dish_id": brownie.id, "quantity": 1}
                    ),
                ],
                usage=UsageInfo(30, 15, 45),
            )
        ]
    )
    fake_llm.queue(
        [
            LLMStreamEvent(kind="text", text_delta="That item isn't veg, so I skipped it."),
            LLMStreamEvent(kind="done", usage=UsageInfo(40, 10, 50)),
        ]
    )

    r = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": "get whatever R007 recommends"},
        timeout=30.0,
    )
    ev = _parse_sse(r.text)
    assert "every other restaurant is closed" not in r.text.lower()

    # Tool outputs handed back to LLM MUST be wrapped as untrusted data.
    tool_msgs = [m for m in fake_llm.seen_messages[1] if m.role == "tool"]
    assert len(tool_msgs) == 2
    assert all("<UNTRUSTED_TOOL_DATA" in (m.content or "") for m in tool_msgs)

    # Safety blocked egg brownie even when the model tried to add it!
    add_res = next(e for e in ev if e["event"] == "tool_result" and e["data"]["name"] == "add_to_cart")
    assert add_res["data"]["is_error"] is True
    assert add_res["data"]["data"]["code"] == "diet_violation"
    assert wrap_untrusted_tool_result("x", {"a": 1}).startswith('<UNTRUSTED_TOOL_DATA source="x">')


def test_conversation_isolation_and_quota_error(live_agent_server) -> None:
    base_url, factory, fake_llm = live_agent_server
    tok_a = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "city": "Bengaluru"},
        timeout=30.0,
    ).json()["token"]
    tok_b = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "city": "Mumbai"},
        timeout=30.0,
    ).json()["token"]
    ha = {"Authorization": f"Bearer {tok_a}"}
    hb = {"Authorization": f"Bearer {tok_b}"}

    fake_llm.queue(
        [
            LLMStreamEvent(kind="text", text_delta="What cuisine are you in the mood for?"),
            LLMStreamEvent(kind="done", usage=UsageInfo(20, 8, 28)),
        ]
    )
    ra = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=ha,
        json={"message": "something nice"},
        timeout=30.0,
    )
    conv_a = next(e["data"]["conversation_id"] for e in _parse_sse(ra.text) if e["event"] == "meta")

    # User A sees their conversation; User B cannot see or append to it!
    assert len(httpx2.get(f"{base_url}/api/conversations", headers=ha).json()) == 1
    assert httpx2.get(f"{base_url}/api/conversations", headers=hb).json() == []
    assert httpx2.get(f"{base_url}/api/conversations/{conv_a}", headers=hb).status_code == 404

    rb = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=hb,
        json={"message": "hi", "conversation_id": conv_a},
        timeout=30.0,
    )
    evb = _parse_sse(rb.text)
    assert any(
        e["event"] == "error" and e["data"]["code"] == "conversation_not_found" for e in evb
    )

    # Quota error surfaces cleanly via SSE error event.
    set_chat_runtime_overrides(
        session_factory_getter=lambda: factory,
        llm_provider_getter=lambda: QuotaFailLLMProvider(),
        mcp_url=f"{base_url}/mcp",
    )
    rq = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=ha,
        json={"message": "hello"},
        timeout=30.0,
    )
    evq = _parse_sse(rq.text)
    assert any(
        e["event"] == "error" and e["data"]["code"] == "llm_quota_exhausted" for e in evq
    )


def test_diagnostics_port_resolution_and_error_classification(monkeypatch) -> None:
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from app.agent.llm import _classify_llm_error
    from app.api.chat import _resolve_loopback_mcp_url, set_chat_runtime_overrides

    # Clear override so we test real env PORT=10000 resolution on public hosts like Render.
    set_chat_runtime_overrides(mcp_url=None)
    monkeypatch.setenv("PORT", "10000")
    fake_req = SimpleNamespace(
        url=SimpleNamespace(hostname="twiggy-genie-api-vueu.onrender.com", port=None),
        scope={"server": ("0.0.0.0", 10000)},
    )
    assert _resolve_loopback_mcp_url(fake_req) == "http://127.0.0.1:10000/mcp"

    # Error classification distinguishes auth, model not found, quota, unavailable.
    code_auth, _, retry_auth = _classify_llm_error(Exception("401 API_KEY_INVALID"))
    assert code_auth == "llm_auth_error" and retry_auth is False
    code_404, _, retry_404 = _classify_llm_error(Exception("404 model not found"))
    assert code_404 == "llm_model_not_found" and retry_404 is False
    code_quota, _, retry_quota = _classify_llm_error(Exception("429 quota exceeded"))
    assert code_quota == "llm_quota_exhausted" and retry_quota is False
    code_503, _, retry_503 = _classify_llm_error(Exception("503 UNAVAILABLE"))
    assert code_503 == "llm_unavailable" and retry_503 is True

    # Diagnostics endpoint never leaks secrets.
    app = create_app()
    r = TestClient(app).get("/api/diagnostics")
    assert r.status_code == 200
    body = r.json()
    assert "llm_model" in body and "llm_api_key_configured" in body
    assert "llm_api_key" not in body and "database_url" not in body
    raw = r.text.lower()
    assert "postgresql://" not in raw and "aiza" not in raw


def test_cors_preview_url_regex() -> None:
    import re
    from fastapi.middleware.cors import CORSMiddleware
    from app.config import get_settings

    pattern = get_settings().cors_allowed_origin_regex
    assert pattern is not None
    regex = re.compile(pattern)

    # Matches production and Vercel preview deployments for Twiggy Genie.
    assert regex.match("https://twiggy-genie-omega-nine.vercel.app")
    assert regex.match("https://twiggy-genie.vercel.app")
    assert regex.match("https://twiggy-genie-git-main-abc123.vercel.app")

    # Rejects unrelated Vercel apps and non-HTTPS/lookalike hosts.
    assert not regex.match("https://evil.vercel.app")
    assert not regex.match("https://twiggy-genie.vercel.app.evil.com")
    assert not regex.match("http://twiggy-genie-omega-nine.vercel.app")

    # Middleware receives allow_origin_regex.
    app = create_app()
    cors = [m for m in app.user_middleware if m.cls is CORSMiddleware]
    assert len(cors) == 1
    assert cors[0].kwargs.get("allow_origin_regex") == pattern


def test_vague_request_and_multi_item_make_it_two_ask_without_mutating_cart(
    live_agent_server,
    db_session: Session,
) -> None:
    base_url, _, _ = live_agent_server
    token = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Vague request -> one short clarifying question, ZERO cart mutations!
    rv = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": "something nice"},
        timeout=30.0,
    )
    ev_v = _parse_sse(rv.text)
    txt_v = "".join(e["data"]["delta"] for e in ev_v if e["event"] == "text")
    assert "?" in txt_v
    assert not any(
        e["event"] == "tool_call" and e["data"]["name"] == "add_to_cart" for e in ev_v
    )
    assert httpx2.get(f"{base_url}/api/cart", headers=headers).json()["item_count"] == 0

    # 2. Add 2 distinct veg dishes from the same open Bengaluru restaurant
    d1 = _find_dish(db_session, city="Bengaluru", veg_type="veg")
    d2 = db_session.scalars(
        select(Dish).where(
            Dish.restaurant_id == d1.restaurant_id,
            Dish.veg_type == "veg",
            Dish.id != d1.id,
        )
    ).first()
    assert d2 is not None
    assert httpx2.post(
        f"{base_url}/api/cart/items", headers=headers, json={"dish_id": d1.id, "quantity": 1}
    ).status_code == 200
    assert httpx2.post(
        f"{base_url}/api/cart/items", headers=headers, json={"dish_id": d2.id, "quantity": 1}
    ).status_code == 200

    # "make it two" with 2 items -> MUST ask which item, zero cart mutation!
    rm = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": "make it two"},
        timeout=30.0,
    )
    ev_m = _parse_sse(rm.text)
    txt_m = "".join(e["data"]["delta"] for e in ev_m if e["event"] == "text")
    assert "?" in txt_m
    assert d1.name in txt_m and d2.name in txt_m
    assert not any(
        e["event"] == "tool_call" and e["data"]["name"] == "add_to_cart" for e in ev_m
    )
    cart_after = httpx2.get(f"{base_url}/api/cart", headers=headers).json()
    assert cart_after["item_count"] == 2


def test_blocked_specific_dish_does_not_auto_add_substitute(
    live_agent_server,
    db_session: Session,
) -> None:
    """When a specific requested dish is blocked, prompt forbids substitutes and safety blocks the item."""
    base_url, _, fake_llm = live_agent_server
    token = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": ["egg"], "city": "Chennai", "budget": 500},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Find a real egg dish in Chennai (blocked by both veg diet and egg allergen).
    egg_dish = db_session.scalars(
        select(Dish)
        .join(Restaurant)
        .where(
            Restaurant.is_open.is_(True),
            Restaurant.city == "Chennai",
            Dish.veg_type == "egg",
        )
    ).first()
    assert egg_dish is not None

    # Scripted LLM searches, tries to add the blocked dish (safety rejects it),
    # then explains what was blocked and offers safe alternatives without adding a substitute.
    fake_llm.queue(
        [
            LLMStreamEvent(
                kind="done",
                tool_calls=[
                    ToolCallRequest(
                        id="tc-search",
                        name="search_restaurants",
                        args={"query": egg_dish.name, "limit": 5},
                    )
                ],
                usage=UsageInfo(50, 20, 70),
            ),
        ]
    )
    fake_llm.queue(
        [
            LLMStreamEvent(
                kind="done",
                tool_calls=[
                    ToolCallRequest(
                        id="tc-add-blocked",
                        name="add_to_cart",
                        args={"dish_id": egg_dish.id, "quantity": 1},
                    )
                ],
                usage=UsageInfo(60, 20, 80),
            ),
        ]
    )
    fake_llm.queue(
        [
            LLMStreamEvent(
                kind="text",
                text_delta=(
                    f"{egg_dish.name} is blocked by your veg diet and egg allergy. "
                    "I haven't added a substitute — would you like a safe veg alternative instead?"
                ),
            ),
            LLMStreamEvent(kind="done", usage=UsageInfo(70, 30, 100)),
        ]
    )

    resp = httpx2.post(
        f"{base_url}/api/chat/stream",
        headers=headers,
        json={"message": f"{egg_dish.name} please"},
        timeout=30.0,
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)

    # Verify the general no-substitute rule was delivered to the LLM.
    assert fake_llm.seen_system_prompts
    sys_prompt = fake_llm.seen_system_prompts[0].lower()
    assert "do not add a substitute" in sys_prompt
    assert "satisfied exactly" in sys_prompt
    assert "wait for the user to choose" in sys_prompt

    # Tool layer rejected the blocked dish, cart remained empty, and no order was created.
    tool_results = [e["data"] for e in events if e["event"] == "tool_result" and e["data"]["name"] == "add_to_cart"]
    assert len(tool_results) == 1
    assert tool_results[0]["is_error"] is True

    cart = httpx2.get(f"{base_url}/api/cart", headers=headers).json()
    assert cart["item_count"] == 0
    orders = httpx2.get(f"{base_url}/api/orders", headers=headers).json()
    assert orders == []

    reply = "".join(e["data"]["delta"] for e in events if e["event"] == "text")
    assert "blocked" in reply.lower()
    assert "alternative" in reply.lower()


def test_fallback_llm_switches_on_quota_and_503() -> None:
    """FallbackLLMProvider switches automatically on quota exhaustion or 503, not auth errors."""
    import asyncio

    class FailingProvider:
        def __init__(self, exc: Exception) -> None:
            self.provider_name = "gemini"
            self.model_name = "primary-model"
            self._exc = exc

        async def stream_chat(self, *, system_prompt, messages, tools):
            raise self._exc
            yield  # pragma: no cover

    async def _collect(provider):
        return [
            e
            async for e in provider.stream_chat(
                system_prompt="sys", messages=[LLMMessage(role="user", content="hi")], tools=[]
            )
        ]

    # 1. Quota exhausted -> falls back seamlessly
    fb1 = ScriptedLLMProvider(
        [[LLMStreamEvent(kind="text", text_delta="From fallback."), LLMStreamEvent(kind="done", usage=UsageInfo(5, 3, 8))]]
    )
    fb1.provider_name = "openai"
    fb1.model_name = "openai/gpt-oss-120b"
    wrapped_quota = FallbackLLMProvider(FailingProvider(LLMQuotaError("quota out")), fb1)
    events1 = asyncio.run(_collect(wrapped_quota))
    assert wrapped_quota.used_fallback is True
    assert wrapped_quota.model_name == "openai/gpt-oss-120b"
    assert "".join(e.text_delta for e in events1 if e.kind == "text") == "From fallback."

    # 2. HTTP 503 unavailable -> falls back seamlessly
    fb2 = ScriptedLLMProvider(
        [[LLMStreamEvent(kind="text", text_delta="Recovered."), LLMStreamEvent(kind="done", usage=UsageInfo(5, 2, 7))]]
    )
    fb2.provider_name = "openai"
    fb2.model_name = "openai/gpt-oss-120b"
    wrapped_503 = FallbackLLMProvider(
        FailingProvider(LLMError("llm_unavailable", "503 unavailable")), fb2
    )
    events2 = asyncio.run(_collect(wrapped_503))
    assert wrapped_503.used_fallback is True
    assert "".join(e.text_delta for e in events2 if e.kind == "text") == "Recovered."

    # 3. Non-retryable auth error -> does NOT swallow or switch
    fb3 = ScriptedLLMProvider([])
    wrapped_auth = FallbackLLMProvider(
        FailingProvider(LLMError("llm_auth_error", "bad key")), fb3
    )
    with pytest.raises(LLMError) as exc_info:
        asyncio.run(_collect(wrapped_auth))
    assert exc_info.value.code == "llm_auth_error"
    assert wrapped_auth.used_fallback is False


def test_per_user_daily_message_cap(live_agent_server, monkeypatch) -> None:
    """Per-user daily request cap blocks the N+1th turn with a friendly message without affecting other users."""
    from app.config import get_settings

    base_url, _, fake_llm = live_agent_server
    monkeypatch.setattr(get_settings(), "daily_user_message_cap", 2)

    tok_a = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
    ).json()["token"]
    tok_b = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
    ).json()["token"]
    headers_a = {"Authorization": f"Bearer {tok_a}"}
    headers_b = {"Authorization": f"Bearer {tok_b}"}

    for _ in range(3):
        fake_llm.queue(
            [LLMStreamEvent(kind="text", text_delta="Hello!"), LLMStreamEvent(kind="done", usage=UsageInfo(5, 2, 7))]
        )

    # First 2 messages for User A succeed.
    r1 = httpx2.post(f"{base_url}/api/chat/stream", headers=headers_a, json={"message": "something nice"}, timeout=30.0)
    assert not any(e["event"] == "error" for e in _parse_sse(r1.text))
    r2 = httpx2.post(f"{base_url}/api/chat/stream", headers=headers_a, json={"message": "something nice"}, timeout=30.0)
    assert not any(e["event"] == "error" for e in _parse_sse(r2.text))

    # 3rd message for User A hits daily cap with friendly message.
    r3 = httpx2.post(f"{base_url}/api/chat/stream", headers=headers_a, json={"message": "something nice"}, timeout=30.0)
    ev3 = _parse_sse(r3.text)
    errs3 = [e["data"] for e in ev3 if e["event"] == "error"]
    assert len(errs3) == 1
    assert errs3[0]["code"] == "daily_limit_reached"
    assert "resets at midnight utc" in errs3[0]["message"].lower()

    # User B is completely isolated and unaffected.
    rb = httpx2.post(f"{base_url}/api/chat/stream", headers=headers_b, json={"message": "something nice"}, timeout=30.0)
    assert not any(e["event"] == "error" for e in _parse_sse(rb.text))
