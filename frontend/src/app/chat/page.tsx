"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  Loader2,
  PlusCircle,
  RefreshCw,
  Send,
  Sparkles,
} from "lucide-react";
import { CartPanel } from "@/components/CartPanel";
import { ChatMarkdown } from "@/components/ChatMarkdown";
import { Navbar } from "@/components/Navbar";
import { OrderStatusStepper } from "@/components/OrderStatusStepper";
import { PreviewCard } from "@/components/PreviewCard";
import { ToolTrace } from "@/components/ToolTrace";
import {
  ApiError,
  authApi,
  chatApi,
  clearStoredToken,
  commerceApi,
  getStoredToken,
  streamChatMessage,
} from "@/lib/api";
import type {
  Cart,
  ConversationSummary,
  Order,
  OrderPreview,
  ToolTraceEntry,
  User,
} from "@/lib/types";

interface ChatMessageUI {
  id: string;
  role: "user" | "assistant";
  content: string;
  tools: ToolTraceEntry[];
  preview?: {
    data: OrderPreview;
    stage: "awaiting_confirm" | "awaiting_high_value_confirm";
  };
  order?: Order;
}

const SUGGESTIONS = [
  "Veg, no peanuts, spicy under 300, arrives within 30 minutes",
  "Get me a light Jain lunch",
  "I want prawn curry",
  "Something nice",
];

export default function ChatPage() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [cart, setCart] = useState<Cart | null>(null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessageUI[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [cartBusy, setCartBusy] = useState(false);
  const [cartDrawerOpen, setCartDrawerOpen] = useState(false);
  const [slowNotice, setSlowNotice] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastFailedMessage, setLastFailedMessage] = useState<string | null>(null);
  const [pendingPreviewMsgId, setPendingPreviewMsgId] = useState<string | null>(null);

  const bottomRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const scrollToBottom = useCallback(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, []);

  useEffect(() => {
    scrollToBottom();
  }, [messages, streaming, scrollToBottom]);

  const loadConversations = useCallback(async () => {
    try {
      const list = await chatApi.listConversations();
      setConversations(list);
    } catch {
      // non-fatal
    }
  }, []);

  useEffect(() => {
    if (!getStoredToken()) {
      router.replace("/login");
      return;
    }
    Promise.all([
      authApi.me(() => setSlowNotice(true)),
      commerceApi.getCart(),
      chatApi.listConversations(),
    ])
      .then(([u, c, convs]) => {
        setUser(u);
        setCart(c);
        setConversations(convs);
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          clearStoredToken();
          router.replace("/login");
        } else {
          setError((err as Error).message);
        }
      })
      .finally(() => setSlowNotice(false));
  }, [router]);

  async function openConversation(convId: string) {
    setError(null);
    try {
      const detail = await chatApi.getConversation(convId);
      setActiveConvId(convId);
      const rebuilt: ChatMessageUI[] = [];
      for (const m of detail.messages) {
        if (m.role === "user") {
          rebuilt.push({ id: m.id, role: "user", content: m.content || "", tools: [] });
        } else if (m.role === "assistant") {
          rebuilt.push({
            id: m.id,
            role: "assistant",
            content: m.content || "",
            tools: (m.tool_calls || []).map((tc) => ({
              id: tc.id,
              name: tc.name,
              args: tc.args,
              done: true,
            })),
          });
        }
      }
      if (detail.has_pending_preview && detail.pending_preview && rebuilt.length > 0) {
        const last = rebuilt[rebuilt.length - 1];
        if (last.role === "assistant") {
          last.preview = {
            data: detail.pending_preview,
            stage: detail.pending_high_value_confirmed
              ? "awaiting_high_value_confirm"
              : "awaiting_confirm",
          };
          setPendingPreviewMsgId(last.id);
        }
      } else {
        setPendingPreviewMsgId(null);
      }
      setMessages(rebuilt);
    } catch (err) {
      setError((err as Error).message);
    }
  }

  function startNewChat() {
    setActiveConvId(null);
    setMessages([]);
    setPendingPreviewMsgId(null);
    setError(null);
    inputRef.current?.focus();
  }

  async function sendMessage(rawText: string) {
    const text = rawText.trim();
    if (!text || streaming) return;

    setError(null);
    setLastFailedMessage(null);
    setSlowNotice(false);
    setInput("");
    setStreaming(true);
    let sawErrorEvent = false;
    let sawText = false;

    const userMsgId = `u_${Date.now()}`;
    const assistantMsgId = `a_${Date.now() + 1}`;

    // Clear old preview card action buttons while this turn runs.
    if (pendingPreviewMsgId) {
      setMessages((prev) =>
        prev.map((m) =>
          m.id === pendingPreviewMsgId ? { ...m, preview: undefined } : m
        )
      );
      setPendingPreviewMsgId(null);
    }

    setMessages((prev) => [
      ...prev,
      { id: userMsgId, role: "user", content: text, tools: [] },
      { id: assistantMsgId, role: "assistant", content: "", tools: [] },
    ]);

    try {
      await streamChatMessage(
        { message: text, conversation_id: activeConvId },
        {
          onSlowStart: () => setSlowNotice(true),
          onEvent: ({ event, data }) => {
            if (event === "meta") {
              if (typeof data.conversation_id === "string") {
                setActiveConvId(data.conversation_id);
              }
            } else if (event === "ping") {
              // Keepalive heartbeat — nothing to render.
              return;
            } else if (event === "text") {
              const delta = String(data.delta || "");
              if (delta) sawText = true;
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantMsgId ? { ...m, content: m.content + delta } : m
                )
              );
            } else if (event === "tool_call") {
              const entry: ToolTraceEntry = {
                id: String(data.id || Math.random()),
                name: String(data.name || "tool"),
                args: (data.args as Record<string, unknown>) || {},
                done: false,
              };
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantMsgId ? { ...m, tools: [...m.tools, entry] } : m
                )
              );
            } else if (event === "tool_result") {
              const toolId = String(data.id || "");
              const isErr = Boolean(data.is_error);
              const toolName = String(data.name || "");
              setMessages((prev) =>
                prev.map((m) => {
                  if (m.id !== assistantMsgId) return m;
                  const nextTools = m.tools.map((t) =>
                    t.id === toolId
                      ? { ...t, done: true, is_error: isErr, result: data.data }
                      : t
                  );
                  const orderUpdate =
                    !isErr &&
                    (toolName === "place_order" ||
                      toolName === "track_order" ||
                      toolName === "cancel_order")
                      ? (data.data as unknown as Order)
                      : m.order;
                  return { ...m, tools: nextTools, order: orderUpdate };
                })
              );
            } else if (event === "cart") {
              setCart(data as unknown as Cart);
            } else if (event === "preview") {
              const previewData = data.preview as OrderPreview;
              const stage =
                data.stage === "awaiting_high_value_confirm"
                  ? "awaiting_high_value_confirm"
                  : "awaiting_confirm";
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantMsgId
                    ? { ...m, preview: { data: previewData, stage } }
                    : m
                )
              );
              setPendingPreviewMsgId(assistantMsgId);
            } else if (event === "error") {
              sawErrorEvent = true;
              const code = String(data.code || "");
              const msg = String(data.message || "Something went wrong.");
              setLastFailedMessage(text);
              setError(
                code === "llm_quota_exhausted" || code === "llm_unavailable"
                  ? `Quota / rate limit reached: ${msg}`
                  : code === "daily_limit_reached"
                    ? msg
                    : msg
              );
            }
          },
        }
      );
      if (!sawErrorEvent && !sawText) {
        setMessages((prev) =>
          prev.filter((m) => m.id !== assistantMsgId || m.content || m.tools.length > 0)
        );
      }
      loadConversations();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearStoredToken();
        router.replace("/login");
        return;
      }
      setLastFailedMessage(text);
      setError((err as Error).message || "Streaming error.");
      setMessages((prev) =>
        prev.filter((m) => m.id !== assistantMsgId || m.content || m.tools.length > 0)
      );
    } finally {
      setStreaming(false);
      setSlowNotice(false);
    }
  }

  async function refreshInlineOrder(msgId: string, orderId: string) {
    try {
      const updated = await commerceApi.getOrder(orderId);
      setMessages((prev) =>
        prev.map((m) => (m.id === msgId ? { ...m, order: updated } : m))
      );
    } catch (err) {
      setError((err as Error).message);
    }
  }

  async function handleCartQty(dishId: string, quantity: number) {
    setCartBusy(true);
    setError(null);
    try {
      const updated = await commerceApi.setCartItem(dishId, Math.max(0, quantity));
      setCart(updated);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setCartBusy(false);
    }
  }

  async function handleClearCart() {
    setCartBusy(true);
    try {
      const updated = await commerceApi.clearCart();
      setCart(updated);
    } finally {
      setCartBusy(false);
    }
  }

  return (
    <div className="flex h-screen flex-col bg-canvas">
      <Navbar
        userName={user?.name}
        cartCount={cart?.item_count || 0}
        onOpenCart={() => setCartDrawerOpen(true)}
      />

      <div className="mx-auto flex min-h-0 w-full max-w-7xl flex-1 overflow-hidden">
        {/* Conversation Sidebar (desktop) */}
        <aside className="hidden w-56 shrink-0 flex-col border-r border-stone-200 bg-white/70 md:flex">
          <div className="p-3">
            <button
              type="button"
              onClick={startNewChat}
              className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-stone-200 bg-white px-3 py-2 text-xs font-semibold text-stone-800 shadow-sm transition hover:bg-stone-50"
            >
              <PlusCircle className="h-3.5 w-3.5 text-orange-600" />
              New Chat
            </button>
          </div>
          <div className="scrollbar-thin flex-1 space-y-0.5 overflow-y-auto px-2 pb-3">
            {conversations.map((c) => (
              <button
                key={c.id}
                type="button"
                onClick={() => openConversation(c.id)}
                className={`w-full truncate rounded-lg px-2.5 py-2 text-left text-xs transition ${
                  c.id === activeConvId
                    ? "bg-orange-50 font-semibold text-orange-900"
                    : "text-stone-600 hover:bg-stone-100"
                }`}
              >
                {c.title || "Conversation"}
              </button>
            ))}
          </div>
          {user && (
            <div className="border-t border-stone-200 p-3 text-[11px] text-stone-500">
              <p className="font-semibold text-stone-700">{user.city}</p>
              <p className="capitalize">
                Diet: {user.diet}
                {user.budget ? ` · ₹${user.budget}` : ""}
              </p>
              {user.allergens.length > 0 && (
                <p className="truncate text-red-600">
                  No: {user.allergens.join(", ")}
                </p>
              )}
            </div>
          )}
        </aside>

        {/* Center Chat Stream */}
        <section className="flex min-w-0 flex-1 flex-col">
          <div className="scrollbar-thin flex-1 overflow-y-auto px-3 py-4 sm:px-6">
            {messages.length === 0 ? (
              <div className="mx-auto flex max-w-xl flex-col items-center justify-center py-10 text-center sm:py-16">
                <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-orange-100 text-orange-600">
                  <Sparkles className="h-6 w-6" />
                </div>
                <h1 className="text-xl font-bold text-stone-900">
                  What are you craving today{user ? `, ${user.name.split(" ")[0]}` : ""}?
                </h1>
                <p className="mt-1 text-sm text-stone-500">
                  Every diet & allergy guardrail is enforced in code. Orders require your confirmation.
                </p>
                <div className="mt-6 grid w-full gap-2 sm:grid-cols-2">
                  {SUGGESTIONS.map((s) => (
                    <button
                      key={s}
                      type="button"
                      onClick={() => sendMessage(s)}
                      className="rounded-xl border border-stone-200 bg-white px-3.5 py-2.5 text-left text-xs font-medium text-stone-700 shadow-sm transition hover:border-orange-300 hover:bg-orange-50/40"
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <div className="mx-auto max-w-2xl space-y-4">
                {messages.map((msg) => (
                  <div
                    key={msg.id}
                    className={`flex ${msg.role === "user" ? "justify-end" : "justify-start"}`}
                  >
                    <div
                      className={`max-w-[92%] sm:max-w-[85%] ${
                        msg.role === "user"
                          ? "rounded-2xl rounded-br-md bg-stone-900 px-4 py-2.5 text-sm text-white"
                          : "w-full rounded-2xl rounded-bl-md border border-stone-200 bg-white px-4 py-3 text-sm text-stone-800 shadow-sm"
                      }`}
                    >
                      {msg.role === "assistant" && <ToolTrace tools={msg.tools} />}

                      {msg.content ? (
                        msg.role === "assistant" ? (
                          <ChatMarkdown content={msg.content} />
                        ) : (
                          <div className="whitespace-pre-wrap break-words leading-relaxed">
                            {msg.content}
                          </div>
                        )
                      ) : (
                        msg.role === "assistant" &&
                        streaming && (
                          <span className="inline-flex items-center gap-1.5 text-xs text-stone-400">
                            <Loader2 className="h-3.5 w-3.5 animate-spin" /> Thinking...
                          </span>
                        )
                      )}

                      {msg.preview && (
                        <PreviewCard
                          preview={msg.preview.data}
                          stage={msg.preview.stage}
                          busy={streaming}
                          onConfirm={() => sendMessage("yes")}
                          onEdit={() => {
                            inputRef.current?.focus();
                            setInput("Change ");
                          }}
                        />
                      )}

                      {msg.order && (
                        <div className="mt-3 rounded-xl border border-emerald-200 bg-emerald-50/50 p-3">
                          <div className="mb-2 flex items-center justify-between gap-2">
                            <span className="text-xs font-semibold text-emerald-900">
                              Order Status · ₹{msg.order.total_amount}
                            </span>
                            <button
                              type="button"
                              onClick={() => refreshInlineOrder(msg.id, msg.order!.order_id)}
                              className="inline-flex items-center gap-1 rounded-lg border border-emerald-200 bg-white px-2 py-0.5 text-[10px] font-medium text-emerald-800 hover:bg-emerald-50"
                            >
                              <RefreshCw className="h-2.5 w-2.5" /> Refresh
                            </button>
                          </div>
                          <OrderStatusStepper status={msg.order.status} />
                        </div>
                      )}
                    </div>
                  </div>
                ))}
                <div ref={bottomRef} />
              </div>
            )}
          </div>

          {(slowNotice || error) && (
            <div className="mx-auto w-full max-w-2xl space-y-1.5 px-3 pb-2 sm:px-6">
              {slowNotice && (
                <p className="rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                  Waking up the server — this can take ~30–60s on the free tier. Thanks for waiting!
                </p>
              )}
              {error && (
                <div className="flex items-start justify-between gap-2 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
                  <p className="flex items-start gap-2">
                    <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>{error}</span>
                  </p>
                  {lastFailedMessage && !streaming && (
                    <button
                      type="button"
                      onClick={() => sendMessage(lastFailedMessage)}
                      className="shrink-0 rounded-lg border border-red-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-red-700 transition hover:bg-red-100"
                    >
                      Retry
                    </button>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Input Bar */}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              sendMessage(input);
            }}
            className="border-t border-stone-200 bg-white px-3 py-3 sm:px-6"
          >
            <div className="mx-auto flex max-w-2xl items-center gap-2">
              <input
                ref={inputRef}
                type="text"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                disabled={streaming}
                placeholder="Ask Genie... e.g. spicy veg under 300 in 30 min"
                className="flex-1 rounded-xl border border-stone-300 bg-stone-50 px-3.5 py-2.5 text-sm outline-none focus:border-orange-500 focus:bg-white focus:ring-2 focus:ring-orange-100 disabled:opacity-60"
              />
              <button
                type="submit"
                disabled={streaming || !input.trim()}
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-orange-600 text-white transition hover:bg-orange-700 disabled:bg-stone-300"
                aria-label="Send message"
              >
                {streaming ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Send className="h-4 w-4" />
                )}
              </button>
            </div>
          </form>
        </section>

        {/* Live Cart Panel (desktop) */}
        <div className="hidden w-80 shrink-0 border-l border-stone-200 lg:block">
          <CartPanel
            cart={cart}
            busy={cartBusy || streaming}
            onUpdateQty={handleCartQty}
            onClear={handleClearCart}
            onPreview={() => sendMessage("preview my order")}
          />
        </div>
      </div>

      {/* Live Cart Drawer (mobile) */}
      {cartDrawerOpen && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/40 lg:hidden">
          <div className="h-full w-full max-w-sm bg-white shadow-xl">
            <CartPanel
              cart={cart}
              busy={cartBusy || streaming}
              onUpdateQty={handleCartQty}
              onClear={handleClearCart}
              onPreview={() => {
                setCartDrawerOpen(false);
                sendMessage("preview my order");
              }}
              onCloseMobile={() => setCartDrawerOpen(false)}
            />
          </div>
        </div>
      )}
    </div>
  );
}
