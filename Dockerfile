# The Next.js frontend as a static export (it has no server routes). The API
# serves it from web/static, so on AWS the site and the API share one HTTPS
# Function URL and the frontend calls the API with same-origin paths.
FROM node:24-slim AS web
WORKDIR /web
COPY web/next-app/package.json web/next-app/package-lock.json ./
RUN npm ci
COPY web/next-app/ ./
ENV NEXT_OUTPUT=export \
    NEXT_PUBLIC_API_BASE_URL=""
RUN npm run build

FROM python:3.11-slim AS base

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.11.26 /uv /uvx /usr/local/bin/

# AWS Lambda Web Adapter: on Lambda it turns invocations into HTTP requests
# to uvicorn below (API: Function URL requests; worker: SQS events as
# POST /events). Outside Lambda the extension is never started, so the same
# image runs unchanged under `docker compose`.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter /opt/extensions/lambda-adapter

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY stage5 ./stage5
COPY web ./web
COPY --from=web /web/out ./web/static
COPY data/generated/stage5/baseline/stage2 ./data/generated/stage5/baseline/stage2
COPY data/generated/stage5/combined ./data/generated/stage5/combined

# stage5.config.settings creates stage5/reports at import; on Lambda the
# image is read-only, so it has to exist already.
RUN mkdir -p stage5/reports

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    AWS_LWA_PORT=8000 \
    AWS_LWA_READINESS_CHECK_PATH=/healthz

EXPOSE 8000

CMD ["uvicorn", "web.api:app", "--host", "0.0.0.0", "--port", "8000"]
