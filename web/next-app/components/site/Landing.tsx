"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  BrainCircuit,
  Cloud,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Wand2,
} from "lucide-react";
import { PageShell } from "@/components/site/SiteChrome";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

interface Scenario {
  description: string;
  expected_attack_id: string | null;
  txn: Record<string, unknown>;
}

interface Analysis {
  risk_score: number;
  risk_level: string;
  action: string;
  top_attack_family: string | null;
  top_attack_probability: number;
  contributing_signals: string[];
  shap_contributions?: { feature: string; shap_value: number; direction: string }[];
  llm_analysis?: { fraud_explanation?: string };
}

/** Short chip labels for the API's scenario names; unknown names show as-is. */
const SHORT_NAMES: Record<string, string> = {
  "Standard Genuine Payment": "Genuine payment",
  "Phone Call Pressured Transfer": "Scam call transfer",
  "Multi-Account Fund Forwarding": "Mule network",
  "Stolen Card Verification": "Card testing",
  "Hidden Detection-Evasive Payment": "Evasive attack",
};

const THINKING_STEPS = [
  "Extracting 75 payment, device and graph signals",
  "Scoring with the XGBoost fusion model",
  "Classifying against 16 attack families",
  "Explaining the decision with SHAP",
];

const humanize = (s: string) => s.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase());

/** Plain-English names for the model's most common SHAP features. */
const FEATURE_NAMES: Record<string, string> = {
  beneficiary_added_ago_s: "How new the payee is",
  beneficiary_first_time: "First payment to this payee",
  edge_count: "Payer–payee connections",
  session_duration_s: "Session length",
  txn_count_last_1h: "Payments in the last hour",
  pin_attempts: "Failed PIN attempts",
  amount: "Amount",
  ip_is_proxy: "Proxy or VPN",
  device_is_known_for_payer: "Known device",
};
const featureName = (f: string) => FEATURE_NAMES[f] ?? humanize(f.replace(/_(s|ms)$/, ""));

function tone(level: string) {
  const l = level.toUpperCase();
  if (l === "LOW") return { text: "text-emerald-300", ring: "#34d399", chip: "border-emerald-400/30 bg-emerald-400/10 text-emerald-200" };
  if (l === "MEDIUM") return { text: "text-amber-300", ring: "#fbbf24", chip: "border-amber-400/30 bg-amber-400/10 text-amber-200" };
  return { text: "text-rose-300", ring: "#fb7185", chip: "border-rose-400/30 bg-rose-400/10 text-rose-200" };
}

function useSessionId() {
  const ref = useRef<string>("landing");
  useEffect(() => {
    let sid = sessionStorage.getItem("x-session-id");
    if (!sid) {
      sid = crypto.randomUUID();
      sessionStorage.setItem("x-session-id", sid);
    }
    ref.current = sid;
  }, []);
  return ref;
}

function Typewriter({ text }: { text: string }) {
  const [shown, setShown] = useState("");
  useEffect(() => {
    setShown("");
    let i = 0;
    const id = setInterval(() => {
      i += 2;
      setShown(text.slice(0, i));
      if (i >= text.length) clearInterval(id);
    }, 14);
    return () => clearInterval(id);
  }, [text]);
  return <span className={shown.length < text.length ? "ai-caret" : ""}>{shown}</span>;
}

function RiskRing({ score, color }: { score: number; color: string }) {
  const r = 42;
  const c = 2 * Math.PI * r;
  const pct = Math.max(0, Math.min(100, score)) / 100;
  return (
    <div className="relative h-28 w-28 shrink-0">
      <svg viewBox="0 0 100 100" className="h-full w-full -rotate-90">
        <circle cx="50" cy="50" r={r} fill="none" stroke="rgba(255,255,255,0.07)" strokeWidth="7" />
        <circle
          cx="50"
          cy="50"
          r={r}
          fill="none"
          stroke={color}
          strokeWidth="7"
          strokeLinecap="round"
          strokeDasharray={c}
          strokeDashoffset={c * (1 - pct)}
          style={{ transition: "stroke-dashoffset 900ms cubic-bezier(.2,.8,.2,1)", filter: `drop-shadow(0 0 6px ${color}66)` }}
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-3xl font-semibold tabular-nums text-white">{Math.round(score)}</span>
        <span className="text-[10px] uppercase tracking-widest text-zinc-500">risk</span>
      </div>
    </div>
  );
}

function LiveDemo() {
  const [scenarios, setScenarios] = useState<Record<string, Scenario>>({});
  const [selected, setSelected] = useState("");
  const [status, setStatus] = useState<"connecting" | "ready" | "error">("connecting");
  const [running, setRunning] = useState(false);
  const [step, setStep] = useState(0);
  const [slow, setSlow] = useState(false);
  const [result, setResult] = useState<Analysis | null>(null);
  const [elapsed, setElapsed] = useState<number | null>(null);
  const [error, setError] = useState("");
  const sessionId = useSessionId();

  // Loading the scenarios also wakes the serverless API before the first click.
  useEffect(() => {
    let cancelled = false;
    fetch(`${API_BASE_URL}/api/scenarios`)
      .then(r => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((data: Record<string, Scenario>) => {
        if (cancelled) return;
        setScenarios(data);
        const names = Object.keys(data);
        setSelected(names.find(n => data[n].expected_attack_id) ?? names[0] ?? "");
        setStatus("ready");
      })
      .catch(() => !cancelled && setStatus("error"));
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!running) return;
    setStep(0);
    setSlow(false);
    const stepper = setInterval(() => setStep(s => Math.min(s + 1, THINKING_STEPS.length - 1)), 650);
    const slowTimer = setTimeout(() => setSlow(true), 5000);
    return () => {
      clearInterval(stepper);
      clearTimeout(slowTimer);
    };
  }, [running]);

  const analyse = async () => {
    if (!selected || running) return;
    setRunning(true);
    setError("");
    setResult(null);
    const started = performance.now();
    try {
      const res = await fetch(`${API_BASE_URL}/api/analyze`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "x-session-id": sessionId.current },
        body: JSON.stringify({ transaction: scenarios[selected].txn }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `The model returned HTTP ${res.status}`);
      }
      setResult(await res.json());
      setElapsed((performance.now() - started) / 1000);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setRunning(false);
    }
  };

  const names = Object.keys(scenarios);
  const t = result ? tone(result.risk_level) : null;
  const drivers = (result?.shap_contributions ?? []).slice(0, 3);
  const maxShap = Math.max(...drivers.map(d => Math.abs(d.shap_value)), 1);

  return (
    <div className="gradient-border glass rounded-3xl p-1.5 shadow-[0_0_80px_-20px_rgba(255,122,47,0.35)]">
      <div className="grid gap-0 overflow-hidden rounded-[20px] bg-[#0D0D10]/90 md:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        {/* Input side */}
        <div className="flex flex-col gap-5 border-b border-white/[0.06] p-6 md:border-b-0 md:border-r">
          <div className="flex items-center justify-between">
            <span className="flex items-center gap-2 text-xs font-medium uppercase tracking-widest text-zinc-400">
              <Sparkles className="h-3.5 w-3.5 text-orange-400" /> Ask the model
            </span>
            <span className="flex items-center gap-1.5 text-xs text-zinc-500">
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  status === "ready" ? "bg-emerald-400 shadow-[0_0_8px_#34d399]" : status === "error" ? "bg-rose-400" : "animate-pulse bg-amber-400"
                }`}
              />
              {status === "ready" ? "Model online" : status === "error" ? "API unreachable" : "Waking up…"}
            </span>
          </div>

          <div>
            <p className="mb-2.5 text-sm text-zinc-400">Pick a payment to send through the live model:</p>
            <div className="flex flex-wrap gap-2">
              {names.length === 0
                ? Array.from({ length: 5 }).map((_, i) => <div key={i} className="h-8 w-28 animate-pulse rounded-full bg-white/[0.04]" />)
                : names.map(name => (
                    <button
                      key={name}
                      onClick={() => {
                        setSelected(name);
                        setResult(null);
                        setError("");
                      }}
                      className={`rounded-full border px-3.5 py-1.5 text-sm transition-all ${
                        selected === name
                          ? "border-orange-400/60 bg-orange-500/15 text-orange-100 shadow-[0_0_16px_-4px_rgba(255,122,47,0.6)]"
                          : "border-white/10 text-zinc-400 hover:border-white/20 hover:text-white"
                      }`}
                    >
                      {SHORT_NAMES[name] ?? name}
                    </button>
                  ))}
            </div>
          </div>

          {selected && scenarios[selected] && (
            <p className="text-sm leading-relaxed text-zinc-500">{scenarios[selected].description}</p>
          )}

          <button
            onClick={analyse}
            disabled={!selected || running}
            className="group mt-auto flex items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-orange-500 to-rose-500 px-5 py-3 text-sm font-semibold text-white shadow-[0_8px_30px_-8px_rgba(255,122,47,0.7)] transition-all hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {running ? <Loader2 className="h-4 w-4 animate-spin" /> : <Wand2 className="h-4 w-4" />}
            {running ? "Analysing…" : "Analyse payment"}
          </button>
        </div>

        {/* Output side */}
        <div className="min-h-[340px] p-6" aria-live="polite">
          {running ? (
            <div className="flex h-full flex-col justify-center gap-3">
              {THINKING_STEPS.map((s, i) => (
                <div key={s} className={`flex items-center gap-3 text-sm transition-opacity ${i <= step ? "opacity-100" : "opacity-25"}`}>
                  {i < step ? (
                    <ShieldCheck className="h-4 w-4 text-emerald-400" />
                  ) : i === step ? (
                    <Loader2 className="h-4 w-4 animate-spin text-orange-400" />
                  ) : (
                    <span className="h-4 w-4 rounded-full border border-white/15" />
                  )}
                  <span className={i === step ? "text-white" : "text-zinc-400"}>{s}</span>
                </div>
              ))}
              {slow && (
                <p className="mt-3 rounded-lg border border-white/[0.06] bg-white/[0.02] px-3 py-2 text-xs text-zinc-500">
                  Waking the serverless model and database. The first request after a quiet spell takes ~30 s; after
                  that it answers in well under a second.
                </p>
              )}
            </div>
          ) : error ? (
            <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
              <p className="text-sm text-rose-300">{error}</p>
              <button onClick={analyse} className="flex items-center gap-1.5 text-sm text-zinc-400 hover:text-white">
                <RefreshCw className="h-3.5 w-3.5" /> Try again
              </button>
            </div>
          ) : result && t ? (
            <div className="flex animate-fade-in flex-col gap-5">
              <div className="flex items-center gap-5">
                <RiskRing score={result.risk_score} color={t.ring} />
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold tracking-wide ${t.chip}`}>{result.action}</span>
                    <span className={`text-sm font-medium ${t.text}`}>{humanize(result.risk_level.toLowerCase())} risk</span>
                  </div>
                  {result.top_attack_family && result.risk_level.toUpperCase() !== "LOW" && (
                    <p className="mt-2 text-sm text-zinc-400">
                      Closest attack pattern: <span className="text-white">{humanize(result.top_attack_family)}</span>{" "}
                      <span className="text-zinc-500">({Math.round(result.top_attack_probability * 100)}%)</span>
                    </p>
                  )}
                  {elapsed !== null && <p className="mt-1 text-xs text-zinc-600">Decided in {elapsed.toFixed(2)} s</p>}
                </div>
              </div>

              {result.llm_analysis?.fraud_explanation && (
                <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-4">
                  <p className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-widest text-zinc-500">
                    <BrainCircuit className="h-3.5 w-3.5 text-violet-300" /> Model reasoning
                  </p>
                  <p className="text-sm leading-relaxed text-zinc-200">
                    <Typewriter text={result.llm_analysis.fraud_explanation} />
                  </p>
                </div>
              )}

              {drivers.length > 0 && (
                <div className="space-y-2">
                  <p className="text-[11px] font-medium uppercase tracking-widest text-zinc-500">What moved the score</p>
                  {drivers.map(d => {
                    const up = d.shap_value > 0;
                    return (
                      <div key={d.feature} className="flex items-center gap-3 text-sm">
                        <span className="w-44 shrink-0 truncate text-zinc-300">{featureName(d.feature)}</span>
                        <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-white/[0.05]">
                          <div
                            className={`h-full rounded-full ${up ? "bg-gradient-to-r from-orange-500 to-rose-400" : "bg-emerald-400/70"}`}
                            style={{ width: `${(Math.abs(d.shap_value) / maxShap) * 100}%` }}
                          />
                        </div>
                        <span className={`w-14 text-right text-xs tabular-nums ${up ? "text-rose-300" : "text-emerald-300"}`}>
                          {up ? "raises" : "lowers"}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}

              <Link href="/dashboard" className="group flex items-center gap-1.5 text-sm text-orange-300 hover:text-orange-200">
                Tweak the signals in the dashboard
                <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" />
              </Link>
            </div>
          ) : (
            <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
              <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-white/10 bg-white/[0.03]">
                <Sparkles className="h-5 w-5 text-orange-300" />
              </div>
              <p className="max-w-xs text-sm text-zinc-500">
                The model&apos;s verdict, its reasoning and the signals behind it will appear here.
              </p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

const pillars = [
  {
    icon: Wand2,
    title: "Generate",
    body: "A GenAI attacker synthesises 16 families of payment fraud, from scam calls to mule networks, so the defence trains on tomorrow's attacks.",
  },
  {
    icon: ShieldCheck,
    title: "Detect",
    body: "Every payment is scored before authorisation and explained with SHAP: a verdict an analyst can check, not a black box.",
  },
  {
    icon: BrainCircuit,
    title: "Learn",
    body: "Analyst verdicts feed back in. One click queues a retrain, and the improved model goes live without a redeploy.",
  },
];

export default function Landing() {
  return (
    <PageShell>
      <main>
        {/* Hero */}
        <section className="relative">
          <div className="ai-grid absolute inset-0" aria-hidden />
          <div className="relative mx-auto max-w-6xl px-5 pb-16 pt-20 text-center md:pt-28">
            <span className="glass inline-flex items-center gap-2 rounded-full px-3.5 py-1.5 text-xs text-zinc-300">
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 shadow-[0_0_8px_#34d399]" />
              Live on AWS · a real model, answering in real time
            </span>
            <h1 className="mx-auto mt-7 max-w-4xl text-5xl font-semibold leading-[1.05] tracking-tight text-white md:text-7xl">
              Catch the fraud
              <br />
              <span className="gradient-text">before the money moves.</span>
            </h1>
            <p className="mx-auto mt-6 max-w-2xl text-lg leading-relaxed text-zinc-400">
              Chakravyuh generates AI-powered payment attacks, scores every payment before it&apos;s authorised, explains
              why, and learns from every analyst decision.
            </p>
            <div className="mt-9 flex flex-wrap items-center justify-center gap-3">
              <a
                href="#try"
                className="group flex items-center gap-2 rounded-xl bg-white px-5 py-3 text-sm font-semibold text-black transition-colors hover:bg-zinc-200"
              >
                Try the live model <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-0.5" />
              </a>
              <Link
                href="/dashboard"
                className="glass rounded-xl px-5 py-3 text-sm font-semibold text-white transition-colors hover:bg-white/[0.06]"
              >
                Open dashboard
              </Link>
            </div>
          </div>
        </section>

        {/* Live demo */}
        <section id="try" className="mx-auto max-w-5xl scroll-mt-24 px-5 pb-24">
          <LiveDemo />
        </section>

        {/* Pillars */}
        <section className="mx-auto max-w-6xl px-5 pb-24">
          <div className="grid gap-4 md:grid-cols-3">
            {pillars.map(({ icon: Icon, title, body }) => (
              <div key={title} className="glass group rounded-2xl p-6 transition-colors hover:bg-white/[0.04]">
                <div className="mb-4 flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-orange-500/20 to-violet-500/20 ring-1 ring-white/10">
                  <Icon className="h-5 w-5 text-orange-200" />
                </div>
                <h3 className="text-lg font-semibold text-white">{title}</h3>
                <p className="mt-2 text-sm leading-relaxed text-zinc-400">{body}</p>
              </div>
            ))}
          </div>
        </section>

        {/* Deployment teaser */}
        <section className="mx-auto max-w-6xl px-5 pb-24">
          <Link
            href="/deployment"
            className="gradient-border glass group flex flex-col items-start justify-between gap-6 rounded-2xl p-7 transition-colors hover:bg-white/[0.04] md:flex-row md:items-center"
          >
            <div className="flex items-start gap-4">
              <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-white/[0.04] ring-1 ring-white/10">
                <Cloud className="h-5 w-5 text-orange-300" />
              </div>
              <div>
                <h3 className="text-lg font-semibold text-white">Serverless on AWS, about $1 a month</h3>
                <p className="mt-1 text-sm text-zinc-400">
                  Lambda, Aurora PostgreSQL, SQS, S3, CloudWatch and Upstash Redis, all created by one Terraform command.
                  See how it fits together.
                </p>
              </div>
            </div>
            <span className="flex shrink-0 items-center gap-1.5 text-sm font-medium text-orange-300">
              View the architecture <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-0.5" />
            </span>
          </Link>
        </section>
      </main>
    </PageShell>
  );
}
