# Deployment (AWS)

Everything runs on AWS, serverless, and is created by Terraform in [`infra/`](../infra).

```
Browser ──► CloudFront ──► S3                     (Next.js static export)
   │
   └──────► Lambda Function URL ──► API Lambda    (FastAPI, container image)
                                      │  │  │
             Upstash Redis ◄──────────┘  │  └──► SQS retrain.fifo ──► Worker Lambda
             (rate limiting)             │              │ 3 failures      │
                                         ▼              ▼                 │
                              RDS PostgreSQL ◄──── DLQ (alarm)            │
                              transactions, verdicts,                     │
                              retrain jobs, model versions ◄──────────────┤
                                                                          ▼
                                                          S3 models/<version>/
CloudWatch: both Lambdas' logs, metrics, alarms (→ SNS email), dashboard
```

| Piece | What it does |
|---|---|
| **API Lambda** | The FastAPI app from the repo's `Dockerfile`, run through the AWS Lambda Web Adapter. Public HTTPS through a Function URL. |
| **PostgreSQL (RDS)** | Every scored transaction, analyst verdicts, retrain jobs and model versions. Tables are created on first connect ([`web/db.py`](../web/db.py)). Private subnets only. |
| **Upstash Redis** | Per-IP sliding-window rate limit on `/api/analyze`, shared by every Lambda instance. If Upstash is unreachable the API fails open and the `rate-limiter-errors` alarm fires. |
| **SQS + worker Lambda** | `POST /api/analyst/trigger-retrain` records a job and queues it. The worker (same image, `web/worker.py`) retrains, uploads the promoted model to S3 and marks it current. FIFO queue, so retrains run one at a time. After 3 failed attempts a job goes to the dead-letter queue. |
| **Model sync** | Each API instance checks Postgres for the current model version (every 30 s) and downloads it from S3 when it changes ([`web/model_store.py`](../web/model_store.py)). |
| **CloudWatch** | Log groups for both Lambdas, built-in and custom metrics (namespace `Chakravyuh`), alarms, and a dashboard. See [`infra/monitoring.tf`](../infra/monitoring.tf). |
| **Frontend** | `next build` as a static export, served from a private S3 bucket through CloudFront. |

## Deploy

Needs: AWS CLI logged in, Docker running, Terraform ≥ 1.6, Node 24, `uv`, and an
Upstash Redis database (REST URL and token from the Upstash console).

```bash
cp infra/terraform.tfvars.example infra/terraform.tfvars   # fill in Upstash, optional email/Gemini key
make deploy
```

`make deploy` generates the small datasets baked into the image, builds and
pushes the image to ECR, creates everything, builds the frontend against the
new API URL and uploads it. Rerun it after any code change: only what changed
is rebuilt. First run takes ~15 minutes (RDS and CloudFront are slow to create).

`terraform -chdir=infra output` prints the URLs (`web_url`, `api_url`,
`dashboard_url`). If you set `alarm_email`, confirm the subscription email
SNS sends you, or alarms won't reach you.

Terraform state is local (`infra/terraform.tfstate`, gitignored). It contains
the database password and Upstash token, so keep it private and backed up.

### Cost

Roughly **$60/month** idle in ap-south-1, mostly fixed:

- NAT gateway: ~$45 (the Lambdas sit in private subnets to reach the database, and need outbound internet for Upstash, Gemini and SQS)
- RDS db.t4g.micro + 20 GB: ~$15

Lambda, SQS, S3, CloudFront and CloudWatch cost little at demo traffic. Run
`make destroy` when you don't need it (set `protect_data = false` first;
see below).

### Tearing down

The database and model bucket are protected by default. To delete everything:

```bash
# in infra/terraform.tfvars
protect_data = false
```

then `terraform -chdir=infra apply` (to lift the protection) and `make destroy`.

## Load test

```bash
make loadtest                 # k6, profile "load": ramps to 8 virtual users
make loadtest PROFILE=smoke   # 1 user, 30 s
make loadtest PROFILE=stress  # ramps to 20 users
```

All k6 users come from one IP, so `/api/analyze` past the rate limit returns
429. The script counts those separately (`rate_limited`), not as failures. To
load the scoring path itself, raise `rate_limit_max_requests` for the test.
New AWS accounts can run only 10 Lambda instances at once. Ask for a higher
"Concurrent executions" quota in Service Quotas before stress testing.

## Local development

```bash
docker compose up --build
```

Runs Postgres, the API (on `localhost:8000`, using that Postgres) and the
frontend (`localhost:3000`). Without `DATABASE_URL`, e.g. `uv run uvicorn
web.api:app`, the API falls back to in-memory sessions and a local parquet
feedback file, and retrains run synchronously in the request. The rate
limiter uses Upstash only when `UPSTASH_REDIS_REST_URL`/`_TOKEN` are set.

## CI

`.github/workflows/ci.yml` runs Python lint and tests (with a Postgres
service for the database tests), data and schema validation, frontend
typecheck, lint and build, Playwright, and `terraform fmt`/`validate`.
CI does not deploy: deploys run from a machine with AWS credentials through
`make deploy`.
