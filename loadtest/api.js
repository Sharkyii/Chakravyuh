// k6 load test for the Chakravyuh API.
//
//   BASE_URL=$(terraform -chdir=infra output -raw api_url) k6 run loadtest/api.js
//   make loadtest                      # same, BASE_URL taken from Terraform
//   PROFILE=smoke k6 run loadtest/api.js
//
// Profiles: smoke (1 VU, 30s), load (ramps to 8 VUs), stress (ramps to 20).
//
// Two things shape the results on AWS:
// - /api/analyze is rate limited per client IP (default 30/min, shared in
//   Upstash). All k6 VUs share one IP, so most analyze calls past the budget
//   get 429. Those are counted separately (rate_limited) and are not errors.
//   To load the scoring path itself, raise rate_limit_max_requests in
//   infra/terraform.tfvars for the test and re-apply.
// - New AWS accounts can run 10 Lambda instances at once in total; past
//   that, Lambda throttles. That shows up as 5xx/throttles in the dashboard.

import http from "k6/http";
import { check, sleep } from "k6";
import { Counter, Rate, Trend } from "k6/metrics";

const BASE_URL = (__ENV.BASE_URL || "http://localhost:8000").replace(/\/$/, "");
const PROFILE = __ENV.PROFILE || "load";

const PROFILES = {
  smoke: [
    { duration: "5s", target: 1 },
    { duration: "25s", target: 1 },
  ],
  load: [
    { duration: "1m", target: 8 },
    { duration: "3m", target: 8 },
    { duration: "30s", target: 0 },
  ],
  stress: [
    { duration: "1m", target: 10 },
    { duration: "2m", target: 20 },
    { duration: "2m", target: 20 },
    { duration: "30s", target: 0 },
  ],
};

const rateLimited = new Counter("rate_limited");
const serverErrors = new Rate("server_errors");
const analyzeLatency = new Trend("analyze_latency", true);

export const options = {
  scenarios: {
    api: { executor: "ramping-vus", startVUs: 0, stages: PROFILES[PROFILE], gracefulRampDown: "30s" },
  },
  thresholds: {
    // 429 is an expected answer, not a failure.
    http_req_failed: ["rate<0.01"],
    server_errors: ["rate<0.01"],
    "http_req_duration{endpoint:scenarios}": ["p(95)<1000"],
    "analyze_latency": ["p(95)<3000"],
  },
};

http.setResponseCallback(http.expectedStatuses({ min: 200, max: 399 }, 429));

export function setup() {
  const res = http.get(`${BASE_URL}/api/scenarios`, { tags: { endpoint: "scenarios" } });
  if (res.status !== 200) {
    throw new Error(`GET /api/scenarios returned ${res.status}: is BASE_URL right? (${BASE_URL})`);
  }
  const scenarios = Object.values(res.json()).map((s) => s.txn);
  if (scenarios.length === 0) throw new Error("no scenarios returned");
  return { scenarios };
}

export default function (data) {
  const session = `k6-${__VU}`;

  const list = http.get(`${BASE_URL}/api/scenarios`, { tags: { endpoint: "scenarios" } });
  check(list, { "scenarios 200": (r) => r.status === 200 });
  serverErrors.add(list.status >= 500);

  const txn = data.scenarios[Math.floor(Math.random() * data.scenarios.length)];
  const res = http.post(`${BASE_URL}/api/analyze`, JSON.stringify({ transaction: txn }), {
    headers: { "Content-Type": "application/json", "X-Session-Id": session },
    tags: { endpoint: "analyze" },
    timeout: "60s",
  });
  serverErrors.add(res.status >= 500);

  if (res.status === 429) {
    rateLimited.add(1);
    check(res, { "429 has Retry-After": (r) => !!r.headers["Retry-After"] });
  } else {
    analyzeLatency.add(res.timings.duration);
    check(res, {
      "analyze 200": (r) => r.status === 200,
      "has risk score": (r) => r.status === 200 && typeof r.json("risk_score") === "number",
    });
  }

  sleep(1);
}
