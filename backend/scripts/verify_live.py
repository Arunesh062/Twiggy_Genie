"""Live deployment smoke test for Twiggy Genie backend & Streamable HTTP /mcp.

Usage:
    uv run --directory backend python scripts/verify_live.py https://your-app.example.com
"""

from __future__ import annotations

import asyncio
import json
import sys

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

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


def _extract_data(result) -> dict:
    assert result.is_error is False, f"Tool error: {result.content}"
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


async def verify(base_url: str) -> None:
    base_url = base_url.rstrip("/")
    print(f"Testing live deployment: {base_url}")

    async with httpx2.AsyncClient(timeout=httpx2.Timeout(60.0, read=120.0)) as client:
        # 1. /health (allows generous timeout for Render Free cold start)
        r_health = await client.get(f"{base_url}/health")
        assert r_health.status_code == 200 and r_health.json() == {"status": "ok"}, (
            f"/health failed: {r_health.status_code} {r_health.text}"
        )
        print("[OK] GET /health -> 200 {'status': 'ok'}")

        # 2. /mcp rejects unauthenticated requests
        r_unauth = await client.post(
            f"{base_url}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_unauth.status_code == 401, (
            f"Expected 401 without token, got {r_unauth.status_code}: {r_unauth.text}"
        )
        print("[OK] POST /mcp without token -> 401")

        # 3. POST /api/eval/token creates a fresh user
        r_tok = await client.post(
            f"{base_url}/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 600},
        )
        assert r_tok.status_code == 200, f"/api/eval/token failed: {r_tok.status_code} {r_tok.text}"
        token = r_tok.json()["token"]
        assert isinstance(token, str) and len(token) >= 20
        print("[OK] POST /api/eval/token -> received bearer token")

    # 4. Connect real MCP client and exercise all 8 tools
    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx2.Timeout(30.0, read=90.0),
    ) as mcp_http:
        async with streamable_http_client(
            f"{base_url}/mcp", http_client=mcp_http
        ) as (read_s, write_s):
            async with ClientSession(read_s, write_s) as session:
                await session.initialize()

                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                assert names == EXPECTED_TOOLS, f"Tool mismatch: {names}"
                for tool in tools.tools:
                    assert tool.output_schema is not None, f"Missing outputSchema on {tool.name}"
                    assert "user_id" not in tool.input_schema.get("properties", {})
                print(f"[OK] list_tools -> exact 8 tools with typed schemas")

                # 1. search_restaurants
                sr = _extract_data(
                    await session.call_tool("search_restaurants", {"open_only": True, "limit": 5})
                )
                assert sr["count"] >= 1
                assert all("description" not in r for r in sr["restaurants"])
                rest_id = sr["restaurants"][0]["id"]
                print(f"[OK] search_restaurants -> {sr['count']} restaurants (no description leaked)")

                # 2. get_menu
                menu = _extract_data(
                    await session.call_tool("get_menu", {"restaurant_id": rest_id, "safe_only": True})
                )
                assert menu["count"] >= 1
                assert "description" not in menu["restaurant"]
                dish_id = menu["dishes"][0]["id"]
                print(f"[OK] get_menu({rest_id}) -> {menu['count']} safe dishes")

                # 3. add_to_cart
                cart_after_add = _extract_data(
                    await session.call_tool("add_to_cart", {"dish_id": dish_id, "quantity": 1})
                )
                assert cart_after_add["item_count"] == 1
                print(f"[OK] add_to_cart({dish_id}, 1) -> total ₹{cart_after_add['total_amount']}")

                # 4. view_cart
                cart = _extract_data(await session.call_tool("view_cart", {}))
                assert cart["item_count"] == 1
                print(f"[OK] view_cart -> item_count={cart['item_count']}")

                # 5. preview_order
                pv = _extract_data(await session.call_tool("preview_order", {}))
                cid = pv["confirmation_id"]
                assert cid
                print(f"[OK] preview_order -> confirmation_id issued (₹{pv['total_amount']})")

                # 6. place_order
                order = _extract_data(
                    await session.call_tool(
                        "place_order",
                        {
                            "confirmation_id": cid,
                            "confirm_high_value": pv["requires_high_value_confirm"],
                        },
                    )
                )
                oid = order["order_id"]
                assert order["status"] == "PLACED"
                print(f"[OK] place_order -> status={order['status']}")

                # 7. track_order
                tracked = _extract_data(await session.call_tool("track_order", {"order_id": oid}))
                assert tracked["status"] == "PLACED"
                print(f"[OK] track_order -> status={tracked['status']}")

                # 8. cancel_order (keeps test order cleanly cancelled)
                cancelled = _extract_data(await session.call_tool("cancel_order", {"order_id": oid}))
                assert cancelled["status"] == "CANCELLED"
                print(f"[OK] cancel_order -> status={cancelled['status']}")

    print("\nALL LIVE CHECKS PASSED!")


def main() -> None:
    if len(sys.argv) != 2:
        print("Usage: python scripts/verify_live.py <https://deployed-base-url>")
        sys.exit(2)
    asyncio.run(verify(sys.argv[1]))


if __name__ == "__main__":
    main()
