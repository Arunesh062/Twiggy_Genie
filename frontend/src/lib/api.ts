import type {
  AuthResponse,
  Cart,
  ConversationDetail,
  ConversationSummary,
  Diet,
  Order,
  User,
} from "./types";

const TOKEN_KEY = "twiggy_genie_token";

export function getApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_URL?.trim();
  return (configured || "http://127.0.0.1:8000").replace(/\/+$/, "");
}

export function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem(TOKEN_KEY);
}

export function setStoredToken(token: string): void {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(TOKEN_KEY, token);
}

export function clearStoredToken(): void {
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(TOKEN_KEY);
}

export class ApiError extends Error {
  status: number;
  code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function apiFetch<T>(
  path: string,
  options: RequestInit & { onSlowStart?: () => void } = {}
): Promise<T> {
  const { onSlowStart, ...init } = options;
  const token = getStoredToken();
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  let timer: ReturnType<typeof setTimeout> | undefined;
  if (onSlowStart) {
    timer = setTimeout(onSlowStart, 4000);
  }

  try {
    const res = await fetch(`${getApiBaseUrl()}${path}`, { ...init, headers });
    if (!res.ok) {
      let msg = `Request failed (${res.status})`;
      let code: string | undefined;
      try {
        const body = await res.json();
        if (typeof body?.detail === "string") {
          msg = body.detail;
        } else if (body?.detail?.message) {
          msg = body.detail.message;
          code = body.detail.code;
        }
      } catch {
        // leave fallback message
      }
      throw new ApiError(msg, res.status, code);
    }
    return (await res.json()) as T;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    throw new ApiError(
      "Could not reach the backend server. It may be waking up — please wait a few seconds and try again.",
      0,
      "network_error"
    );
  } finally {
    if (timer) clearTimeout(timer);
  }
}

export const authApi = {
  signup: (
    payload: {
      name: string;
      email: string;
      password: string;
      city: string;
      diet: Diet;
      allergens: string[];
      address?: string;
      budget?: number | null;
    },
    onSlowStart?: () => void
  ) =>
    apiFetch<AuthResponse>("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify(payload),
      onSlowStart,
    }),

  login: (email: string, password: string, onSlowStart?: () => void) =>
    apiFetch<AuthResponse>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
      onSlowStart,
    }),

  logout: () => apiFetch<{ message: string }>("/api/auth/logout", { method: "POST" }),
  me: (onSlowStart?: () => void) => apiFetch<User>("/api/me", { onSlowStart }),
  updateMe: (payload: Partial<Pick<User, "name" | "diet" | "allergens" | "city" | "address" | "budget">>) =>
    apiFetch<User>("/api/me", { method: "PATCH", body: JSON.stringify(payload) }),
};

export const commerceApi = {
  getCart: () => apiFetch<Cart>("/api/cart"),
  setCartItem: (dish_id: string, quantity: number) =>
    apiFetch<Cart>("/api/cart/items", {
      method: "POST",
      body: JSON.stringify({ dish_id, quantity }),
    }),
  clearCart: () => apiFetch<Cart>("/api/cart", { method: "DELETE" }),
  listOrders: () => apiFetch<Order[]>("/api/orders"),
  getOrder: (orderId: string) => apiFetch<Order>(`/api/orders/${orderId}`),
  cancelOrder: (orderId: string) =>
    apiFetch<Order>(`/api/orders/${orderId}/cancel`, { method: "POST" }),
};

export const chatApi = {
  listConversations: () => apiFetch<ConversationSummary[]>("/api/conversations"),
  getConversation: (id: string) => apiFetch<ConversationDetail>(`/api/conversations/${id}`),
};

export interface StreamEvent {
  event: string;
  data: Record<string, unknown>;
}

export async function streamChatMessage(
  payload: { message: string; conversation_id?: string | null },
  handlers: {
    onEvent: (evt: StreamEvent) => void;
    onSlowStart?: () => void;
    signal?: AbortSignal;
    timeoutMs?: number;
  }
): Promise<void> {
  const token = getStoredToken();
  if (!token) {
    throw new ApiError("Please log in to chat with Genie.", 401, "unauthorized");
  }

  const timeoutMs = handlers.timeoutMs ?? 90_000;
  const controller = new AbortController();
  let timedOut = false;
  const timeoutTimer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  const onExternalAbort = () => controller.abort();
  handlers.signal?.addEventListener("abort", onExternalAbort);

  let wokeTimer: ReturnType<typeof setTimeout> | undefined = handlers.onSlowStart
    ? setTimeout(handlers.onSlowStart, 4500)
    : undefined;

  const cleanupTimers = () => {
    clearTimeout(timeoutTimer);
    if (wokeTimer) {
      clearTimeout(wokeTimer);
      wokeTimer = undefined;
    }
    handlers.signal?.removeEventListener("abort", onExternalAbort);
  };

  let res: Response;
  try {
    res = await fetch(`${getApiBaseUrl()}/api/chat/stream`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({
        message: payload.message,
        conversation_id: payload.conversation_id || undefined,
      }),
      signal: controller.signal,
    });
  } catch (err) {
    cleanupTimers();
    if (timedOut) {
      throw new ApiError(
        "Genie took longer than 90 seconds to respond. The server may be waking up or overloaded — please retry.",
        0,
        "timeout"
      );
    }
    if ((err as Error)?.name === "AbortError") return;
    throw new ApiError(
      "Could not reach Genie right now. The server may still be waking up — please retry in a few seconds.",
      0,
      "network_error"
    );
  }

  if (wokeTimer) {
    clearTimeout(wokeTimer);
    wokeTimer = undefined;
  }

  if (!res.ok) {
    cleanupTimers();
    let msg = `Chat request failed (${res.status})`;
    try {
      const body = await res.json();
      if (typeof body?.detail === "string") msg = body.detail;
    } catch {
      // ignore
    }
    throw new ApiError(msg, res.status);
  }

  const reader = res.body?.getReader();
  if (!reader) {
    cleanupTimers();
    throw new ApiError("Streaming is not supported by this browser.", 0);
  }

  const decoder = new TextDecoder();
  let buffer = "";
  let currentEvent = "message";
  let dataLines: string[] = [];
  let sawTerminal = false;

  const flush = () => {
    if (dataLines.length > 0) {
      const raw = dataLines.join("\n");
      try {
        const parsed = JSON.parse(raw) as Record<string, unknown>;
        if (currentEvent === "done" || currentEvent === "error") {
          sawTerminal = true;
        }
        handlers.onEvent({ event: currentEvent, data: parsed });
      } catch {
        // ignore malformed keepalive chunk
      }
      currentEvent = "message";
      dataLines = [];
    }
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        if (line === "") {
          flush();
        } else if (line.startsWith("event:")) {
          currentEvent = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trimStart());
        }
      }
    }
    flush();
  } catch (err) {
    if (timedOut) {
      throw new ApiError(
        "Genie timed out after 90 seconds before finishing its reply. Please retry.",
        0,
        "timeout"
      );
    }
    if ((err as Error)?.name === "AbortError") return;
    throw new ApiError(
      "The reply stream was interrupted. Please retry your message.",
      0,
      "stream_interrupted"
    );
  } finally {
    cleanupTimers();
  }

  if (!sawTerminal) {
    throw new ApiError(
      "Genie stopped replying before finishing (stream ended unexpectedly). Please retry.",
      0,
      "stream_incomplete"
    );
  }
}
