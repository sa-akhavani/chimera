# Chimera. `make help` lists everything.

COMPOSE      := docker compose -f witnesses/compose.yaml
COMPOSE_HOST := $(COMPOSE) -f witnesses/compose.host.yaml
PROFILE      := all
VENV         := .venv
PY           := $(VENV)/bin/python
CHIMERA      := $(VENV)/bin/chimera

.DEFAULT_GOAL := help
.PHONY: help venv install test lint fmt up up-host down logs ps build build-host \
        check verify-contract fuzz brain-fetch brain-abnf clean clean-runs nuke

help: ## List make targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
	  | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# ---- python side ----------------------------------------------------------

venv: ## Create the virtualenv
	uv venv

install: venv ## Install chimera (editable) with dev extras
	uv pip install -e ".[dev]"

test: ## Run the test suite
	$(PY) -m pytest -q

lint: ## Ruff check
	$(VENV)/bin/ruff check chimera tests

fmt: ## Ruff format
	$(VENV)/bin/ruff format chimera tests
	$(VENV)/bin/ruff check --fix chimera tests

# ---- witness fleet ---------------------------------------------------------

build: ## Build every witness image (bridge networking)
	$(COMPOSE) --profile $(PROFILE) build

build-host: ## Build with host networking (use when the bridge driver is broken)
	$(COMPOSE_HOST) --profile $(PROFILE) build

up: build ## Start the fleet and verify the contract
	$(COMPOSE) --profile $(PROFILE) up -d
	@echo "waiting for witnesses to bind..."
	@sleep 6
	@$(MAKE) --no-print-directory check

up-host: build-host ## Start the fleet under host networking, then verify
	$(COMPOSE_HOST) --profile $(PROFILE) up -d
	@echo "waiting for witnesses to bind..."
	@sleep 6
	@$(MAKE) --no-print-directory check

down: ## Stop the fleet
	-$(COMPOSE) --profile $(PROFILE) down --remove-orphans
	-$(COMPOSE_HOST) --profile $(PROFILE) down --remove-orphans

ps: ## Fleet status
	@$(COMPOSE) --profile $(PROFILE) ps

logs: ## Tail fleet logs (S=<service> for one)
	$(COMPOSE) --profile $(PROFILE) logs -f --tail=80 $(S)

# ---- edges ------------------------------------------------------------------

EDGES := docker compose -f witnesses/compose.edges.yaml

edge-config: ## Generate edge configs from witnesses.yaml + edges.yaml
	$(PY) scripts/gen_edge_config.py

up-edges: edge-config ## Start the edge proxies (host networking)
	$(EDGES) up -d
	@echo "edges up. Enable them in witnesses/edges.yaml, then:"
	@echo "  $(CHIMERA) edges check"

down-edges: ## Stop the edge proxies
	$(EDGES) down --remove-orphans

edges: ## List configured edges and whether they are listening
	$(CHIMERA) edges check

check: ## One valid request to every witness; checks the contract
	$(CHIMERA) witnesses check

verify-contract: check ## Alias for check

# ---- campaigns ------------------------------------------------------------

fuzz: ## Run a campaign (C=<campaign.yaml>, N=<iterations>)
	$(CHIMERA) fuzz $(if $(C),-c $(C)) $(if $(N),-n $(N))

brain-fetch: ## Download the RFC corpus
	$(CHIMERA) brain fetch

brain-abnf: ## Show mechanically extracted ABNF (no API call)
	$(CHIMERA) brain abnf $(if $(T),-t $(T))

# ---- housekeeping ---------------------------------------------------------

clean: ## Remove build and cache artifacts
	find . -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
	rm -rf .pytest_cache .ruff_cache *.egg-info

clean-runs: ## Delete campaign databases (findings are LOST)
	@echo "This deletes every campaign database under runs/."
	@read -p "Type yes to confirm: " ans && [ "$$ans" = yes ] && rm -rf runs/ || echo "aborted"

nuke: down clean ## Stop the fleet, remove images and artifacts
	-docker images --filter=reference='chimera/*' -q | xargs -r docker rmi -f
