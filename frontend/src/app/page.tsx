// Landing page. Server component: no API calls, so it renders even when the backend is down.
// Copy comes from README.md; the console lives at /console.
import Image from "next/image";
import Link from "next/link";
import { Activity, ArrowRight } from "lucide-react";

import GateChain from "@/components/landing/GateChain";
import HeroBackdrop, { RIDGE_PATH, RIDGE_VIEWBOX } from "@/components/landing/HeroBackdrop";
import { ThemeToggle } from "@/components/ThemeToggle";
import { buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";

// Tea-garden scene behind the hero (frontend/public/landing/). Set to null to fall back to the drawn
// hills in components/landing/HeroBackdrop.tsx.
const HERO_IMAGE: string | null = "/landing/hero-tea-valley.png";

const LOOP = [
  { step: "Collect", text: "Request observations, metric series, logs, traces and config revisions" },
  { step: "Observe", text: "Edge SLI from two sources, with what each exclusion removed" },
  { step: "Correlate", text: "Line up symptoms with the changes that preceded them" },
  { step: "Attribute", text: "Name the object, field, old and new value, with evidence" },
  { step: "Decide", text: "Pick a rung on the recovery ladder, lowest that works" },
  { step: "Remediate", text: "Act only after the safety gate and, where needed, approval" },
  { step: "Verify", text: "Cause removed and symptom resolved, both, before closing" },
  { step: "Learn", text: "Operator corrections feed the next agent step" },
] as const;

const LIFECYCLE = [
  "DETECTED",
  "ATTRIBUTING",
  "ATTRIBUTED",
  "PLANNING",
  "AWAITING_APPROVAL",
  "EXECUTING",
  "VERIFYING",
  "RESOLVED",
] as const;

// Alternate sections: a faint leaf tone at the top fading into the page, instead of a flat fill.
const BAND = "bg-linear-to-b from-[var(--landing-band)] to-background";

const NAV_LINK =
  "rounded-md px-2 py-1 text-sm text-muted-foreground transition-colors hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none";

function SectionTitle({ id, eyebrow, children }: { id?: string; eyebrow: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-2">
      <span className="font-mono text-xs text-faint">{eyebrow}</span>
      <h2 id={id} className="font-display text-3xl leading-9 font-medium text-balance md:text-4xl md:leading-11">
        {children}
      </h2>
    </div>
  );
}

function Feature({ tag, title, children, className }: {
  tag: string;
  title: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <article className={cn("flex flex-col gap-3 rounded-xl border border-border bg-card p-6", className)}>
      <span className="font-mono text-xs text-faint">{tag}</span>
      <h3 className="font-display text-xl leading-7 font-medium">{title}</h3>
      <div className="flex flex-col gap-3 text-sm leading-6 text-muted-foreground">{children}</div>
    </article>
  );
}

export default function LandingPage() {
  return (
    <div className="flex min-h-full flex-col">
      {/* ------------------------------------------------------------------ nav */}
      <header className="sticky top-0 z-30 border-b border-border bg-background/90 backdrop-blur-sm">
        <nav className="mx-auto flex h-14 w-full max-w-7xl items-center gap-6 px-6 md:px-8" aria-label="Main">
          <Link href="/" className="flex items-center gap-2 rounded-md focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none">
            <Activity className="size-4 text-leaf" aria-hidden />
            <span className="text-sm font-medium">CHA-BAGAN OPS AI</span>
          </Link>
          <div className="hidden items-center gap-2 md:flex">
            <a href="#how" className={NAV_LINK}>
              How it works
            </a>
            <a href="#safety" className={NAV_LINK}>
              Safety
            </a>
          </div>
          <div className="ml-auto flex items-center gap-2">
            <ThemeToggle />
            <Link href="/console" className={buttonVariants({ size: "default" })}>
              Open console
            </Link>
          </div>
        </nav>
      </header>

      <main className="flex flex-1 flex-col">
        {/* ------------------------------------------------------------------ hero */}
        <section className="relative isolate overflow-hidden" aria-labelledby="hero-title">
          {HERO_IMAGE ? (
            <>
              <Image
                src={HERO_IMAGE}
                alt="Tea garden on rolling hills at sunrise, mist in the valley and a small estate house"
                fill
                priority
                sizes="100vw"
                // anchor to the top: when the hero is wider than the picture, crop the bottom, never the sky
                className="-z-20 object-cover object-top"
              />
              {/* Text sits on the left, over the bright sunrise: shade that side toward the page colour so the
                  headline keeps contrast in both themes, and leave the right of the picture clear. */}
              <div
                className="absolute inset-0 -z-10 hidden md:block"
                style={{
                  background:
                    "linear-gradient(to right, color-mix(in oklab, var(--background) 92%, transparent) 0%, color-mix(in oklab, var(--background) 78%, transparent) 38%, color-mix(in oklab, var(--background) 20%, transparent) 62%, transparent 80%)",
                }}
                aria-hidden
              />
              {/* On narrow screens the text spans the full width, so shade evenly instead. */}
              <div
                className="absolute inset-0 -z-10 md:hidden"
                style={{ background: "color-mix(in oklab, var(--background) 80%, transparent)" }}
                aria-hidden
              />
              {/* fade the bottom edge into the next section */}
              <div className="absolute inset-x-0 bottom-0 -z-10 h-32 bg-linear-to-b from-transparent to-background" aria-hidden />
            </>
          ) : (
            <HeroBackdrop />
          )}
          {/* text block on the shaded left side, vertically centred a little above the middle */}
          <div className="mx-auto flex min-h-[calc(100svh-56px)] w-full max-w-7xl flex-col justify-center px-6 pt-16 pb-28 md:px-8">
            <div className="landing-rise flex max-w-2xl flex-col gap-6">
              <span className="font-mono text-xs text-faint">Team IdeaX · AI Builders Hackathon 2026</span>
              <h1
                id="hero-title"
                className="font-display text-4xl leading-10 font-medium text-balance md:text-5xl md:leading-14 xl:text-[56px] xl:leading-15"
              >
                An incident commander for the mesh, with a human in charge
              </h1>
              <p className="max-w-[56ch] text-base leading-7 text-muted-foreground">
                A bounded agent that decides whether an SLO is actually burning, traces the failure to a specific
                configuration change and proposes a safe recovery. It refuses to act when a human or a second controller
                already owns the outcome.
              </p>
              <div className="flex flex-wrap items-center gap-4">
                <Link href="/console" className={buttonVariants({ size: "lg", className: "px-4" })}>
                  Open console
                  <ArrowRight data-icon="inline-end" aria-hidden />
                </Link>
                <a href="#how" className={NAV_LINK}>
                  How it works
                </a>
              </div>
            </div>
          </div>
        </section>

        {/* ------------------------------------------------------------------ why the name */}
        <section className="mx-auto w-full max-w-7xl px-6 py-16 md:px-8 md:py-24" aria-labelledby="name-title">
          <div className="grid gap-8 lg:grid-cols-12">
            <div className="lg:col-span-5">
              <SectionTitle id="name-title" eyebrow="Why the name">
                The sardar runs the shift. The owner makes the calls
              </SectionTitle>
            </div>
            <p className="max-w-[60ch] text-base leading-7 text-muted-foreground lg:col-span-6 lg:col-start-7">
              In a Sylhet tea garden, a <em className="not-italic text-foreground">cha bagan</em>, the sardar runs the
              daily work and the owner makes the big decisions. This agent works the same way. It observes, attributes
              and proposes inside code-enforced guardrails. A person sets how far it may act alone, approves what the
              policy holds back, and can stop it with one switch.
            </p>
          </div>
        </section>

        {/* ------------------------------------------------------------------ loop */}
        <section id="how" className={cn("scroll-mt-14 border-y border-border", BAND)} aria-labelledby="how-title">
          <div className="mx-auto flex w-full max-w-7xl flex-col gap-12 px-6 py-16 md:px-8 md:py-24">
            <SectionTitle id="how-title" eyebrow="How it works">
              One loop, from raw telemetry to a closed incident
            </SectionTitle>
            <ol className="grid gap-x-6 gap-y-8 sm:grid-cols-2 lg:grid-cols-4">
              {LOOP.map((s, i) => (
                <li key={s.step} className="flex flex-col gap-2 border-t border-border pt-4">
                  <span className="font-mono text-xs tabular-nums text-faint">{String(i + 1).padStart(2, "0")}</span>
                  <span className="text-base font-medium">{s.step}</span>
                  <span className="text-sm leading-6 text-muted-foreground">{s.text}</span>
                </li>
              ))}
            </ol>
          </div>
        </section>

        {/* ------------------------------------------------------------------ what it does */}
        <section className="mx-auto w-full max-w-7xl px-6 py-16 md:px-8 md:py-24" aria-labelledby="does-title">
          <div className="flex flex-col gap-12">
            <SectionTitle id="does-title" eyebrow="What it does">
              Evidence first, action last
            </SectionTitle>
            <div className="grid gap-4 lg:grid-cols-12">
              <Feature tag="R1 · R8" title="SLO and burn rate at the edge" className="lg:col-span-7 lg:row-span-2">
                <p>
                  The indicator is computed at gateway-edge from both request observations and metric series, so the two
                  paths can disagree out loud. Each exclusion shows how many requests it removed and what the SLI would
                  be without it.
                </p>
                <p>
                  Four burn-rate tiers page only when the long and the short window both burn: 14.4×, 6×, 3× and 1×. The
                  SLO lives in <code className="font-mono text-xs text-foreground">config/slo.yaml</code> and can be
                  edited live; incidents recompute without re-ingest.
                </p>
              </Feature>
              <Feature tag="R2 · R10" title="Attribution with what was ruled out" className="lg:col-span-5">
                <p>
                  Names the object, field, previous and current value and the change event, linked to metric, log and
                  trace evidence. When evidence is thin it declines to NEEDS_REVIEW instead of guessing.
                </p>
              </Feature>
              <Feature tag="R4 · R5" title="Recovery that can be replayed safely" className="lg:col-span-5">
                <p>
                  An ordered ladder from retry to quarantine, idempotent execution, and no RESOLVED until both the cause
                  is removed and the symptom is gone.
                </p>
              </Feature>
              <Feature tag="R15 · R16" title="A bounded agent with five guardrail layers" className="lg:col-span-12">
                <p>
                  The agent observes, plans, calls allowlisted tools and reflects within step, tool-call and token
                  budgets. Input, tool, output, policy and budget guardrails check every step. Autonomy runs from L0 to
                  L3, a kill switch drops every incident to observe-only, and the agent can never raise its own level
                  or approve its own work.
                </p>
              </Feature>
            </div>
          </div>
        </section>

        {/* ------------------------------------------------------------------ safety gate */}
        <section id="safety" className={cn("scroll-mt-14 border-t border-border", BAND)} aria-labelledby="safety-title">
          <div className="mx-auto flex w-full max-w-7xl flex-col gap-10 px-6 py-16 md:px-8 md:py-24">
            <SectionTitle id="safety-title" eyebrow="Safety gate">
              Code outside the model decides. The model only proposes
            </SectionTitle>
            <p className="max-w-[64ch] text-base leading-7 text-muted-foreground">
              Every action passes eight guards in this order. A human change under 30 minutes old, an emergency change or
              a GitOps controller that would undo the fix stops the action before it reaches the mesh.
            </p>
            <GateChain layout="row" />
            <div className="flex flex-col gap-2">
              <span className="text-xs text-muted-foreground">Incident lifecycle</span>
              <p className="font-mono text-xs leading-6 wrap-break-word text-faint">
                {LIFECYCLE.join(" → ")}
                <span className="text-muted-foreground"> · exits to NEEDS_REVIEW or ESCALATED</span>
              </p>
            </div>
          </div>
        </section>

        {/* ------------------------------------------------------------------ closing */}
        <section className="relative isolate overflow-hidden">
          {/* the far ridge from the hero returns as a horizon, so the page ends where it began */}
          <svg
            className="absolute inset-x-0 bottom-0 -z-10 h-40 w-full md:h-56"
            viewBox={RIDGE_VIEWBOX}
            preserveAspectRatio="none"
            aria-hidden
            focusable="false"
          >
            <path d={RIDGE_PATH} style={{ fill: "var(--landing-sky-2)" }} />
          </svg>
          <div className="mx-auto flex w-full max-w-7xl flex-col items-start gap-6 px-6 pt-16 pb-32 md:px-8 md:pt-24 md:pb-48">
            <h2 className="font-display text-3xl leading-9 font-medium md:text-4xl md:leading-11">
              Replay a scenario and watch it decide
            </h2>
            <p className="max-w-[56ch] text-base leading-7 text-muted-foreground">
              The console replays scenarios A to H from fixtures. Pick one, follow the evidence, and try to make the
              agent act where it should not.
            </p>
            <Link href="/console" className={buttonVariants({ size: "lg", className: "px-4" })}>
              Open console
              <ArrowRight data-icon="inline-end" aria-hidden />
            </Link>
          </div>
        </section>
      </main>

      {/* ------------------------------------------------------------------ footer */}
      <footer className="border-t border-border">
        <div className="mx-auto flex w-full max-w-7xl flex-col gap-2 px-6 py-8 text-xs text-faint md:flex-row md:items-center md:justify-between md:px-8">
          <span>Kolapata Pay Ltd. and every person, service and record in it are hypothetical</span>
          <span className="font-mono">Team IdeaX · CHA-BAGAN OPS AI</span>
        </div>
      </footer>
    </div>
  );
}
