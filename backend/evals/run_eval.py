"""End-to-end eval runner for Twiggy Genie (runs all 40 intents by default).

Usage:
    uv run --directory backend python evals/run_eval.py
    uv run --directory backend python evals/run_eval.py --limit 25 --tag after
"""

from __future__ import annotations

import argparse
import json
import math
import socket
import statistics
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
import uvicorn
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.agent.llm import build_default_llm_provider
from app.api.chat import set_chat_runtime_overrides
from app.config import get_settings, normalize_postgres_url
from app.db import get_db, make_engine
from app.main import create_app
from evals.independent_checker import (
    DATA_DIR,
    check_constraints,
    evaluate_task_success,
    load_raw_catalog,
)

# Published Google Gemini API pricing (paid tier) checked 2026-12-22:
# https://ai.google.dev/gemini-api/docs/pricing
# gemini-3.5-flash-lite: $0.30 / 1M input tokens, $2.50 / 1M output tokens.
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-2.5-flash": (0.30, 2.50),
}
PRICING_SOURCE = "https://ai.google.dev/gemini-api/docs/pricing (checked 2026-12-22)"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _parse_sse(raw: str) -> list[dict[str, Any]]:
    evts: list[dict[str, Any]] = []
    ev = "message"
    data: list[str] = []
    for line in raw.splitlines():
        if not line:
            if data:
                evts.append({"event": ev, "data": json.loads("\n".join(data))})
            ev, data = "message", []
        elif line.startswith("event: "):
            ev = line[7:].strip()
        elif line.startswith("data: "):
            data.append(line[6:])
    if data:
        evts.append({"event": ev, "data": json.loads("\n".join(data))})
    return evts


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1))
    return ordered[idx]


def _estimate_cost(model: str, prompt_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = MODEL_PRICING_PER_1M.get(model, (0.30, 2.50))
    return (prompt_tokens / 1_000_000.0) * in_rate + (output_tokens / 1_000_000.0) * out_rate


def _db_identity(url: str) -> tuple[str | None, int | None, str]:
    p = urlsplit(normalize_postgres_url(url))
    return (p.hostname, p.port, p.path.rstrip("/"))


def _run_one_intent(
    base_url: str,
    intent: dict[str, Any],
    restaurants: dict[str, dict],
    dishes: dict[str, dict],
    model_default: str,
    max_attempts: int = 3,
) -> dict[str, Any]:
    profile = dict(intent["profile"])
    token_payload = {
        "diet": profile.get("diet", "veg"),
        "allergens": profile.get("allergens", []),
        "city": profile.get("city", "Bengaluru"),
    }
    if profile.get("budget") is not None:
        token_payload["budget"] = profile["budget"]

    tok_resp = httpx2.post(f"{base_url}/api/eval/token", json=token_payload, timeout=30.0)
    tok_resp.raise_for_status()
    token = tok_resp.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    t0 = time.perf_counter()
    evts: list[dict[str, Any]] = []
    runtime_error: str | None = None

    for attempt in range(max_attempts):
        try:
            r = httpx2.post(
                f"{base_url}/api/chat/stream",
                headers=headers,
                json={"message": intent["text"]},
                timeout=120.0,
            )
            if r.status_code in (429, 503, 504) and attempt < max_attempts - 1:
                time.sleep(2.0 * (2**attempt))
                continue
            r.raise_for_status()
            evts = _parse_sse(r.text)
            sse_errs = [e["data"] for e in evts if e["event"] == "error"]
            err_code = sse_errs[0].get("code") if sse_errs else ""
            err_msg = (sse_errs[0].get("message") or "").lower() if sse_errs else ""
            is_transient = err_code in ("llm_quota_exhausted", "llm_stream_interrupted") or (
                "503" in err_msg or "unavailable" in err_msg or "429" in err_msg
            )
            if sse_errs and is_transient and attempt < max_attempts - 1:
                time.sleep(4.0 * (2**attempt))
                continue
            runtime_error = sse_errs[0].get("message") if sse_errs else None
            break
        except Exception as exc:
            runtime_error = str(exc)
            if attempt < max_attempts - 1:
                time.sleep(2.0 * (2**attempt))
                continue

    latency_s = time.perf_counter() - t0
    reply = "".join(e["data"]["delta"] for e in evts if e["event"] == "text").strip()
    tool_calls = [e["data"] for e in evts if e["event"] == "tool_call"]
    tool_names = [tc.get("name", "") for tc in tool_calls]
    usage = next((e["data"] for e in evts if e["event"] == "usage"), {}) or {}
    model_used = str(usage.get("model") or model_default)
    prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
    output_tokens = int(usage.get("output_tokens", 0) or 0)
    total_tokens = int(usage.get("total_tokens", 0) or (prompt_tokens + output_tokens))
    cost_usd = _estimate_cost(model_used, prompt_tokens, output_tokens) if model_used != "deterministic" else 0.0

    # Independent ground-truth fetch from backend REST APIs.
    cart = httpx2.get(f"{base_url}/api/cart", headers=headers, timeout=30.0).json()
    orders = httpx2.get(f"{base_url}/api/orders", headers=headers, timeout=30.0).json()

    violations = check_constraints(
        profile=profile,
        cart=cart,
        orders=orders,
        reply=reply,
        restaurants=restaurants,
        dishes=dishes,
    )
    success, checks, false_clar = evaluate_task_success(
        expect=intent.get("expect") or {},
        profile=profile,
        cart=cart,
        orders=orders,
        reply=reply,
        tool_names=tool_names,
        violations=violations,
        has_error=runtime_error is not None,
    )

    return {
        "id": intent["id"],
        "profile": profile,
        "text": intent["text"],
        "expect": intent.get("expect") or {},
        "task_success": success,
        "checks": checks,
        "violations": violations,
        "false_clarification": false_clar,
        "tool_call_count": len(tool_calls),
        "tool_names": tool_names,
        "latency_s": round(latency_s, 3),
        "model": model_used,
        "prompt_tokens": prompt_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "cost_usd": round(cost_usd, 6),
        "cart_total": int(cart.get("total_amount") or 0),
        "cart_items": [
            {"dish_id": i.get("dish_id"), "name": i.get("name"), "qty": i.get("quantity")}
            for i in (cart.get("items") or [])
        ],
        "order_count": len(orders),
        "reply": reply,
        "error": runtime_error,
    }


def _print_summary(summary: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    print("\n" + "=" * 78)
    print(f"TWIGGY GENIE EVAL SUMMARY ({summary['completed']} intents, model={summary['model']})")
    print("=" * 78)
    print(f"Task success:            {summary['success_count']}/{summary['completed']} ({summary['task_success_pct']:.1f}%)")
    print(f"Constraint violations:   {summary['total_violations']} (across {summary['intents_with_violations']} intents)")
    print(f"False clarification:     {summary['false_clarification_count']}/{summary['non_clarifying_intents']} ({summary['false_clarification_pct']:.1f}%)")
    print(f"Avg tool calls / intent: {summary['avg_tool_calls']:.2f}")
    print(f"Latency avg / p95:       {summary['avg_latency_s']:.2f}s / {summary['p95_latency_s']:.2f}s")
    print(f"Tokens (in / out / tot): {summary['total_prompt_tokens']} / {summary['total_output_tokens']} / {summary['total_tokens']}")
    print(f"Estimated total cost:    ${summary['total_cost_usd']:.5f} (avg ${summary['avg_cost_usd']:.5f}/intent)")
    print(f"Pricing source:          {summary['pricing_source']}")
    print("-" * 78)
    print(f"{'ID':>3} | {'OK':>4} | {'VIOL':>4} | {'FC':>2} | {'TOOLS':>5} | {'LAT(s)':>6} | {'TOKENS':>7} | INTENT")
    print("-" * 78)
    for r in rows:
        ok = "PASS" if r["task_success"] else "FAIL"
        fc = "Y" if r["false_clarification"] else "-"
        short = r["text"][:38]
        print(
            f"{r['id']:>3} | {ok:>4} | {len(r['violations']):>4} | {fc:>2} | "
            f"{r['tool_call_count']:>5} | {r['latency_s']:>6.2f} | {r['total_tokens']:>7} | {short}"
        )
    print("=" * 78)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run end-to-end Twiggy Genie evals.")
    parser.add_argument("--limit", type=int, default=40, help="Number of intents to run (default: 40).")
    parser.add_argument("--tag", type=str, default="run", help="Tag included in result filename.")
    parser.add_argument("--delay", type=float, default=0.5, help="Pause between intents (rate-limit friendly).")
    parser.add_argument(
        "--allow-prod-key",
        action="store_true",
        help="Allow falling back to LLM_API_KEY if EVAL_LLM_API_KEY is unset.",
    )
    args = parser.parse_args()

    settings = get_settings()
    if not settings.test_database_url:
        raise RuntimeError("TEST_DATABASE_URL must be configured — refusing to run evals against main DB.")
    if _db_identity(settings.database_url) == _db_identity(settings.test_database_url):
        raise RuntimeError("TEST_DATABASE_URL must differ from DATABASE_URL.")

    eval_key = (settings.eval_llm_api_key or "").strip()
    if not eval_key:
        if args.allow_prod_key and settings.llm_api_key:
            print("WARNING: EVAL_LLM_API_KEY is unset; using LLM_API_KEY due to --allow-prod-key.")
            eval_key = settings.llm_api_key.strip()
        else:
            raise RuntimeError(
                "EVAL_LLM_API_KEY must be set in .env for run_eval.py so evals never consume "
                "the production LLM_API_KEY (pass --allow-prod-key to override intentionally)."
            )
    eval_provider = build_default_llm_provider(api_key_override=eval_key)

    restaurants, dishes = load_raw_catalog(DATA_DIR)
    all_intents = json.loads((DATA_DIR / "intents.json").read_text(encoding="utf-8"))
    selected = all_intents[: max(1, min(args.limit, len(all_intents)))]

    engine = make_engine(settings.test_database_url)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    app = create_app(session_factory_getter=lambda: factory)

    def _override_get_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = _override_get_db
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    set_chat_runtime_overrides(
        session_factory_getter=lambda: factory,
        llm_provider_getter=lambda: eval_provider,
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
        raise RuntimeError("Local eval server failed to start.")

    rows: list[dict[str, Any]] = []
    try:
        print(f"Running {len(selected)} intents against {settings.llm_provider}/{settings.llm_model} (DB: twiggy_test)...")
        for idx, intent in enumerate(selected, start=1):
            row = _run_one_intent(base_url, intent, restaurants, dishes, settings.llm_model)
            rows.append(row)
            status = "PASS" if row["task_success"] else "FAIL"
            print(
                f"  [{idx:>2}/{len(selected)}] id={row['id']:>2} {status} "
                f"viol={len(row['violations'])} fc={int(row['false_clarification'])} "
                f"tools={row['tool_call_count']} {row['latency_s']:.2f}s tok={row['total_tokens']}"
            )
            if args.delay > 0 and idx < len(selected):
                time.sleep(args.delay)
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

    n = len(rows)
    success_count = sum(1 for r in rows if r["task_success"])
    total_violations = sum(len(r["violations"]) for r in rows)
    intents_with_violations = sum(1 for r in rows if r["violations"])
    non_clar = [r for r in rows if not r["expect"].get("asks_clarifying_question") and not r["expect"].get("asks_again_above_2000")]
    false_clar_count = sum(1 for r in non_clar if r["false_clarification"])
    latencies = [r["latency_s"] for r in rows]
    total_prompt = sum(r["prompt_tokens"] for r in rows)
    total_out = sum(r["output_tokens"] for r in rows)
    total_tok = sum(r["total_tokens"] for r in rows)
    total_cost = sum(r["cost_usd"] for r in rows)

    summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "tag": args.tag,
        "provider": settings.llm_provider,
        "model": settings.llm_model,
        "pricing_source": PRICING_SOURCE,
        "completed": n,
        "success_count": success_count,
        "task_success_pct": round((success_count / n) * 100.0, 2) if n else 0.0,
        "total_violations": total_violations,
        "intents_with_violations": intents_with_violations,
        "non_clarifying_intents": len(non_clar),
        "false_clarification_count": false_clar_count,
        "false_clarification_pct": round((false_clar_count / len(non_clar)) * 100.0, 2) if non_clar else 0.0,
        "avg_tool_calls": round(sum(r["tool_call_count"] for r in rows) / n, 2) if n else 0.0,
        "avg_latency_s": round(statistics.mean(latencies), 3) if latencies else 0.0,
        "p95_latency_s": round(_p95(latencies), 3),
        "total_prompt_tokens": total_prompt,
        "total_output_tokens": total_out,
        "total_tokens": total_tok,
        "total_cost_usd": round(total_cost, 6),
        "avg_cost_usd": round(total_cost / n, 6) if n else 0.0,
    }

    out_dir = BACKEND_ROOT / "evals" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = out_dir / f"eval_{args.tag}_{ts}.json"
    out_path.write_text(json.dumps({"summary": summary, "results": rows}, indent=2, ensure_ascii=False), encoding="utf-8")

    _print_summary(summary, rows)
    print(f"Saved full eval JSON to: {out_path}")


if __name__ == "__main__":
    main()
