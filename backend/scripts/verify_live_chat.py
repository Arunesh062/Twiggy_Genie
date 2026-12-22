"""Automated live chat + CORS + diagnostics + full-order smoke test.

Usage:
    uv run --directory backend python scripts/verify_live_chat.py
    uv run --directory backend python scripts/verify_live_chat.py https://twiggy-genie-api-vueu.onrender.com
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

import httpx2

DEFAULT_BASE = "https://twiggy-genie-api-vueu.onrender.com"
DEFAULT_ORIGIN = "https://twiggy-genie-omega-nine.vercel.app"


def _stream_turn(
    base_url: str,
    token: str,
    message: str,
    *,
    conversation_id: str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    headers: dict[str, str] = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    if origin:
        headers["Origin"] = origin

    body: dict[str, Any] = {"message": message}
    if conversation_id:
        body["conversation_id"] = conversation_id

    t0 = time.perf_counter()
    ttfb: float | None = None
    resp_headers: dict[str, str] = {}
    events: list[dict[str, Any]] = []
    cur_event = "message"
    data_lines: list[str] = []

    def _flush() -> None:
        nonlocal cur_event, data_lines
        if data_lines:
            raw = "\n".join(data_lines)
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = {"raw": raw}
            events.append({"event": cur_event, "data": parsed})
            cur_event = "message"
            data_lines = []

    with httpx2.stream(
        "POST",
        f"{base_url}/api/chat/stream",
        headers=headers,
        json=body,
        timeout=httpx2.Timeout(90.0, read=90.0),
    ) as r:
        ttfb = time.perf_counter() - t0
        resp_headers = {k.lower(): v for k, v in r.headers.items()}
        status = r.status_code
        for line in r.iter_lines():
            if line == "":
                _flush()
            elif line.startswith("event:"):
                cur_event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        _flush()

    total_s = time.perf_counter() - t0
    text_out = "".join(e["data"].get("delta", "") for e in events if e["event"] == "text").strip()
    errors = [e["data"] for e in events if e["event"] == "error"]
    conv_id = next((e["data"].get("conversation_id") for e in events if e["event"] == "meta"), conversation_id)
    has_done = any(e["event"] == "done" for e in events)
    tools = [e["data"] for e in events if e["event"] == "tool_call"]
    tool_results = [e["data"] for e in events if e["event"] == "tool_result"]
    return {
        "status": status,
        "ttfb_s": round(ttfb, 2),
        "total_s": round(total_s, 2),
        "headers": resp_headers,
        "events": events,
        "event_names": [e["event"] for e in events],
        "conversation_id": conv_id,
        "text": text_out,
        "errors": errors,
        "has_done": has_done,
        "tools": tools,
        "tool_results": tool_results,
    }


def _report(name: str, ok: bool, detail: str) -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    return ok


def main() -> None:
    base_url = (sys.argv[1] if len(sys.argv) > 1 else DEFAULT_BASE).rstrip("/")
    origin = (sys.argv[2] if len(sys.argv) > 2 else DEFAULT_ORIGIN).rstrip("/")
    print(f"Live chat smoke test -> {base_url} (origin={origin})\n")
    all_ok = True

    # Step 1: Safe diagnostics
    r_diag = httpx2.get(f"{base_url}/api/diagnostics", timeout=60.0)
    ok_diag = r_diag.status_code == 200
    diag = r_diag.json() if ok_diag else {"text": r_diag.text[:200]}
    all_ok &= _report(
        "diagnostics",
        ok_diag
        and bool(diag.get("llm_api_key_configured"))
        and bool(diag.get("database_connected")),
        json.dumps(diag),
    )

    # Step 2: OPTIONS preflight CORS
    r_opt = httpx2.options(
        f"{base_url}/api/chat/stream",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,authorization",
        },
        timeout=30.0,
    )
    allow_origin = r_opt.headers.get("access-control-allow-origin", "")
    all_ok &= _report(
        "cors_preflight",
        r_opt.status_code == 200 and allow_origin == origin,
        f"status={r_opt.status_code} allow-origin={allow_origin!r}",
    )

    # Step 3: Prawn curry without Origin (shellfish allergy)
    tok_prawn = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "nonveg", "allergens": ["shellfish"], "city": "Chennai", "budget": 500},
        timeout=30.0,
    ).json()["token"]
    res3 = _stream_turn(base_url, tok_prawn, "I want prawn curry")
    cc = res3["headers"].get("cache-control", "")
    xab = res3["headers"].get("x-accel-buffering", "")
    # Render/Cloudflare consumes/strips X-Accel-Buffering at the edge, so log it
    # for visibility without failing when streaming + Cache-Control: no-transform work.
    all_ok &= _report(
        "stream_no_origin",
        res3["status"] == 200
        and res3["has_done"]
        and not res3["errors"]
        and len(res3["text"]) > 0
        and "no-transform" in cc,
        f"status={res3['status']} TTFB={res3['ttfb_s']}s total={res3['total_s']}s "
        f"events={res3['event_names']} cc={cc!r} xab={xab!r} errors={res3['errors']} "
        f"reply={res3['text'][:120]!r}",
    )

    # Step 4: Same with Vercel Origin
    res4 = _stream_turn(base_url, tok_prawn, "I want prawn curry", origin=origin)
    acao = res4["headers"].get("access-control-allow-origin", "")
    all_ok &= _report(
        "stream_with_origin",
        res4["status"] == 200
        and acao == origin
        and res4["has_done"]
        and not res4["errors"]
        and len(res4["text"]) > 0,
        f"status={res4['status']} acao={acao!r} TTFB={res4['ttfb_s']}s total={res4['total_s']}s "
        f"events={res4['event_names']} errors={res4['errors']}",
    )

    # Step 5: Full order conversation (spicy veg -> make it two -> preview -> yes -> track_order)
    tok_veg = httpx2.post(
        f"{base_url}/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 1000},
        timeout=30.0,
    ).json()["token"]
    h_veg = {"Authorization": f"Bearer {tok_veg}"}

    t1 = _stream_turn(
        base_url,
        tok_veg,
        "veg, no peanuts, spicy under 300, arrives within 30 minutes. Add one to my cart.",
        origin=origin,
    )
    conv_id = t1["conversation_id"]
    cart1 = httpx2.get(f"{base_url}/api/cart", headers=h_veg, timeout=30.0).json()
    all_ok &= _report(
        "order_step_1_add_spicy_veg",
        t1["status"] == 200 and not t1["errors"] and cart1.get("item_count", 0) >= 1,
        f"TTFB={t1['ttfb_s']}s total={t1['total_s']}s cart_count={cart1.get('item_count')} "
        f"cart_total=₹{cart1.get('total_amount')} errors={t1['errors']}",
    )

    t2 = _stream_turn(base_url, tok_veg, "make it two", conversation_id=conv_id, origin=origin)
    cart2 = httpx2.get(f"{base_url}/api/cart", headers=h_veg, timeout=30.0).json()
    all_ok &= _report(
        "order_step_2_make_it_two",
        t2["status"] == 200 and not t2["errors"] and cart2.get("item_count", 0) == 2,
        f"cart_count={cart2.get('item_count')} cart_total=₹{cart2.get('total_amount')} "
        f"reply={t2['text'][:100]!r}",
    )

    t3 = _stream_turn(base_url, tok_veg, "preview my order", conversation_id=conv_id, origin=origin)
    has_preview = any(e["event"] == "preview" for e in t3["events"])
    all_ok &= _report(
        "order_step_3_preview",
        t3["status"] == 200 and not t3["errors"] and has_preview,
        f"has_preview={has_preview} total={t3['total_s']}s errors={t3['errors']}",
    )

    t4 = _stream_turn(base_url, tok_veg, "yes", conversation_id=conv_id, origin=origin)
    placed_res = next(
        (tr for tr in t4["tool_results"] if tr.get("name") == "place_order" and not tr.get("is_error")),
        None,
    )
    order_id = placed_res["data"].get("order_id") if placed_res else None
    all_ok &= _report(
        "order_step_4_confirm_place",
        t4["status"] == 200 and not t4["errors"] and order_id is not None,
        f"order_id={order_id} status={placed_res['data'].get('status') if placed_res else None} errors={t4['errors']}",
    )

    if order_id:
        t5 = _stream_turn(
            base_url, tok_veg, f"track my order {order_id}", conversation_id=conv_id, origin=origin
        )
        tracked_res = next(
            (tr for tr in t5["tool_results"] if tr.get("name") == "track_order" and not tr.get("is_error")),
            None,
        )
        all_ok &= _report(
            "order_step_5_track_order",
            t5["status"] == 200 and not t5["errors"] and tracked_res is not None,
            f"status={tracked_res['data'].get('status') if tracked_res else None} errors={t5['errors']}",
        )
        # Cleanly cancel synthetic smoke-test order.
        httpx2.post(f"{base_url}/api/orders/{order_id}/cancel", headers=h_veg, timeout=30.0)
    else:
        all_ok &= _report("order_step_5_track_order", False, "skipped (no order_id from step 4)")

    print("\n" + ("ALL LIVE CHAT CHECKS PASSED!" if all_ok else "SOME LIVE CHAT CHECKS FAILED!"))
    if not all_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
