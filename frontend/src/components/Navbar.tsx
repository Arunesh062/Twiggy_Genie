"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { LogOut, MessageSquare, Package, ShoppingBag, User } from "lucide-react";
import { authApi, clearStoredToken } from "@/lib/api";

interface NavbarProps {
  userName?: string;
  cartCount?: number;
  onOpenCart?: () => void;
}

export function Navbar({ userName, cartCount = 0, onOpenCart }: NavbarProps) {
  const pathname = usePathname();
  const router = useRouter();

  const navItem = (href: string, label: string, Icon: typeof MessageSquare) => {
    const active = pathname === href;
    return (
      <Link
        href={href}
        className={`flex items-center gap-1.5 rounded-full px-3 py-1.5 text-sm font-medium transition ${
          active
            ? "bg-stone-900 text-white"
            : "text-stone-600 hover:bg-stone-100 hover:text-stone-900"
        }`}
      >
        <Icon className="h-4 w-4" />
        <span className="hidden sm:inline">{label}</span>
      </Link>
    );
  };

  async function handleLogout() {
    try {
      await authApi.logout();
    } catch {
      // clear locally even if token expired
    }
    clearStoredToken();
    router.push("/login");
  }

  return (
    <header className="sticky top-0 z-30 border-b border-stone-200 bg-white/90 backdrop-blur">
      <div className="mx-auto flex h-14 max-w-7xl items-center justify-between px-3 sm:px-6">
        <Link href="/chat" className="flex items-center gap-2 font-semibold text-stone-900">
          <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-orange-600 text-sm font-bold text-white shadow-sm">
            TG
          </span>
          <span className="text-base tracking-tight">Twiggy Genie</span>
        </Link>

        <nav className="flex items-center gap-1 sm:gap-2">
          {navItem("/chat", "Chat", MessageSquare)}
          {navItem("/orders", "Orders", Package)}
          {navItem("/profile", userName ? userName.split(" ")[0] : "Profile", User)}

          {onOpenCart && (
            <button
              type="button"
              onClick={onOpenCart}
              className="relative flex items-center gap-1.5 rounded-full border border-stone-200 bg-white px-3 py-1.5 text-sm font-medium text-stone-700 hover:bg-stone-50 lg:hidden"
              aria-label="Open cart"
            >
              <ShoppingBag className="h-4 w-4 text-orange-600" />
              {cartCount > 0 && (
                <span className="rounded-full bg-orange-600 px-1.5 text-xs font-semibold text-white">
                  {cartCount}
                </span>
              )}
            </button>
          )}

          <button
            type="button"
            onClick={handleLogout}
            className="flex items-center gap-1 rounded-full px-2.5 py-1.5 text-sm text-stone-500 transition hover:bg-stone-100 hover:text-stone-900"
            title="Log out"
          >
            <LogOut className="h-4 w-4" />
          </button>
        </nav>
      </div>
    </header>
  );
}
