"use client";

import { useEffect, useState } from "react";
import {
  Bell,
  BrainCircuit,
  Container,
  Database,
  Gauge,
  Globe,
  HardDrive,
  Inbox,
  KeyRound,
  Activity,
  Server,
  ShieldAlert,
  Terminal,
  type LucideIcon,
} from "lucide-react";
import { PageShell, REPO_URL } from "@/components/site/SiteChrome";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

type Kind = "entry" | "compute" | "data" | "queue" | "ops";

const KIND_STYLE: Record<Kind, { stroke: string; fill: string; label: string }> = {
  entry: { stroke: "#a1a1aa", fill: "rgba(161,161,170,0.08)", label: "Entry" },
  compute: { stroke: "#ff7a2f", fill: "rgba(255,122,47,0.10)", label: "Compute" },
  data: { stroke: "#b17bff", fill: "rgba(177,123,255,0.10)", label: "Data" },
  queue: { stroke: "#f0568c", fill: "rgba(240,86,140,0.10)", label: "Messaging" },
  ops: { stroke: "#38bdf8", fill: "rgba(56,189,248,0.09)", label: "Operations" },
};

interface ServiceNode {
  id: string;
  label: string;
  sub: string;
  x: number;
  y: number;
  kind: Kind;
  icon: LucideIcon;
  what: string;
  config: string[];
  cost: string;
}

const W = 170;
const H = 58;

const NODES: ServiceNode[] = [
  {
    id: "browser", label: "Browser", sub: "anyone with the link", x: 20, y: 236, kind: "entry", icon: Globe,
    what: "Loads the website and calls the API at the same HTTPS address, so there's no CORS setup and nothing else to host.",
    config: ["One public URL for the site and the API", "HTTPS from AWS, no certificate to manage"],
    cost: "Free",
  },
  {
    id: "api", label: "API Lambda", sub: "FastAPI + website", x: 250, y: 236, kind: "compute", icon: Server,
    what: "The FastAPI backend and the Next.js site (a static export) in one container image, served through a public Lambda Function URL. It scores payments, explains them, records verdicts and queues retrains.",
    config: ["3 GB memory, 120 s timeout", "Lambda Web Adapter runs the normal uvicorn app", "Outside any VPC: no NAT gateway needed", "Scales to zero when idle"],
    cost: "Free tier (1M requests a month)",
  },
  {
    id: "ecr", label: "ECR", sub: "container image", x: 250, y: 60, kind: "ops", icon: Container,
    what: "Stores the Docker image both Lambdas run. Terraform rebuilds and pushes it only when a file that goes into it changes.",
    config: ["One image for the API and the worker", "Keeps the 10 most recent images", "Scanned for vulnerabilities on push"],
    cost: "~$0.30 a month (~3 GB)",
  },
  {
    id: "cloudwatch", label: "CloudWatch", sub: "logs · metrics · alarms", x: 250, y: 420, kind: "ops", icon: Activity,
    what: "Collects logs from both Lambdas, built-in and custom metrics (namespace Chakravyuh), 10 alarms and one dashboard.",
    config: ["Alarms: 5xx, errors, throttles, p95 latency", "Worker failures and dead-lettered jobs", "Rate-limiter errors, database CPU, capacity and connections"],
    cost: "Free tier",
  },
  {
    id: "sns", label: "SNS", sub: "alarm emails", x: 20, y: 420, kind: "ops", icon: Bell,
    what: "Sends alarm notifications to an email address set in Terraform.",
    config: ["One topic for all alarms", "Email subscription"],
    cost: "Free tier",
  },
  {
    id: "redis", label: "Upstash Redis", sub: "rate limit · outside AWS", x: 500, y: 60, kind: "data", icon: Gauge,
    what: "A per-IP sliding-window rate limit on /api/analyze, shared by every Lambda instance. Runs as one atomic Lua script per request.",
    config: ["30 requests per minute per IP", "Keys namespaced chakravyuh:ratelimit:*", "Fails open if unreachable, and an alarm fires"],
    cost: "Free plan",
  },
  {
    id: "aurora", label: "Aurora PostgreSQL", sub: "Serverless v2", x: 500, y: 180, kind: "data", icon: Database,
    what: "Stores every scored transaction, analyst verdicts, retrain jobs and model versions. Tables are created on first use.",
    config: ["PostgreSQL 17, 0 to 1 ACU", "Pauses after 5 idle minutes", "Private subnets: no public IP, no inbound access", "Reached through the RDS Data API over HTTPS, authorised by IAM"],
    cost: "$0 while paused, pennies for storage",
  },
  {
    id: "secrets", label: "Secrets Manager", sub: "database password", x: 760, y: 180, kind: "data", icon: KeyRound,
    what: "Holds the database password. RDS creates and manages it, and the Lambdas only get IAM permission to read it.",
    config: ["Managed by RDS: nobody ever sees the password", "Not stored in Terraform state"],
    cost: "$0.40 a month",
  },
  {
    id: "sqs", label: "SQS FIFO", sub: "retrain queue", x: 500, y: 330, kind: "queue", icon: Inbox,
    what: "Queues retrain jobs. FIFO ordering means only one retrain runs at a time.",
    config: ["Triggers the worker with batch size 1", "Visibility timeout longer than the worker's 15 min", "3 attempts, then the dead-letter queue"],
    cost: "Free tier",
  },
  {
    id: "worker", label: "Worker Lambda", sub: "retrains the model", x: 760, y: 330, kind: "compute", icon: BrainCircuit,
    what: "The same image with a different entry point. It retrains on analyst feedback, uploads the promoted model to S3 and marks it current in Postgres.",
    config: ["3 GB memory, 15 min timeout", "2 GB of /tmp for training data", "Only runs when a job is queued"],
    cost: "Free tier",
  },
  {
    id: "s3", label: "S3 models", sub: "versioned bucket", x: 500, y: 450, kind: "data", icon: HardDrive,
    what: "Every promoted model, stored under models/<version>/. API instances download the current one when it changes.",
    config: ["Versioning on", "All public access blocked"],
    cost: "Free tier",
  },
  {
    id: "dlq", label: "Dead-letter queue", sub: "failed jobs", x: 760, y: 450, kind: "queue", icon: ShieldAlert,
    what: "Retrain jobs that failed 3 times wait here for 14 days so they can be inspected or replayed. An alarm fires when one arrives.",
    config: ["14-day retention", "Alarm on any message"],
    cost: "Free tier",
  },
];

type Side = "l" | "r" | "t" | "b";
interface Edge {
  from: string;
  to: string;
  fs: Side;
  ts: Side;
  label: string;
  dashed?: boolean;
}

const EDGES: Edge[] = [
  { from: "browser", to: "api", fs: "r", ts: "l", label: "HTTPS" },
  { from: "ecr", to: "api", fs: "b", ts: "t", label: "image", dashed: true },
  { from: "api", to: "redis", fs: "r", ts: "l", label: "rate limit" },
  { from: "api", to: "aurora", fs: "r", ts: "l", label: "Data API" },
  { from: "api", to: "sqs", fs: "r", ts: "l", label: "queue retrain" },
  { from: "api", to: "s3", fs: "r", ts: "l", label: "load model" },
  { from: "aurora", to: "secrets", fs: "r", ts: "l", label: "password" },
  { from: "sqs", to: "worker", fs: "r", ts: "l", label: "trigger" },
  { from: "worker", to: "aurora", fs: "t", ts: "b", label: "mark current" },
  { from: "worker", to: "dlq", fs: "b", ts: "t", label: "3 failures" },
  { from: "worker", to: "s3", fs: "l", ts: "r", label: "upload model" },
  { from: "api", to: "cloudwatch", fs: "b", ts: "t", label: "logs · metrics", dashed: true },
  { from: "cloudwatch", to: "sns", fs: "l", ts: "r", label: "alarms", dashed: true },
];

function anchor(n: ServiceNode, side: Side) {
  switch (side) {
    case "l": return { x: n.x, y: n.y + H / 2 };
    case "r": return { x: n.x + W, y: n.y + H / 2 };
    case "t": return { x: n.x + W / 2, y: n.y };
    case "b": return { x: n.x + W / 2, y: n.y + H };
  }
}

function edgePath(e: Edge) {
  const a = NODES.find(n => n.id === e.from)!;
  const b = NODES.find(n => n.id === e.to)!;
  const p = anchor(a, e.fs);
  const q = anchor(b, e.ts);
  const horizontal = e.fs === "l" || e.fs === "r";
  const k = horizontal ? Math.abs(q.x - p.x) * 0.5 : Math.abs(q.y - p.y) * 0.5;
  const c1 = horizontal ? { x: p.x + (e.fs === "r" ? k : -k), y: p.y } : { x: p.x, y: p.y + (e.fs === "b" ? k : -k) };
  const c2 = horizontal ? { x: q.x + (e.ts === "l" ? -k : k), y: q.y } : { x: q.x, y: q.y + (e.ts === "t" ? -k : k) };
  // Label sits at the curve's midpoint (t = 0.5 on the cubic).
  const mid = { x: (p.x + 3 * c1.x + 3 * c2.x + q.x) / 8, y: (p.y + 3 * c1.y + 3 * c2.y + q.y) / 8 };
  return { d: `M${p.x},${p.y} C${c1.x},${c1.y} ${c2.x},${c2.y} ${q.x},${q.y}`, mid };
}

function ArchitectureDiagram({ selected, onSelect }: { selected: string; onSelect: (id: string) => void }) {
  return (
    <svg viewBox="0 0 950 530" className="h-auto w-full" role="img" aria-label="Architecture diagram of the AWS deployment">
      <defs>
        <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M0,0 L10,5 L0,10 z" fill="#71717a" />
        </marker>
      </defs>

      {/* AWS boundary. Upstash sits inside it visually but is a separate service. */}
      <rect x="235" y="40" width="705" height="480" rx="18" fill="none" stroke="rgba(255,255,255,0.08)" strokeDasharray="4 6" />
      <text x="925" y="32" textAnchor="end" className="fill-zinc-500" fontSize="11" letterSpacing="1.5">
        AWS · ap-south-1
      </text>

      {EDGES.map(e => {
        const { d, mid } = edgePath(e);
        const active = e.from === selected || e.to === selected;
        return (
          <g key={`${e.from}-${e.to}`}>
            <path d={d} fill="none" stroke={active ? "#ff9a5c" : "#3f3f46"} strokeWidth={active ? 1.8 : 1.2} markerEnd="url(#arrow)"
              className={e.dashed ? undefined : "flow-edge"} strokeDasharray={e.dashed ? "3 5" : undefined} />
            <rect x={mid.x - e.label.length * 3.2 - 6} y={mid.y - 9} width={e.label.length * 6.4 + 12} height={18} rx={9} fill="#0D0D10" stroke="rgba(255,255,255,0.06)" />
            <text x={mid.x} y={mid.y + 3.5} textAnchor="middle" fontSize="10.5" className={active ? "fill-orange-200" : "fill-zinc-400"}>
              {e.label}
            </text>
          </g>
        );
      })}

      {NODES.map(n => {
        const s = KIND_STYLE[n.kind];
        const Icon = n.icon;
        const isSel = n.id === selected;
        return (
          <g key={n.id} onClick={() => onSelect(n.id)} className="cursor-pointer" role="button" aria-label={n.label}>
            <rect x={n.x} y={n.y} width={W} height={H} rx={12} fill={isSel ? s.fill.replace(/0\.\d+\)$/, "0.22)") : "#111114"}
              stroke={s.stroke} strokeOpacity={isSel ? 1 : 0.45} strokeWidth={isSel ? 1.6 : 1}
              style={isSel ? { filter: `drop-shadow(0 0 10px ${s.stroke}88)` } : undefined} />
            <foreignObject x={n.x + 12} y={n.y + 17} width={24} height={24}>
              <Icon className="h-6 w-6" style={{ color: s.stroke }} />
            </foreignObject>
            <text x={n.x + 46} y={n.y + 26} fontSize="13" fontWeight="600" className="fill-white">{n.label}</text>
            <text x={n.x + 46} y={n.y + 43} fontSize="10.5" className="fill-zinc-500">{n.sub}</text>
          </g>
        );
      })}
    </svg>
  );
}

function LiveStatus() {
  const [state, setState] = useState<{ ok: boolean | null; ms: number | null }>({ ok: null, ms: null });
  useEffect(() => {
    const started = performance.now();
    fetch(`${API_BASE_URL}/healthz`)
      .then(r => setState({ ok: r.ok, ms: Math.round(performance.now() - started) }))
      .catch(() => setState({ ok: false, ms: null }));
  }, []);
  const label = state.ok === null ? "Checking the API…" : state.ok ? `API online · ${state.ms} ms` : "API unreachable";
  const dot = state.ok === null ? "animate-pulse bg-amber-400" : state.ok ? "bg-emerald-400 shadow-[0_0_8px_#34d399]" : "bg-rose-400";
  return (
    <span className="glass inline-flex items-center gap-2 rounded-full px-3.5 py-1.5 text-xs text-zinc-300">
      <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
      {label}
    </span>
  );
}

const analyseFlow = [
  ["Request", "The browser sends POST /api/analyze to the Lambda Function URL: the same HTTPS address the site came from."],
  ["Rate limit", "Upstash Redis checks the caller's sliding window (30 a minute per IP) before any work is done."],
  ["Score", "FastAPI builds 75 payment, device and graph signals. XGBoost scores them and SHAP explains the score."],
  ["Record", "The transaction and verdict go into Aurora PostgreSQL through the RDS Data API. A paused database wakes on this call."],
  ["Respond", "Score, action and explanation go back to the browser. CloudWatch records the latency and any errors."],
];

const retrainFlow = [
  ["Verdicts", "Analysts confirm fraud or legitimate on reviewed payments. Each verdict is stored in Aurora."],
  ["Queue", "Trigger retrain records a job in Postgres and sends it to the SQS FIFO queue."],
  ["Train", "SQS invokes the worker Lambda. It retrains, uploads the model to S3 and marks it current."],
  ["Roll out", "Every API instance checks Postgres every 30 s and loads the new model from S3, with no redeploy."],
  ["Recover", "A job that fails 3 times moves to the dead-letter queue, and an alarm emails the team."],
];

const costRows: [string, string][] = [
  ["Aurora Serverless v2", "$0 compute while paused; storage is pennies"],
  ["Secrets Manager", "$0.40 / month"],
  ["ECR image storage", "~$0.30 / month"],
  ["RDS Data API", "$0.35 per million requests"],
  ["Lambda, SQS, S3, CloudWatch, SNS", "Free tier at demo traffic"],
  ["Upstash Redis", "Free plan"],
];

const terraformFiles: [string, string][] = [
  ["image.tf", "ECR repository; builds and pushes the image"],
  ["lambda.tf", "API and worker Lambdas, Function URL, IAM roles"],
  ["database.tf", "Aurora cluster, Data API access policy"],
  ["network.tf", "Private VPC and subnets for the database only"],
  ["queue.tf", "SQS FIFO retrain queue and dead-letter queue"],
  ["storage.tf", "Versioned S3 bucket for models"],
  ["monitoring.tf", "Log groups, 10 alarms, SNS, dashboard"],
];

function FlowCard({ title, steps }: { title: string; steps: string[][] }) {
  return (
    <div className="glass rounded-2xl p-6">
      <h3 className="text-lg font-semibold text-white">{title}</h3>
      <ol className="mt-5 space-y-4">
        {steps.map(([name, body], i) => (
          <li key={name} className="flex gap-4">
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-orange-500/25 to-violet-500/25 text-xs font-semibold text-orange-100 ring-1 ring-white/10">
              {i + 1}
            </span>
            <div>
              <p className="text-sm font-medium text-white">{name}</p>
              <p className="mt-0.5 text-sm leading-relaxed text-zinc-400">{body}</p>
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

export default function Deployment() {
  const [selected, setSelected] = useState("api");
  const node = NODES.find(n => n.id === selected)!;
  const style = KIND_STYLE[node.kind];
  const Icon = node.icon;

  return (
    <PageShell>
      <main className="mx-auto max-w-6xl px-5 pb-24">
        {/* Header */}
        <section className="pb-12 pt-16 md:pt-20">
          <LiveStatus />
          <h1 className="mt-6 max-w-3xl text-4xl font-semibold tracking-tight text-white md:text-6xl">
            How it&apos;s <span className="gradient-text">deployed</span>
          </h1>
          <p className="mt-5 max-w-2xl text-lg leading-relaxed text-zinc-400">
            Fully serverless on AWS. Nothing runs when nobody&apos;s using it, so the whole stack costs about $1 a month.
            One Terraform command creates all 42 resources.
          </p>
          <div className="mt-8 grid max-w-3xl grid-cols-2 gap-3 sm:grid-cols-4">
            {[
              ["42", "AWS resources"],
              ["1", "command to deploy"],
              ["~$1", "per month"],
              ["0", "servers to manage"],
            ].map(([n, l]) => (
              <div key={l} className="glass rounded-xl px-4 py-3">
                <p className="text-2xl font-semibold text-white">{n}</p>
                <p className="text-xs text-zinc-500">{l}</p>
              </div>
            ))}
          </div>
        </section>

        {/* Diagram */}
        <section className="gradient-border glass rounded-3xl p-4 md:p-6">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-3 px-1">
            <h2 className="text-sm font-medium uppercase tracking-widest text-zinc-400">Architecture</h2>
            <div className="flex flex-wrap gap-3">
              {(Object.keys(KIND_STYLE) as Kind[]).map(k => (
                <span key={k} className="flex items-center gap-1.5 text-xs text-zinc-500">
                  <span className="h-2 w-2 rounded-full" style={{ background: KIND_STYLE[k].stroke }} />
                  {KIND_STYLE[k].label}
                </span>
              ))}
            </div>
          </div>
          <div className="overflow-x-auto">
            <div className="min-w-[720px]">
              <ArchitectureDiagram selected={selected} onSelect={setSelected} />
            </div>
          </div>
          <p className="px-1 text-xs text-zinc-600">Click any service to see what it does.</p>

          <div key={node.id} className="mt-4 grid animate-fade-in gap-5 rounded-2xl border border-white/[0.06] bg-[#0D0D10]/80 p-5 md:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
            <div>
              <div className="flex items-center gap-3">
                <span className="flex h-9 w-9 items-center justify-center rounded-lg" style={{ background: style.fill, color: style.stroke }}>
                  <Icon className="h-5 w-5" />
                </span>
                <div>
                  <h3 className="text-base font-semibold text-white">{node.label}</h3>
                  <p className="text-xs text-zinc-500">{style.label}</p>
                </div>
              </div>
              <p className="mt-3 text-sm leading-relaxed text-zinc-300">{node.what}</p>
            </div>
            <div>
              <ul className="space-y-1.5">
                {node.config.map(c => (
                  <li key={c} className="flex gap-2 text-sm text-zinc-400">
                    <span className="mt-2 h-1 w-1 shrink-0 rounded-full" style={{ background: style.stroke }} />
                    {c}
                  </li>
                ))}
              </ul>
              <p className="mt-3 text-sm">
                <span className="text-zinc-500">Cost: </span>
                <span className="text-white">{node.cost}</span>
              </p>
            </div>
          </div>
        </section>

        {/* Flows */}
        <section className="mt-16">
          <h2 className="text-2xl font-semibold text-white">How everything is tied together</h2>
          <p className="mt-2 text-zinc-400">Two paths run through the system: scoring a payment, and learning from analysts.</p>
          <div className="mt-6 grid gap-4 md:grid-cols-2">
            <FlowCard title="When you press Analyse" steps={analyseFlow} />
            <FlowCard title="When an analyst retrains the model" steps={retrainFlow} />
          </div>
        </section>

        {/* Terraform + cost */}
        <section className="mt-16 grid gap-4 md:grid-cols-2">
          <div className="glass rounded-2xl p-6">
            <h3 className="flex items-center gap-2 text-lg font-semibold text-white">
              <Terminal className="h-5 w-5 text-orange-300" /> One command
            </h3>
            <div className="mt-4 rounded-xl border border-white/[0.06] bg-black/50 p-4 font-mono text-sm">
              <p className="text-zinc-500"># builds the image, creates everything, prints the URL</p>
              <p className="mt-1 text-zinc-200">
                <span className="text-orange-400">$</span> make deploy
              </p>
            </div>
            <ul className="mt-4 space-y-2">
              {terraformFiles.map(([file, desc]) => (
                <li key={file} className="flex gap-3 text-sm">
                  <a href={`${REPO_URL}/blob/main/infra/${file}`} target="_blank" rel="noreferrer" className="w-28 shrink-0 font-mono text-orange-200 hover:text-orange-100">
                    {file}
                  </a>
                  <span className="text-zinc-400">{desc}</span>
                </li>
              ))}
            </ul>
          </div>

          <div className="glass rounded-2xl p-6">
            <h3 className="text-lg font-semibold text-white">What it costs</h3>
            <p className="mt-1 text-sm text-zinc-500">ap-south-1 (Mumbai), at demo traffic.</p>
            <div className="mt-4 divide-y divide-white/[0.06]">
              {costRows.map(([svc, cost]) => (
                <div key={svc} className="flex items-baseline justify-between gap-4 py-2.5 text-sm">
                  <span className="text-zinc-300">{svc}</span>
                  <span className="text-right text-zinc-400">{cost}</span>
                </div>
              ))}
              <div className="flex items-baseline justify-between pt-3 text-sm">
                <span className="font-semibold text-white">Total</span>
                <span className="gradient-text text-lg font-semibold">≈ $1 / month</span>
              </div>
            </div>
            <p className="mt-4 text-xs leading-relaxed text-zinc-500">
              The first request after a quiet spell takes ~30 s while the Lambda starts and the database resumes. That&apos;s
              the trade-off for paying nothing while idle.
            </p>
          </div>
        </section>
      </main>
    </PageShell>
  );
}
