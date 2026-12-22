"use client";

import { AlertTriangle, Check, Clock, Edit3, ShieldAlert } from "lucide-react";
import type { OrderPreview } from "@/lib/types";

interface PreviewCardProps {
  preview: OrderPreview;
  stage: "awaiting_confirm" | "awaiting_high_value_confirm";
  busy?: boolean;
  onConfirm: () => void;
  onEdit: () => void;
}

export function PreviewCard({
  preview,
  stage,
  busy = false,
  onConfirm,
  onEdit,
}: PreviewCardProps) {
  const isSecondConfirm = stage === "awaiting_high_value_confirm";

  return (
    <div
      className={`mt-3 rounded-2xl border p-4 shadow-sm ${
        isSecondConfirm
          ? "border-amber-300 bg-amber-50"
          : "border-orange-200 bg-white"
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-orange-600">
            {isSecondConfirm ? "Second Confirmation Required (> ₹2,000)" : "Order Preview"}
          </p>
          <h3 className="text-sm font-semibold text-stone-900">{preview.restaurant_name}</h3>
        </div>
        <span className="flex items-center gap-1 rounded-full bg-stone-100 px-2.5 py-0.5 text-xs font-medium text-stone-600">
          <Clock className="h-3 w-3" /> {preview.eta_minutes} min
        </span>
      </div>

      <ul className="mt-3 space-y-1 border-y border-stone-200/80 py-2.5 text-xs text-stone-700">
        {preview.items.map((item) => (
          <li key={item.dish_id} className="flex justify-between gap-2">
            <span>
              {item.quantity}× {item.name}
            </span>
            <span className="font-medium">₹{item.line_total}</span>
          </li>
        ))}
      </ul>

      <div className="mt-2.5 flex items-center justify-between text-sm font-semibold text-stone-900">
        <span>Total (₹0 delivery, ₹0 GST)</span>
        <span>₹{preview.total_amount}</span>
      </div>

      {preview.delivery_address && (
        <p className="mt-1 text-xs text-stone-500">Deliver to: {preview.delivery_address}</p>
      )}

      {(preview.exceeds_budget || preview.requires_high_value_confirm) && (
        <div className="mt-3 space-y-1 rounded-xl border border-amber-200 bg-amber-100/60 p-2.5 text-xs text-amber-900">
          {preview.exceeds_budget && (
            <p className="flex items-start gap-1.5">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" />
              <span>Exceeds your default budget (₹{preview.budget}).</span>
            </p>
          )}
          {preview.requires_high_value_confirm && (
            <p className="flex items-start gap-1.5">
              <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" />
              <span>
                {isSecondConfirm
                  ? `Please explicitly confirm again to place this ₹${preview.total_amount} order.`
                  : "Above ₹2,000 — requires a second confirmation before placing."}
              </span>
            </p>
          )}
        </div>
      )}

      <div className="mt-4 flex flex-wrap gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={onConfirm}
          className={`flex flex-1 items-center justify-center gap-1.5 rounded-xl px-4 py-2 text-sm font-semibold text-white transition disabled:opacity-50 ${
            isSecondConfirm
              ? "bg-amber-600 hover:bg-amber-700"
              : "bg-emerald-600 hover:bg-emerald-700"
          }`}
        >
          <Check className="h-4 w-4" />
          {isSecondConfirm
            ? `Yes, place ₹${preview.total_amount} order`
            : "Confirm Order"}
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={onEdit}
          className="flex items-center justify-center gap-1.5 rounded-xl border border-stone-200 bg-white px-4 py-2 text-sm font-medium text-stone-700 transition hover:bg-stone-50 disabled:opacity-50"
        >
          <Edit3 className="h-4 w-4" />
          Edit
        </button>
      </div>
    </div>
  );
}
