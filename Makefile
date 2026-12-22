.PHONY: install test lint data graph attack deploy-data plan deploy destroy loadtest

install:
	uv sync

test:
	uv run pytest

lint:
	uv run ruff check src tests

SEED ?= 42
OUTPUT_DIR ?= data/generated/stage1
STAGE2_OUTPUT_DIR ?= data/generated/stage2
ATTACK_OUTPUT_DIR ?= data/generated/attacks
N_CONSUMERS ?=
N_MERCHANTS ?=
ATTACK ?= scam_induced_push
INTENSITY ?= medium

data:
	uv run python -m src.generators.dataset --seed $(SEED) --output-dir $(OUTPUT_DIR) $(if $(N_CONSUMERS),--n-consumers $(N_CONSUMERS),) $(if $(N_MERCHANTS),--n-merchants $(N_MERCHANTS),)

graph:
	uv run python -m src.dataset.stage2 --input-dir $(OUTPUT_DIR) --output-dir $(STAGE2_OUTPUT_DIR)

attack:
	uv run python -m src.attacks.cli --attack $(ATTACK) --seed $(SEED) --baseline-dir $(STAGE2_OUTPUT_DIR) --output-dir $(ATTACK_OUTPUT_DIR)/$(ATTACK) --intensity $(INTENSITY)

# --- AWS (infra/, Terraform) -------------------------------------------------
# One-time: cp infra/terraform.tfvars.example infra/terraform.tfvars and fill in.

deploy-data:
	uv run python -m scripts.build_deploy_data

plan: deploy-data
	terraform -chdir=infra init -input=false
	terraform -chdir=infra plan

deploy: deploy-data
	terraform -chdir=infra init -input=false
	terraform -chdir=infra apply

destroy:
	terraform -chdir=infra destroy

PROFILE ?= load
loadtest:
	BASE_URL=$${BASE_URL:-$$(terraform -chdir=infra output -raw api_url)} PROFILE=$(PROFILE) k6 run loadtest/api.js
