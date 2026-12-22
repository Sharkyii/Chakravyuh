# Chakravyuh

**A fraud-detection system that attacks itself to get better.**

**Live demo:** *coming soon* <!-- TODO: replace with the CloudFront URL once the deploy finishes -->

Chakravyuh generates realistic payment fraud and trains a model to catch it. It
then studies what the model missed and generates new fraud aimed at exactly
those blind spots, retrains, and repeats. It runs end to end: from a simulated
payment world, through an XGBoost detector with explanations, to a web app for
analysts deployed serverless on AWS.

It started as an entry for the Mastercard Innovation Challenge 2026. Since then
it has become a full system, with a database, a background retraining queue,
monitoring, load tests and infrastructure as code.

> The name comes from the Mahabharata: the *chakravyuh* is a battle formation
> that keeps closing in on anyone who enters it. That is the idea here. Every
> round, the defence tightens around the attacks that got through.

---

## Why this project exists

Most fraud-detection demos follow the same script: invent some fraud, train a
model on it, report 99% accuracy. That number means little, because a model is
always good at catching the exact fraud it was trained on.

The question a real bank cares about is harder: **what fraud will this model
*not* see coming?** This project is built around that question.

```mermaid
flowchart LR
    A[Simulate realistic<br/>payment fraud] --> B[Detector scores it]
    B --> C{What slipped through?}
    C -->|blind spot found| D[Generate harder fraud<br/>aimed at that gap]
    D --> B
    C -.->|retrain| E[Stronger detector]
    E --> B
```

---

## How I approached it

### 1. Derive the attacks instead of guessing them

I didn't brainstorm a list of "fraud types". I broke each Indian payment rail
(cards, UPI, IMPS/NEFT/RTGS, wallets, BNPL, mandates) into its lifecycle steps:
initiate, authenticate, authorise, settle, dispute. At every step I asked
*who is trusting whom, and what actually verifies it?*

Each check got a strength rating, from cryptographic (V3) down to "nothing checks
this" (V0). The fraud clusters where verification is weakest. That process
produced 58 attack patterns, which I grouped into **16 attack families** to
simulate.

The most useful finding: **the UPI PIN proves the wrong thing.** It proves that
someone with the PIN pressed the keys on the right phone. It says nothing about
whether that person was being coerced over a phone call at the time. Scams like
"digital arrest" leave every normal signal looking fine: right device, right
PIN, right location. UPI payments also can't be reversed, so detection has to
happen *before* the payment goes through, in well under a second. That single
constraint shaped the model choice, the features and the latency budget.

I also checked the research against current sources and fixed what was wrong.
P2P collect requests were discontinued in October 2025, one loss statistic was
overstated, and some NPCI/RBI limits were out of date. All of these were
corrected with dated sources ([docs/research/](docs/research/)).

### 2. Build a believable world first, then hide fraud in it

If the normal traffic is unrealistic, fraud is trivially easy to spot, so the
background traffic matters more than the attacks. The generator creates a full
population of people, devices and merchants, then months of ordinary payments:
salaries, groceries, rent, paying friends. All of it follows calibrated
distributions and is checked against public fraud datasets (IEEE-CIS, PaySim,
BankSim, ULB).

The fraud is then injected **as campaigns**, behaving the way each scam really
plays out. A digital-arrest campaign, for example, looks like this:

- 3–10 UPI payments from the victim's own phone, a few minutes apart.
- Each payment is larger than the last.
- The first goes to a beneficiary added two minutes earlier.
- A phone call is active the whole time.

**Labels are written at the moment the fraud is generated**, into a separate
table the model never sees as input. For every fraud campaign I also generate
**innocent lookalikes**: genuine payments with the same shape. These force the
model to learn the *combination* of signals that means coercion, not "large
payment = fraud".

One schema rule applies throughout: a field exists only if a real bank would
have it **at the moment of scoring**. No hindsight.

### 3. Make sure the model learns fraud, not my code

When you write the fraud yourself, the model can learn quirks of your generator
instead of the fraud. That happened three times:

| What the model found | The bug behind it |
|---|---|
| "This network ID means fraud" | Every attack row had the same hardcoded IP network (ASN) |
| "This exact payer/payee pair means fraud" | Lookalikes were near-copies of the fraud rows |
| "A brand-new pair hammered repeatedly means fraud" | Campaigns that should look normal didn't |

I caught each one by asking *"why is this suspiciously perfect?"* and checking
which features the model leaned on. Training now has automatic guards: it drops
any feature whose missingness or value range alone gives the label away.

### 4. Pick the model by evidence

Logistic Regression, Random Forest and XGBoost were compared on the same data
split. Logistic Regression scored about 0.64 PR-AUC against about 0.999 for both
tree models. That gap confirms that scam detection is about **interactions**
(screen share + live call + new beneficiary together), which a linear model
can't express.

I chose XGBoost over the near-tied Random Forest for production reasons: it is
faster at inference, handles extreme class imbalance natively, has better
probability estimates for fixed false-positive thresholds, and has fast SHAP
explanations. The full write-up is in [docs/model-choice.md](docs/model-choice.md).

### 5. Close the loop and measure it

After training, the system reads the model's feature importances. Any feature
the model relies on heavily (above 10%) becomes a target: the next batch of
adversarial attacks is generated specifically to hide it. Then the model
retrains. This runs automatically, with no manual step
([docs/closed-loop.md](docs/closed-loop.md)).

The attacks escalate across three generations:

| Generation | What the attacks do |
|---|---|
| **Gen 3** | Hide the model's top features |
| **Gen 4** | Hide some features while exposing others, forcing trade-offs |
| **Gen 5** | Blend several attack families into one campaign |

Each generation trains in rising difficulty levels and keeps a sample of
earlier generations' attacks, so the model doesn't forget old defences. A
cross-generation check guards every retrain against regression. It has already
caught a real one, where Gen 3 evasion jumped from 34% to 43%.

### 6. Make every decision explainable

A score alone is useless to a fraud analyst. Every decision comes with its top
SHAP features ("a call was active", "the beneficiary was added 90 seconds ago")
and an optional plain-English note written by an LLM, with a cost cap and a
template fallback. Analysts can mark a decision right or wrong, and those
verdicts feed back into retraining. Over time, real human-confirmed labels can
replace synthetic ones.

---

## Results

These are from the current model, on a time-based held-out test set:

| Metric | Result |
|---|---|
| PR-AUC | 0.9999 |
| Recall at 0.1% false-positive rate | **99.2%** (precision 96.4%) |
| Recall at 1% false-positive rate | 99.9% |
| Held-out family (never seen in training) | **1,537 / 1,537 caught** |
| Cross-generation evasion (Gen 3 / 4 / 5) | 3.0% / 0.0% / 0.0% (target under 5%) |

Recall at a fixed, very low false-positive rate is the number that matters
here. A bank can only review so many false alarms.

**These numbers come from synthetic data, and they mean the model is very good
in a world I built.** It hasn't yet been proven on real payments. Three things
work against the numbers being just an echo of my generator:

- The attacks are derived from documented scam mechanics.
- The background traffic is validated against public datasets.
- One attack family is held out of training entirely.

One known gap: the innocent lookalikes are still easier to separate than real
hard negatives would be. This is documented in
[stage5/validation/](stage5/validation/LOOKALIKE_FIDELITY_FINDING.md).

---

## The product

### The web app

A Next.js analyst portal backed by a FastAPI service:

- **Risk Scoring Studio:** score a transaction live and see why it was flagged.
- **Closed-loop dashboard:** the detector's real numbers, generation by
  generation.
- **Attack graph explorer:** see how each attack moves through a payment's
  lifecycle.
- **Analyst feedback:** confirm or overturn decisions and trigger a retrain.
- **Attack playground:** generate a fresh fraud campaign and watch it get
  scored.
- **PayPal sandbox checkout:** put a live-looking transaction through the
  scorer.

### The infrastructure: serverless on AWS, all in Terraform

```
Browser ─► CloudFront ─► S3                      (static Next.js)
   │
   └─────► Lambda Function URL ─► API Lambda     (FastAPI in a container)
                                    │   │   │
           Upstash Redis ◄──────────┘   │   └─► SQS FIFO ─► Worker Lambda (retrains)
           (rate limiting)              │          │ fails 3×      │
                                        ▼          ▼               ▼
                          Aurora Serverless PostgreSQL ◄─ DLQ   S3 versioned models
                          (transactions, verdicts, jobs, model versions)

           CloudWatch: logs, custom metrics, alarms → email, dashboard
```

| Piece | Why I chose it |
|---|---|
| **Lambda (container image)** | Runs the same FastAPI image as local development, and costs nothing when idle |
| **Aurora Serverless v2 + RDS Data API** | Real PostgreSQL that pauses to $0. The Data API means no VPC or NAT gateway, which alone would cost about $30/month |
| **SQS FIFO + worker Lambda + dead-letter queue** | Retraining takes minutes, so it runs in the background, one job at a time. Failed jobs are kept and raise an alarm |
| **S3 model versions** | The worker publishes a new model, and every API instance picks it up within 30 seconds, with no redeploy |
| **Upstash Redis** | A rate limit shared across all Lambda instances. If Redis goes down, requests still go through and an alarm fires |
| **CloudWatch** | Logs, metrics, alarms and a dashboard, all defined in code |

The whole stack costs **about $1/month** while idle, and `make destroy` takes
it to zero.

### Engineering hygiene

- **Reproducible:** every generator is seeded, so `SEED=42` produces
  byte-identical data every time.
- **Tested:** 126 Python tests across every stage, a PostgreSQL service in CI,
  and Playwright end-to-end tests for the portal.
- **Load-tested:** k6 profiles for smoke, load and stress
  ([loadtest/](loadtest/)).
- **CI:** lint, tests, data and schema validation, frontend build, Playwright
  and `terraform validate` on every push
  ([.github/workflows/ci.yml](.github/workflows/ci.yml)).
- **Pinned dependencies** with `uv`, plus Dependabot.

---

## Tech stack

| Area | Tools |
|---|---|
| Data and ML | Python 3.11, NumPy, pandas, PyArrow, scikit-learn, XGBoost, SHAP |
| Backend | FastAPI, PostgreSQL (psycopg / RDS Data API), boto3 |
| Frontend | Next.js 15, React 19, TypeScript, Tailwind, React Flow, Framer Motion |
| LLM notes (optional) | Gemini / Claude, with a cost limiter and template fallback |
| Infrastructure | AWS Lambda, Aurora Serverless v2, SQS, S3, CloudFront, CloudWatch, Upstash Redis, Terraform, Docker |
| Quality | pytest, ruff, Playwright, k6, GitHub Actions |

---

## Run it yourself

You'll need Python 3.11+, [`uv`](https://docs.astral.sh/uv/) and Docker.

**Run the whole app locally** (PostgreSQL, the API on `:8000`, the portal on
`:3000`):

```bash
docker compose up --build
```

**Generate data and train from scratch:**

```bash
uv sync
make data SEED=42        # population and normal payments
make graph               # payment-relationship graph
make attack ATTACK=scam_induced_push INTENSITY=medium   # inject one attack family

uv run python -m stage5.training.generate_training_data   # all 16 families plus lookalikes
uv run python -m stage5.training.train_fraud_model        # several minutes
uv run python -m stage5.training.train_attack_classifier

make test && make lint
```

**Deploy to your own AWS account:**

```bash
cp infra/terraform.tfvars.example infra/terraform.tfvars   # add your Upstash credentials
make deploy
```

The full deployment guide is in [docs/deployment.md](docs/deployment.md).

---

## Project map

| Folder | What's inside |
|---|---|
| [`src/schema/`](src/schema) | The seven-table data model (transactions, parties, merchants, mandates, disputes, graph edges, labels) |
| [`src/generators/`](src/generators) | The synthetic population and normal payment traffic |
| [`src/graph/`](src/graph) | The payer → payee relationship graph |
| [`src/attacks/`](src/attacks) | The 16 attack-family generators |
| [`src/dataset/`](src/dataset), [`src/validation/`](src/validation) | Time-based splits, leakage checks, fidelity validation |
| [`stage5/features/`](stage5/features) | 73 decision-time features |
| [`stage5/training/`](stage5/training) | Model training, curriculum retraining, the closed loop |
| [`stage5/adversarial/`](stage5/adversarial) | Gen 3–5 adversarial attack generators |
| [`stage5/human_loop/`](stage5/human_loop) | Analyst notes, feedback store, cost limiter |
| [`web/`](web) | FastAPI service, retrain worker, model sync, Next.js portal |
| [`infra/`](infra) | Terraform for the AWS deployment |
| [`docs/`](docs) | Design reasoning, attack catalogue, model choice, closed-loop results |

**Where to start reading:**
- [`PROPOSAL.md`](PROPOSAL.md): the phase-by-phase story, including the dead
  ends.
- [`docs/attack-catalogue.md`](docs/attack-catalogue.md): all 16 attack
  families and the reasoning behind each.
- [`docs/closed-loop.md`](docs/closed-loop.md): the self-improvement loop, with
  measured numbers.

---

## What I'd do next

- **Make the lookalikes harder:** give them realistic behavioural history, so
  they are genuinely difficult negatives.
- **Shadow-test on real traffic:** run the model alongside a live system on
  authorised, anonymised data to measure how well the synthetic training
  transfers.
- **Route the undetectable families elsewhere:** first-party disputes and
  insider abuse can't be detected at transaction time by design. They need
  post-settlement detection.

---

## Credits

Built by **Sneh Kansagara** with **Priyanshu Jha**.

All data is synthetic. No real cardholders, no personal data, nothing that ever
touched a real payment system.

MIT licensed. See [`LICENSE`](LICENSE).
