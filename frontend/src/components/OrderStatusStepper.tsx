"use client";

import type { OrderStatus } from "@/lib/types";

const STAGES: { key: OrderStatus; label: string }[] = [
  { key: "PLACED", label: "Placed" },
  { key: "ACCEPTED", label: "Accepted" },
  { key: "PREPARING", label: "Preparing" },
  { key: "OUT_FOR_DELIVERY", label: "On the way" },
  { key: "DELIVERED", label: "Delivered" },
];

export function OrderStatusStepper({ status }: { status: OrderStatus }) {
  if (status === "CANCELLED") {
    return (
      <div className="inline-flex items-center rounded-full bg-red-50 px-3 py-1 text-xs font-semibold text-red-700">
        CANCELLED
      </div>
    );
  }

  const activeIdx = STAGES.findIndex((s) => s.key === status);

  return (
    <div className="w-full">
      <div className="flex items-center gap-1">
        {STAGES.map((stage, idx) => {
          const done = idx <= activeIdx;
          return (
            <div key={stage.key} className="flex flex-1 flex-col items-center gap-1">
              <div
                className={`h-1.5 w-full rounded-full transition ${
                  done ? "bg-emerald-500" : "bg-stone-200"
                }`}
              />
              <span
                className={`text-[10px] font-medium ${
                  idx === activeIdx
                    ? "text-emerald-700"
                    : done
                    ? "text-stone-600"
                    : "text-stone-400"
                }`}
              >
                {stage.label}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}
