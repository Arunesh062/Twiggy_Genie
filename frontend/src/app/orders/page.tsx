"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Loader2, Package, RefreshCw } from "lucide-react";
import { Navbar } from "@/components/Navbar";
import { OrderStatusStepper } from "@/components/OrderStatusStepper";
import { ApiError, authApi, clearStoredToken, commerceApi, getStoredToken } from "@/lib/api";
import type { Order, User } from "@/lib/types";

export default function OrdersPage() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [orders, setOrders] = useState<Order[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadOrders = useCallback(async () => {
    try {
      const list = await commerceApi.listOrders();
      setOrders(list);
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearStoredToken();
        router.replace("/login");
      } else {
        setError((err as Error).message);
      }
    } finally {
      setLoading(false);
    }
  }, [router]);

  useEffect(() => {
    if (!getStoredToken()) {
      router.replace("/login");
      return;
    }
    authApi.me().then(setUser).catch(() => {});
    loadOrders();
    const interval = setInterval(loadOrders, 15000);
    return () => clearInterval(interval);
  }, [router, loadOrders]);

  async function handleCancel(orderId: string) {
    setBusyId(orderId);
    setError(null);
    try {
      const updated = await commerceApi.cancelOrder(orderId);
      setOrders((prev) => prev.map((o) => (o.order_id === orderId ? updated : o)));
    } catch (err) {
      setError((err as Error).message || "Could not cancel order.");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="min-h-screen bg-canvas">
      <Navbar userName={user?.name} />
      <main className="mx-auto max-w-4xl px-4 py-6 sm:py-10">
        <div className="mb-6 flex items-center justify-between gap-2">
          <div>
            <h1 className="text-xl font-bold text-stone-900">Your Orders</h1>
            <p className="text-xs text-stone-500">
              Live status is derived from timestamps and auto-refreshes every 15 seconds.
            </p>
          </div>
          <button
            type="button"
            onClick={loadOrders}
            className="inline-flex items-center gap-1.5 rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-50"
          >
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </button>
        </div>

        {error && (
          <p className="mb-4 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            {error}
          </p>
        )}

        {loading ? (
          <div className="flex items-center justify-center py-16 text-stone-400">
            <Loader2 className="h-6 w-6 animate-spin" />
          </div>
        ) : orders.length === 0 ? (
          <div className="rounded-2xl border border-stone-200 bg-white p-12 text-center text-stone-500">
            <Package className="mx-auto mb-2 h-8 w-8 stroke-[1.5]" />
            <p className="text-sm font-medium text-stone-700">No orders yet</p>
            <p className="mt-1 text-xs">Head to Chat and ask Genie to find something tasty.</p>
          </div>
        ) : (
          <div className="space-y-4">
            {orders.map((order) => (
              <div
                key={order.order_id}
                className="rounded-2xl border border-stone-200 bg-white p-5 shadow-sm"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <h2 className="text-sm font-semibold text-stone-900">
                      {order.restaurant_name}
                    </h2>
                    <p className="text-[11px] text-stone-500">
                      Placed {new Date(order.placed_at).toLocaleString()} · ETA {order.eta_minutes} min
                    </p>
                  </div>
                  <div className="text-right">
                    <p className="text-sm font-bold text-stone-900">₹{order.total_amount}</p>
                    <p className="font-mono text-[10px] text-stone-400">
                      {order.order_id.slice(0, 8)}
                    </p>
                  </div>
                </div>

                <div className="mt-4">
                  <OrderStatusStepper status={order.status} />
                </div>

                <ul className="mt-4 space-y-1 border-t border-stone-100 pt-3 text-xs text-stone-700">
                  {order.items.map((item, idx) => (
                    <li key={`${item.dish_id}-${idx}`} className="flex justify-between">
                      <span>
                        {item.quantity}× {item.name}
                      </span>
                      <span>₹{item.line_total}</span>
                    </li>
                  ))}
                </ul>

                {order.can_cancel && (
                  <div className="mt-4 flex justify-end">
                    <button
                      type="button"
                      disabled={busyId === order.order_id}
                      onClick={() => handleCancel(order.order_id)}
                      className="rounded-xl border border-red-200 bg-red-50 px-3 py-1.5 text-xs font-semibold text-red-700 transition hover:bg-red-100 disabled:opacity-50"
                    >
                      {busyId === order.order_id ? "Cancelling..." : "Cancel order"}
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </main>
    </div>
  );
}
