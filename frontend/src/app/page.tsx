"use client";

import { useEffect } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowRight, ShieldCheck, Sparkles, UtensilsCrossed } from "lucide-react";
import { getStoredToken } from "@/lib/api";

export default function HomePage() {
  const router = useRouter();

  useEffect(() => {
    if (getStoredToken()) {
      router.replace("/chat");
    }
  }, [router]);

  return (
    <main className="flex min-h-screen flex-col items-center justify-center bg-canvas px-4 py-12">
      <div className="w-full max-w-2xl text-center">
        <div className="mx-auto mb-6 flex h-14 w-14 items-center justify-center rounded-2xl bg-orange-600 text-xl font-bold text-white shadow-lg shadow-orange-600/20">
          TG
        </div>
        <h1 className="text-3xl font-bold tracking-tight text-stone-900 sm:text-5xl">
          Twiggy Genie
        </h1>
        <p className="mx-auto mt-3 max-w-lg text-base text-stone-600 sm:text-lg">
          Order food naturally over MCP — with allergy & diet guardrails enforced in code,
          streaming tool traces, and explicit confirmation before every order.
        </p>

        <div className="mt-8 flex flex-col justify-center gap-3 sm:flex-row">
          <Link
            href="/signup"
            className="inline-flex items-center justify-center gap-2 rounded-xl bg-orange-600 px-6 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-orange-700"
          >
            Create account <ArrowRight className="h-4 w-4" />
          </Link>
          <Link
            href="/login"
            className="inline-flex items-center justify-center rounded-xl border border-stone-300 bg-white px-6 py-3 text-sm font-semibold text-stone-800 transition hover:bg-stone-50"
          >
            Log in
          </Link>
        </div>

        <div className="mt-12 grid gap-4 text-left sm:grid-cols-3">
          <div className="rounded-2xl border border-stone-200 bg-white p-4">
            <ShieldCheck className="mb-2 h-5 w-5 text-emerald-600" />
            <h2 className="text-sm font-semibold text-stone-900">Safety in Code</h2>
            <p className="mt-1 text-xs text-stone-500">
              Diet and allergen checks run at add, preview, and place — never only in prompts.
            </p>
          </div>
          <div className="rounded-2xl border border-stone-200 bg-white p-4">
            <Sparkles className="mb-2 h-5 w-5 text-orange-600" />
            <h2 className="text-sm font-semibold text-stone-900">MCP Powered</h2>
            <p className="mt-1 text-xs text-stone-500">
              Genie uses the exact same 8 Streamable HTTP MCP tools as Claude Desktop and Cursor.
            </p>
          </div>
          <div className="rounded-2xl border border-stone-200 bg-white p-4">
            <UtensilsCrossed className="mb-2 h-5 w-5 text-stone-700" />
            <h2 className="text-sm font-semibold text-stone-900">120 Restaurants</h2>
            <p className="mt-1 text-xs text-stone-500">
              3,000 dishes across 6 Indian cities with live ETA and timestamp-derived tracking.
            </p>
          </div>
        </div>
      </div>
    </main>
  );
}
