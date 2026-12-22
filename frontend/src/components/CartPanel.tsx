"use client";

import { AlertTriangle, Clock, Minus, Plus, ShoppingBag, Trash2, X } from "lucide-react";
import type { Cart } from "@/lib/types";

interface CartPanelProps {
  cart: Cart | null;
  busy?: boolean;
  onUpdateQty: (dishId: string, quantity: number) => void;
  onClear: () => void;
  onPreview: () => void;
  onCloseMobile?: () => void;
}

export function CartPanel({
  cart,
  busy = false,
  onUpdateQty,
  onClear,
  onPreview,
  onCloseMobile,
}: CartPanelProps) {
  const hasItems = !!cart && cart.items.length > 0;

  return (
    <aside className="flex h-full flex-col bg-white">
      <div className="flex items-center justify-between border-b border-stone-200 px-4 py-3">
        <div className="flex items-center gap-2">
          <ShoppingBag className="h-4 w-4 text-orange-600" />
          <h2 className="text-sm font-semibold text-stone-900">Your Cart</h2>
          {cart && cart.item_count > 0 && (
            <span className="rounded-full bg-orange-50 px-2 py-0.5 text-xs font-semibold text-orange-700">
              {cart.item_count}
            </span>
          )}
        </div>
        <div className="flex items-center gap-1">
          {hasItems && (
            <button
              type="button"
              disabled={busy}
              onClick={onClear}
              className="rounded-lg p-1.5 text-stone-400 transition hover:bg-stone-100 hover:text-red-600 disabled:opacity-50"
              title="Clear cart"
            >
              <Trash2 className="h-4 w-4" />
            </button>
          )}
          {onCloseMobile && (
            <button
              type="button"
              onClick={onCloseMobile}
              className="rounded-lg p-1.5 text-stone-500 hover:bg-stone-100 lg:hidden"
              aria-label="Close cart"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>
      </div>

      {!hasItems ? (
        <div className="flex flex-1 flex-col items-center justify-center p-6 text-center text-stone-400">
          <ShoppingBag className="mb-2 h-8 w-8 stroke-[1.5]" />
          <p className="text-sm font-medium text-stone-600">Cart is empty</p>
          <p className="mt-1 text-xs">Ask Genie for dishes and items will appear here live.</p>
        </div>
      ) : (
        <>
          <div className="border-b border-stone-100 bg-stone-50/60 px-4 py-2.5">
            <div className="flex items-center justify-between gap-2">
              <p className="truncate text-xs font-semibold text-stone-800">
                {cart.restaurant_name}
              </p>
              <span
                className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                  cart.restaurant_is_open
                    ? "bg-emerald-50 text-emerald-700"
                    : "bg-red-50 text-red-700"
                }`}
              >
                {cart.restaurant_is_open ? "Open" : "Closed"}
              </span>
            </div>
            {cart.eta_minutes !== null && (
              <p className="mt-1 flex items-center gap-1 text-[11px] text-stone-500">
                <Clock className="h-3 w-3" /> Est. {cart.eta_minutes} min
              </p>
            )}
          </div>

          <div className="scrollbar-thin flex-1 divide-y divide-stone-100 overflow-y-auto px-4">
            {cart.items.map((item) => (
              <div key={item.dish_id} className="flex items-start justify-between gap-3 py-3">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <span
                      className={`h-2 w-2 shrink-0 rounded-full ${
                        item.veg_type === "veg"
                          ? "bg-emerald-600"
                          : item.veg_type === "egg"
                          ? "bg-amber-500"
                          : "bg-red-600"
                      }`}
                    />
                    <p className="truncate text-sm font-medium text-stone-800">{item.name}</p>
                  </div>
                  <p className="mt-0.5 text-xs text-stone-500">
                    ₹{item.unit_price} each · ₹{item.line_total}
                  </p>
                  {!item.is_safe_for_user && (
                    <p className="mt-1 text-[11px] text-red-600">
                      {item.blocked_reasons.join(" ")}
                    </p>
                  )}
                </div>

                <div className="flex items-center rounded-lg border border-stone-200 bg-white">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => onUpdateQty(item.dish_id, item.quantity - 1)}
                    className="p-1.5 text-stone-600 hover:bg-stone-50 disabled:opacity-40"
                    aria-label={`Decrease quantity of ${item.name}`}
                  >
                    <Minus className="h-3 w-3" />
                  </button>
                  <span className="w-6 text-center text-xs font-semibold">{item.quantity}</span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => onUpdateQty(item.dish_id, item.quantity + 1)}
                    className="p-1.5 text-stone-600 hover:bg-stone-50 disabled:opacity-40"
                    aria-label={`Increase quantity of ${item.name}`}
                  >
                    <Plus className="h-3 w-3" />
                  </button>
                </div>
              </div>
            ))}
          </div>

          <div className="space-y-3 border-t border-stone-200 bg-stone-50/50 p-4">
            {cart.warnings.length > 0 && (
              <div className="space-y-1 rounded-xl border border-amber-200 bg-amber-50 p-2.5 text-xs text-amber-900">
                {cart.warnings.map((w, i) => (
                  <p key={i} className="flex items-start gap-1.5">
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                    <span>{w}</span>
                  </p>
                ))}
              </div>
            )}

            <div className="space-y-1 text-xs text-stone-600">
              <div className="flex justify-between">
                <span>Subtotal</span>
                <span>₹{cart.subtotal}</span>
              </div>
              <div className="flex justify-between">
                <span>Delivery & GST</span>
                <span className="text-emerald-700">₹0</span>
              </div>
              <div className="flex justify-between border-t border-stone-200 pt-1.5 text-sm font-semibold text-stone-900">
                <span>Total</span>
                <span>₹{cart.total_amount}</span>
              </div>
            </div>

            <button
              type="button"
              disabled={busy || !cart.is_orderable}
              onClick={onPreview}
              className="w-full rounded-xl bg-orange-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-orange-700 disabled:cursor-not-allowed disabled:bg-stone-300"
            >
              Preview Order
            </button>
          </div>
        </>
      )}
    </aside>
  );
}
