"use client";

// Floating landing navbar: a frosted-glass pill over the hero, more opaque once the page is scrolled.
import { useSyncExternalStore } from "react";
import Link from "next/link";
import { Activity } from "lucide-react";

import { ThemeToggle } from "@/components/ThemeToggle";
import { buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const SCROLL_THRESHOLD = 16;

const FOCUS = "focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none";

const NAV_LINK = cn(
  "rounded-lg px-3 py-1.5 text-sm font-medium text-slate-700 transition-colors hover:text-slate-950 dark:text-slate-200 dark:hover:text-white",
  FOCUS,
);

function subscribe(onChange: () => void): () => void {
  window.addEventListener("scroll", onChange, { passive: true });
  return () => window.removeEventListener("scroll", onChange);
}

const readScrolled = (): boolean => window.scrollY > SCROLL_THRESHOLD;
const serverScrolled = (): boolean => false;

export default function LandingNav() {
  const scrolled = useSyncExternalStore(subscribe, readScrolled, serverScrolled);

  return (
    // the header spans the viewport, so only the pill itself takes clicks
    <header className="pointer-events-none fixed inset-x-0 top-4 z-30 px-4">
      <nav
        className={cn(
          "pointer-events-auto mx-auto flex h-14 max-w-6xl items-center justify-between gap-3 rounded-2xl border border-slate-900/10 px-5 text-slate-900 backdrop-blur-xl transition-[background-color,box-shadow] duration-300 dark:border-white/10 dark:text-white",
          scrolled ? "bg-white/90 shadow-md dark:bg-slate-950/85" : "bg-white/70 shadow-sm dark:bg-slate-950/55 dark:shadow-md",
        )}
        aria-label="Main"
      >
        {/* both side columns flex equally, which keeps the links centred */}
        <div className="flex flex-1 items-center">
          <Link href="/" className={cn("flex items-center gap-2 rounded-lg", FOCUS)}>
            <Activity className="size-4 shrink-0 text-leaf" aria-hidden />
            <span className="text-xs font-semibold tracking-tight whitespace-nowrap sm:text-sm">CHA-BAGAN OPS AI</span>
          </Link>
        </div>
        <div className="hidden items-center gap-1 md:flex">
          <a href="#how" className={NAV_LINK}>
            How it works
          </a>
          <a href="#safety" className={NAV_LINK}>
            Safety
          </a>
        </div>
        <div className="flex flex-1 items-center justify-end gap-2">
          {/* ThemeToggle is shared with the console, so its hover surface is restyled from here */}
          <div className="flex [&_button]:rounded-xl [&_button]:hover:bg-slate-900/5 dark:[&_button]:hover:bg-white/10">
            <ThemeToggle />
          </div>
          <Link
            href="/console"
            className={cn(
              buttonVariants({ size: "default" }),
              "rounded-xl bg-slate-900 px-3 text-white hover:bg-slate-800 dark:bg-white dark:text-slate-950 dark:hover:bg-white/85",
            )}
          >
            Open console
          </Link>
        </div>
      </nav>
    </header>
  );
}
