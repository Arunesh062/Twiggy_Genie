"use client";

import { useState } from "react";
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, Loader2 } from "lucide-react";
import type { ToolTraceEntry } from "@/lib/types";

const LABELS: Record<string, string> = {
  search_restaurants: "Searching restaurants",
  get_menu: "Checking menu",
  add_to_cart: "Updating cart",
  view_cart: "Checking cart",
  preview_order: "Preparing order preview",
  place_order: "Placing order",
  track_order: "Tracking order",
  cancel_order: "Cancelling order",
};

export function ToolTrace({ tools }: { tools: ToolTraceEntry[] }) {
  const [openIds, setOpenIds] = useState<Record<string, boolean>>({});

  if (!tools.length) return null;

  const toggle = (id: string) =>
    setOpenIds((prev) => ({ ...prev, [id]: !prev[id] }));

  return (
    <div className="mb-2 flex flex-col gap-1.5">
      {tools.map((tool) => {
        const expanded = !!openIds[tool.id];
        const label = LABELS[tool.name] || tool.name;
        return (
          <div
            key={tool.id}
            className="overflow-hidden rounded-xl border border-stone-200 bg-stone-50/80 text-xs"
          >
            <button
              type="button"
              onClick={() => toggle(tool.id)}
              className="flex w-full items-center justify-between gap-2 px-3 py-1.5 text-left transition hover:bg-stone-100"
            >
              <span className="flex items-center gap-2 font-medium text-stone-700">
                {!tool.done ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-orange-600" />
                ) : tool.is_error ? (
                  <AlertTriangle className="h-3.5 w-3.5 text-amber-600" />
                ) : (
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                )}
                <span>
                  {label}
                  {!tool.done ? "..." : ""}
                </span>
                <code className="rounded bg-stone-200/70 px-1.5 py-0.5 text-[10px] text-stone-600">
                  {tool.name}
                </code>
              </span>
              {expanded ? (
                <ChevronDown className="h-3.5 w-3.5 shrink-0 text-stone-400" />
              ) : (
                <ChevronRight className="h-3.5 w-3.5 shrink-0 text-stone-400" />
              )}
            </button>

            {expanded && (
              <div className="space-y-2 border-t border-stone-200 bg-white p-2.5 font-mono text-[11px] text-stone-600">
                <div>
                  <div className="mb-0.5 font-sans text-[10px] font-semibold uppercase tracking-wide text-stone-400">
                    Input
                  </div>
                  <pre className="max-h-32 overflow-auto rounded bg-stone-50 p-2">
                    {JSON.stringify(tool.args, null, 2)}
                  </pre>
                </div>
                {tool.done && tool.result !== undefined && (
                  <div>
                    <div className="mb-0.5 font-sans text-[10px] font-semibold uppercase tracking-wide text-stone-400">
                      {tool.is_error ? "Blocked / Error" : "Result"}
                    </div>
                    <pre
                      className={`max-h-48 overflow-auto rounded p-2 ${
                        tool.is_error ? "bg-amber-50 text-amber-900" : "bg-stone-50"
                      }`}
                    >
                      {JSON.stringify(tool.result, null, 2)}
                    </pre>
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
