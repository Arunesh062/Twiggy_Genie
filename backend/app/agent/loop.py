"""Plain tool-calling Genie agent loop connected to /mcp via the official MCP client.

Key safety guarantees enforced in CODE (never only in prompts):
- Genie connects to /mcp with the authenticated user's own Bearer token.
- `place_order` is removed from the tool list sent to the LLM AND hard-blocked if
  the model tries to emit it anyway.
- `place_order` is executed ONLY by application code after explicit user confirmation.
- Orders strictly above ₹2,000 require a SECOND explicit confirmation before calling
  `place_order(confirm_high_value=True)`.
- Non-confirmation replies (edits, swaps, negations) cancel the pending preview.
- Tool outputs are wrapped as untrusted data before being returned to the LLM.
- Conversations and messages are strictly scoped by user_id in Postgres.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.agent.confirm import (
    is_explicit_confirmation,
    is_explicit_rejection,
    is_vague_request,
    looks_like_clarifying_question,
    parse_ambiguous_quantity_edit,
)
from app.agent.llm import (
    LLMError,
    LLMMessage,
    LLMProvider,
    ToolCallRequest,
    ToolSpec,
    build_default_llm_provider,
)
from app.agent.prompts import build_system_prompt, wrap_untrusted_tool_result
from app.config import get_settings
from app.models import Conversation, ConversationMessage, User

FORBIDDEN_MODEL_TOOLS = frozenset({"place_order"})
CART_MUTATING_TOOLS = frozenset({"add_to_cart", "place_order"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _sse_event(event: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"event": event, "data": data}


def _parse_mcp_result(result: Any) -> tuple[bool, dict[str, Any]]:
    """Parse a real MCP CallToolResult into (is_error, structured_dict)."""
    if result.is_error:
        raw = result.content[0].text if result.content else ""
        if raw.startswith("Error executing tool ") and ": " in raw:
            raw = raw.split(": ", 1)[1]
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return True, parsed
        except json.JSONDecodeError:
            pass
        return True, {"error": True, "code": "tool_error", "message": raw or "Tool failed."}

    if result.structured_content is not None:
        return False, dict(result.structured_content)

    raw = result.content[0].text if result.content else "{}"
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return False, parsed
    except json.JSONDecodeError:
        pass
    return False, {"raw": raw}


def _format_preview_summary(preview: dict[str, Any]) -> str:
    """Deterministic user-facing cart preview summary generated in code."""
    lines = [
        f"Here's your order preview from **{preview.get('restaurant_name', '')}**:"
    ]
    for item in preview.get("items") or []:
        lines.append(
            f"- {item['quantity']}× {item['name']} — ₹{item['line_total']}"
        )
    total = preview.get("total_amount", 0)
    eta = preview.get("eta_minutes")
    addr = preview.get("delivery_address") or "your saved address"
    lines.append(f"**Total:** ₹{total} (Delivery ₹0, GST ₹0)")
    if eta is not None:
        lines.append(f"**Estimated delivery:** {eta} min to {addr}")
    if preview.get("exceeds_budget"):
        lines.append(
            f"**Budget warning:** This exceeds your default budget of ₹{preview.get('budget')}."
        )
    if preview.get("requires_high_value_confirm"):
        lines.append(
            f"**High-value order:** Total is above ₹2,000, so I'll ask you to confirm **twice**."
        )
    lines.append("Reply **yes** to confirm this order, or tell me what you'd like to change.")
    return "\n".join(lines)


def _clear_pending_preview(conv: Conversation) -> None:
    conv.pending_confirmation_id = None
    conv.pending_total_amount = None
    conv.pending_requires_high_value = False
    conv.pending_high_value_confirmed = False
    conv.pending_preview_json = None


def _get_or_create_conversation(
    session: Session,
    user: User,
    conversation_id: str | None,
    first_message: str,
) -> Conversation:
    if conversation_id:
        try:
            cid = uuid.UUID(conversation_id)
        except ValueError as exc:
            raise ValueError("conversation_id must be a valid UUID.") from exc
        conv = session.scalar(
            select(Conversation).where(
                Conversation.id == cid,
                Conversation.user_id == user.id,
            )
        )
        if conv is None:
            raise LookupError("Conversation not found for this user.")
        return conv

    title = first_message.strip()[:80] or "New order"
    conv = Conversation(user_id=user.id, title=title)
    session.add(conv)
    session.commit()
    session.refresh(conv)
    return conv


def _load_history_messages(session: Session, user_id: uuid.UUID, conv_id: uuid.UUID) -> list[LLMMessage]:
    """Load persisted conversation turns into provider-neutral LLMMessage list.

    Note: Cross-turn tool results are folded into compact untrusted-data context
    notes so Gemini/OpenAI never receive orphaned FunctionResponse parts or lose
    thought signatures across turns, while keeping dish/restaurant IDs in context.
    """
    rows = list(
        session.scalars(
            select(ConversationMessage)
            .where(
                ConversationMessage.conversation_id == conv_id,
                ConversationMessage.user_id == user_id,
            )
            .order_by(ConversationMessage.created_at.asc())
        ).all()
    )
    messages: list[LLMMessage] = []
    pending_tool_notes: list[str] = []
    for row in rows[-12:]:
        if row.role == "user":
            if pending_tool_notes:
                notes = "\n".join(pending_tool_notes[-2:])
                messages.append(
                    LLMMessage(
                        role="assistant",
                        content=f"Previous tool observations:\n{notes}",
                    )
                )
                pending_tool_notes.clear()
            messages.append(LLMMessage(role="user", content=row.content or ""))
        elif row.role == "tool":
            if row.tool_name and row.tool_result is not None:
                # Keep compact untrusted summary (IDs, names, prices, spice, safety flags).
                pending_tool_notes.append(
                    wrap_untrusted_tool_result(row.tool_name, row.tool_result)
                )
        elif row.role == "assistant":
            text = (row.content or "").strip()
            if pending_tool_notes:
                notes = "\n".join(pending_tool_notes[-2:])
                pending_tool_notes.clear()
                if text:
                    messages.append(LLMMessage(role="assistant", content=f"{text}\n{notes}"))
                else:
                    messages.append(LLMMessage(role="assistant", content=notes))
            elif text:
                messages.append(LLMMessage(role="assistant", content=text))
    if pending_tool_notes:
        messages.append(
            LLMMessage(role="assistant", content="\n".join(pending_tool_notes[-2:]))
        )
    return messages


def _persist_message(
    session: Session,
    *,
    conv: Conversation,
    user_id: uuid.UUID,
    role: str,
    content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    tool_name: str | None = None,
    tool_result: dict[str, Any] | None = None,
    prompt_tokens: int = 0,
    output_tokens: int = 0,
    total_tokens: int = 0,
    model: str | None = None,
) -> None:
    session.add(
        ConversationMessage(
            conversation_id=conv.id,
            user_id=user_id,
            role=role,
            content=content,
            tool_calls=tool_calls,
            tool_name=tool_name,
            tool_result=tool_result,
            prompt_tokens=prompt_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            model=model,
        )
    )
    conv.updated_at = _utcnow()
    session.add(conv)
    session.commit()


def _resolve_mcp_url(explicit_url: str | None) -> str:
    if explicit_url:
        return explicit_url
    settings = get_settings()
    if settings.mcp_internal_url:
        return settings.mcp_internal_url
    return f"http://127.0.0.1:{settings.port}/mcp"


async def run_agent_turn(
    *,
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    bearer_token: str,
    message: str,
    conversation_id: str | None = None,
    mcp_url: str | None = None,
    llm_provider: LLMProvider | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Execute one Genie turn and yield structured SSE event dicts."""
    user_text = (message or "").strip()
    if not user_text:
        yield _sse_event("error", {"code": "empty_message", "message": "Message cannot be empty."})
        return

    settings = get_settings()
    target_mcp_url = _resolve_mcp_url(mcp_url)

    with session_factory() as db:
        user = db.get(User, user_id)
        if user is None:
            yield _sse_event("error", {"code": "unauthorized", "message": "User not found."})
            return
        try:
            conv = _get_or_create_conversation(db, user, conversation_id, user_text)
        except ValueError as exc:
            yield _sse_event("error", {"code": "invalid_conversation_id", "message": str(exc)})
            return
        except LookupError as exc:
            yield _sse_event("error", {"code": "conversation_not_found", "message": str(exc)})
            return

        conv_id = conv.id
        pending_cid = str(conv.pending_confirmation_id) if conv.pending_confirmation_id else None
        pending_total = conv.pending_total_amount
        pending_hv = conv.pending_requires_high_value
        pending_hv_confirmed = conv.pending_high_value_confirmed
        asked_clarifying_last = conv.asked_clarifying_last_turn

        _persist_message(db, conv=conv, user_id=user.id, role="user", content=user_text)

    yield _sse_event("meta", {"conversation_id": str(conv_id)})

    # Open real MCP client connection with the logged-in user's own Bearer token.
    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {bearer_token}"},
        timeout=httpx2.Timeout(30.0, read=120.0),
    ) as http_client:
        async with streamable_http_client(target_mcp_url, http_client=http_client) as (
            read_s,
            write_s,
        ):
            async with ClientSession(read_s, write_s) as mcp_session:
                await mcp_session.initialize()

                # --- APPLICATION-CODE CONFIRMATION GATE (LLM never places orders!) ---
                if pending_cid is not None:
                    if is_explicit_confirmation(user_text):
                        if pending_hv and not pending_hv_confirmed:
                            # First "yes" for >₹2,000 order: require a SECOND explicit confirmation!
                            with session_factory() as db:
                                conv = db.get(Conversation, conv_id)
                                assert conv is not None
                                conv.pending_high_value_confirmed = True
                                reply = (
                                    f"Just to double-check: your order total is **₹{pending_total}**, "
                                    "which is above ₹2,000. Reply **yes** again to confirm placing "
                                    "this high-value order, or tell me what to change."
                                )
                                _persist_message(
                                    db, conv=conv, user_id=user_id, role="assistant", content=reply
                                )
                                preview_data = conv.pending_preview_json or {}
                            yield _sse_event(
                                "preview",
                                {
                                    "preview": preview_data,
                                    "stage": "awaiting_high_value_confirm",
                                },
                            )
                            yield _sse_event("text", {"delta": reply})
                            yield _sse_event(
                                "done",
                                {"conversation_id": str(conv_id), "has_pending_preview": True},
                            )
                            return

                        # Execute place_order in APPLICATION CODE via MCP!
                        call_args = {
                            "confirmation_id": pending_cid,
                            "confirm_high_value": bool(pending_hv and pending_hv_confirmed),
                        }
                        call_id = f"app_place_{uuid.uuid4().hex[:8]}"
                        yield _sse_event(
                            "tool_call",
                            {"id": call_id, "name": "place_order", "args": call_args},
                        )
                        mcp_res = await mcp_session.call_tool("place_order", call_args)
                        is_err, data = _parse_mcp_result(mcp_res)
                        yield _sse_event(
                            "tool_result",
                            {
                                "id": call_id,
                                "name": "place_order",
                                "is_error": is_err,
                                "data": data,
                            },
                        )

                        # Refresh live cart via MCP.
                        cart_res = await mcp_session.call_tool("view_cart", {})
                        cart_err, cart_data = _parse_mcp_result(cart_res)
                        if not cart_err:
                            yield _sse_event("cart", cart_data)

                        with session_factory() as db:
                            conv = db.get(Conversation, conv_id)
                            assert conv is not None
                            _clear_pending_preview(conv)
                            conv.asked_clarifying_last_turn = False
                            _persist_message(
                                db,
                                conv=conv,
                                user_id=user_id,
                                role="tool",
                                tool_name="place_order",
                                tool_result=data,
                            )
                            if is_err:
                                reply = (
                                    f"I couldn't place your order: {data.get('message', 'Unknown error.')} "
                                    "Please tell me how you'd like to proceed."
                                )
                            else:
                                reply = (
                                    f"Order confirmed! Your order from **{data.get('restaurant_name', '')}** "
                                    f"is **{data.get('status')}**.\n"
                                    f"- Order ID: `{data.get('order_id')}`\n"
                                    f"- Total: ₹{data.get('total_amount')}\n"
                                    f"- Estimated delivery: {data.get('eta_minutes')} min"
                                )
                            _persist_message(
                                db, conv=conv, user_id=user_id, role="assistant", content=reply
                            )

                        yield _sse_event("text", {"delta": reply})
                        yield _sse_event(
                            "done",
                            {"conversation_id": str(conv_id), "has_pending_preview": False},
                        )
                        return

                    # Non-confirmation (edit/swap/rejection): cancel the pending preview!
                    with session_factory() as db:
                        conv = db.get(Conversation, conv_id)
                        assert conv is not None
                        _clear_pending_preview(conv)
                        db.add(conv)
                        db.commit()

                    if is_explicit_rejection(user_text):
                        reply = (
                            "No problem — I cancelled that order preview. "
                            "Your items are still in the cart if you'd like to make changes."
                        )
                        with session_factory() as db:
                            conv = db.get(Conversation, conv_id)
                            assert conv is not None
                            conv.asked_clarifying_last_turn = False
                            _persist_message(
                                db, conv=conv, user_id=user_id, role="assistant", content=reply
                            )
                        yield _sse_event("text", {"delta": reply})
                        yield _sse_event(
                            "done",
                            {"conversation_id": str(conv_id), "has_pending_preview": False},
                        )
                        return

                # --- DETERMINISTIC VAGUE-REQUEST GATE (no cart-mutating tool calls!) ---
                if is_vague_request(user_text) and not asked_clarifying_last:
                    reply = (
                        "What cuisine, dish, or spice level are you in the mood for? "
                        "(I'll keep your diet, allergy, city, and budget preferences in mind.)"
                    )
                    with session_factory() as db:
                        conv = db.get(Conversation, conv_id)
                        assert conv is not None
                        conv.asked_clarifying_last_turn = True
                        _persist_message(
                            db, conv=conv, user_id=user_id, role="assistant", content=reply
                        )
                    yield _sse_event("text", {"delta": reply})
                    yield _sse_event(
                        "usage",
                        {
                            "provider": "policy",
                            "model": "deterministic",
                            "prompt_tokens": 0,
                            "output_tokens": 0,
                            "total_tokens": 0,
                            "tool_calls": 0,
                        },
                    )
                    yield _sse_event(
                        "done",
                        {"conversation_id": str(conv_id), "has_pending_preview": False},
                    )
                    return

                # --- DETERMINISTIC QUANTITY-ONLY EDIT GATE ("make it two") ---
                qty_edit = parse_ambiguous_quantity_edit(user_text)
                if qty_edit is not None:
                    cid_view = f"app_view_{uuid.uuid4().hex[:8]}"
                    yield _sse_event("tool_call", {"id": cid_view, "name": "view_cart", "args": {}})
                    cart_res = await mcp_session.call_tool("view_cart", {})
                    cart_err, cart_data = _parse_mcp_result(cart_res)
                    yield _sse_event(
                        "tool_result",
                        {"id": cid_view, "name": "view_cart", "is_error": cart_err, "data": cart_data},
                    )
                    items = cart_data.get("items") or [] if not cart_err else []
                    if len(items) == 0:
                        reply = "Your cart is currently empty — which dish would you like to add?"
                        asked = True
                    elif len(items) > 1:
                        names = ", ".join(f"**{i['name']}** (currently {i['quantity']})" for i in items)
                        reply = f"You have multiple items in your cart ({names}). Which one should I update to {qty_edit}?"
                        asked = True
                    else:
                        target_item = items[0]
                        cid_add = f"app_add_{uuid.uuid4().hex[:8]}"
                        add_args = {"dish_id": target_item["dish_id"], "quantity": qty_edit}
                        yield _sse_event(
                            "tool_call", {"id": cid_add, "name": "add_to_cart", "args": add_args}
                        )
                        add_res = await mcp_session.call_tool("add_to_cart", add_args)
                        add_err, add_data = _parse_mcp_result(add_res)
                        yield _sse_event(
                            "tool_result",
                            {
                                "id": cid_add,
                                "name": "add_to_cart",
                                "is_error": add_err,
                                "data": add_data,
                            },
                        )
                        if not add_err:
                            yield _sse_event("cart", add_data)
                            with session_factory() as db:
                                conv = db.get(Conversation, conv_id)
                                assert conv is not None
                                _clear_pending_preview(conv)
                                _persist_message(
                                    db,
                                    conv=conv,
                                    user_id=user_id,
                                    role="tool",
                                    tool_name="add_to_cart",
                                    tool_result=add_data,
                                )
                            warns = " ".join(add_data.get("warnings") or [])
                            if qty_edit == 0:
                                reply = f"Removed **{target_item['name']}** from your cart."
                            else:
                                reply = (
                                    f"Updated **{target_item['name']}** to **{qty_edit}** "
                                    f"(total: ₹{add_data.get('total_amount')})."
                                )
                            if warns:
                                reply += f" {warns}"
                            reply += " Would you like to preview your order?"
                        else:
                            reply = f"Couldn't update your cart: {add_data.get('message', 'Unknown error.')}"
                        asked = False

                    with session_factory() as db:
                        conv = db.get(Conversation, conv_id)
                        assert conv is not None
                        conv.asked_clarifying_last_turn = asked
                        _persist_message(
                            db, conv=conv, user_id=user_id, role="assistant", content=reply
                        )
                    yield _sse_event("text", {"delta": reply})
                    yield _sse_event(
                        "usage",
                        {
                            "provider": "policy",
                            "model": "deterministic",
                            "prompt_tokens": 0,
                            "output_tokens": 0,
                            "total_tokens": 0,
                            "tool_calls": 1 if len(items) != 1 else 2,
                        },
                    )
                    yield _sse_event(
                        "done",
                        {"conversation_id": str(conv_id), "has_pending_preview": False},
                    )
                    return

                # --- DISCOVER MCP TOOLS & EXCLUDE place_order FROM MODEL ---
                listed = await mcp_session.list_tools()
                model_tools = [
                    ToolSpec(
                        name=t.name,
                        description=t.description or "",
                        input_schema=dict(t.input_schema or {"type": "object", "properties": {}}),
                    )
                    for t in listed.tools
                    if t.name not in FORBIDDEN_MODEL_TOOLS
                ]

                try:
                    provider = llm_provider or build_default_llm_provider()
                except LLMError as exc:
                    yield _sse_event("error", {"code": exc.code, "message": exc.message})
                    return

                with session_factory() as db:
                    user = db.get(User, user_id)
                    assert user is not None
                    system_prompt = build_system_prompt(
                        user, asked_clarifying_last_turn=asked_clarifying_last
                    )
                    messages = _load_history_messages(db, user_id, conv_id)

                total_prompt_tokens = 0
                total_output_tokens = 0
                total_tokens = 0
                total_tool_calls = 0
                assistant_full_text = ""
                preview_saved = False

                for _step in range(settings.agent_max_steps):
                    step_text = ""
                    step_tool_calls: list[ToolCallRequest] = []
                    step_raw_content = None

                    try:
                        async for evt in provider.stream_chat(
                            system_prompt=system_prompt,
                            messages=messages,
                            tools=model_tools,
                        ):
                            if evt.kind == "text" and evt.text_delta:
                                step_text += evt.text_delta
                                yield _sse_event("text", {"delta": evt.text_delta})
                            elif evt.kind == "done":
                                step_tool_calls = evt.tool_calls
                                step_raw_content = evt.raw_model_content
                                total_prompt_tokens += evt.usage.prompt_tokens
                                total_output_tokens += evt.usage.output_tokens
                                total_tokens += evt.usage.total_tokens
                    except LLMError as exc:
                        yield _sse_event("error", {"code": exc.code, "message": exc.message})
                        return

                    if step_text:
                        assistant_full_text += step_text

                    # No tool calls -> turn is complete.
                    if not step_tool_calls:
                        with session_factory() as db:
                            conv = db.get(Conversation, conv_id)
                            assert conv is not None
                            conv.asked_clarifying_last_turn = (
                                False if preview_saved else looks_like_clarifying_question(step_text)
                            )
                            _persist_message(
                                db,
                                conv=conv,
                                user_id=user_id,
                                role="assistant",
                                content=step_text,
                                prompt_tokens=total_prompt_tokens,
                                output_tokens=total_output_tokens,
                                total_tokens=total_tokens,
                                model=provider.model_name,
                            )
                        break

                    # Record assistant turn with tool calls in conversation loop + DB.
                    messages.append(
                        LLMMessage(
                            role="assistant",
                            content=step_text or None,
                            tool_calls=step_tool_calls,
                            raw_model_content=step_raw_content,
                        )
                    )
                    with session_factory() as db:
                        conv = db.get(Conversation, conv_id)
                        assert conv is not None
                        _persist_message(
                            db,
                            conv=conv,
                            user_id=user_id,
                            role="assistant",
                            content=step_text or None,
                            tool_calls=[
                                {"id": tc.id, "name": tc.name, "args": tc.args}
                                for tc in step_tool_calls
                            ],
                            prompt_tokens=total_prompt_tokens,
                            output_tokens=total_output_tokens,
                            total_tokens=total_tokens,
                            model=provider.model_name,
                        )

                    for tc in step_tool_calls:
                        total_tool_calls += 1
                        yield _sse_event(
                            "tool_call",
                            {"id": tc.id, "name": tc.name, "args": tc.args},
                        )

                        # HARD BLOCK: even if a model hallucinates or is tricked into emitting
                        # place_order, application code REFUSES to call it on MCP!
                        if tc.name in FORBIDDEN_MODEL_TOOLS:
                            err_payload = {
                                "error": True,
                                "code": "model_cannot_place_order",
                                "message": (
                                    "The assistant is not allowed to call place_order directly. "
                                    "Call preview_order instead and wait for the user's explicit 'yes'."
                                ),
                            }
                            yield _sse_event(
                                "tool_result",
                                {
                                    "id": tc.id,
                                    "name": tc.name,
                                    "is_error": True,
                                    "data": err_payload,
                                },
                            )
                            with session_factory() as db:
                                conv = db.get(Conversation, conv_id)
                                assert conv is not None
                                _persist_message(
                                    db,
                                    conv=conv,
                                    user_id=user_id,
                                    role="tool",
                                    tool_name=tc.name,
                                    tool_result=err_payload,
                                )
                            messages.append(
                                LLMMessage(
                                    role="tool",
                                    tool_call_id=tc.id,
                                    tool_name=tc.name,
                                    content=wrap_untrusted_tool_result(tc.name, err_payload),
                                )
                            )
                            continue

                        # Execute allowed tool through real MCP client using the user's Bearer token.
                        mcp_res = await mcp_session.call_tool(tc.name, tc.args)
                        is_err, data = _parse_mcp_result(mcp_res)
                        yield _sse_event(
                            "tool_result",
                            {
                                "id": tc.id,
                                "name": tc.name,
                                "is_error": is_err,
                                "data": data,
                            },
                        )

                        with session_factory() as db:
                            conv = db.get(Conversation, conv_id)
                            assert conv is not None
                            _persist_message(
                                db,
                                conv=conv,
                                user_id=user_id,
                                role="tool",
                                tool_name=tc.name,
                                tool_result=data,
                            )

                            # Any successful cart mutation clears any stale pending preview
                            # and pushes live cart event.
                            if tc.name in CART_MUTATING_TOOLS and not is_err:
                                _clear_pending_preview(conv)
                                preview_saved = False
                                db.add(conv)
                                db.commit()
                                yield _sse_event("cart", data)

                            # After preview_order succeeds: persist server-owned pending preview
                            # and emit structured preview event!
                            if tc.name == "preview_order" and not is_err:
                                conv.pending_confirmation_id = uuid.UUID(data["confirmation_id"])
                                conv.pending_total_amount = int(data["total_amount"])
                                conv.pending_requires_high_value = bool(
                                    data.get("requires_high_value_confirm", False)
                                )
                                conv.pending_high_value_confirmed = False
                                conv.pending_preview_json = data
                                db.add(conv)
                                db.commit()
                                preview_saved = True
                                yield _sse_event(
                                    "preview",
                                    {
                                        "preview": data,
                                        "stage": "awaiting_confirm",
                                    },
                                )

                        messages.append(
                            LLMMessage(
                                role="tool",
                                tool_call_id=tc.id,
                                tool_name=tc.name,
                                content=wrap_untrusted_tool_result(tc.name, data),
                            )
                        )

                    # If preview_order just succeeded and the model didn't emit text yet,
                    # let it summarize on the next loop OR if we hit max steps, emit deterministic preview.
                else:
                    if preview_saved:
                        with session_factory() as db:
                            conv = db.get(Conversation, conv_id)
                            assert conv is not None
                            summary = _format_preview_summary(conv.pending_preview_json or {})
                            _persist_message(
                                db,
                                conv=conv,
                                user_id=user_id,
                                role="assistant",
                                content=summary,
                                prompt_tokens=total_prompt_tokens,
                                output_tokens=total_output_tokens,
                                total_tokens=total_tokens,
                                model=provider.model_name,
                            )
                        yield _sse_event("text", {"delta": summary})
                    else:
                        # General recovery: make one final tool-less LLM call so the model
                        # summarizes everything it already gathered instead of returning a dead-end error.
                        final_text = ""
                        messages.append(
                            LLMMessage(
                                role="user",
                                content=(
                                    "You have reached the tool limit for this turn. "
                                    "Give a concise, helpful final answer based strictly on the "
                                    "tool observations above (state clearly if nothing matched and "
                                    "suggest safe alternatives from the observations)."
                                ),
                            )
                        )
                        try:
                            async for evt in provider.stream_chat(
                                system_prompt=system_prompt,
                                messages=messages,
                                tools=[],
                            ):
                                if evt.kind == "text" and evt.text_delta:
                                    final_text += evt.text_delta
                                    yield _sse_event("text", {"delta": evt.text_delta})
                                elif evt.kind == "done":
                                    total_prompt_tokens += evt.usage.prompt_tokens
                                    total_output_tokens += evt.usage.output_tokens
                                    total_tokens += evt.usage.total_tokens
                        except LLMError:
                            final_text = ""

                        if not final_text.strip():
                            fallback = (
                                "I ran into the maximum number of tool steps for this turn. "
                                "Please try rephrasing or narrowing your request."
                            )
                            final_text = fallback
                            yield _sse_event("text", {"delta": fallback})

                        with session_factory() as db:
                            conv = db.get(Conversation, conv_id)
                            assert conv is not None
                            conv.asked_clarifying_last_turn = looks_like_clarifying_question(final_text)
                            _persist_message(
                                db,
                                conv=conv,
                                user_id=user_id,
                                role="assistant",
                                content=final_text,
                                prompt_tokens=total_prompt_tokens,
                                output_tokens=total_output_tokens,
                                total_tokens=total_tokens,
                                model=provider.model_name,
                            )

                yield _sse_event(
                    "usage",
                    {
                        "provider": provider.provider_name,
                        "model": provider.model_name,
                        "prompt_tokens": total_prompt_tokens,
                        "output_tokens": total_output_tokens,
                        "total_tokens": total_tokens,
                        "tool_calls": total_tool_calls,
                    },
                )
                yield _sse_event(
                    "done",
                    {"conversation_id": str(conv_id), "has_pending_preview": preview_saved},
                )
