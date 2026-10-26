PYTHON ?= python3
DOCKER ?= $(shell command -v docker || echo /usr/local/bin/docker)
PROGRAM ?= $(shell cat .local/program 2>/dev/null || echo local-lab)
PROFILE = $(if $(filter local-lab,$(PROGRAM)),lab,live)
COMPOSE = $(DOCKER) compose --env-file .local/secrets/stack.env --profile $(PROFILE)
PIN = 409ac92c0c3ee297cc74fbe0e5fdbe259168f42e

.PHONY: configure build pull up preflight provider-check approve run tick status test stop wordlists panel
wordlists:
	@test -d .local/wordlists/seclists || git clone --depth 1 https://github.com/danielmiessler/SecLists.git .local/wordlists/seclists
	@test -d .local/wordlists/nuclei-templates || git clone --depth 1 https://github.com/projectdiscovery/nuclei-templates.git .local/wordlists/nuclei-templates
	@find .local/wordlists -name .git -maxdepth 2 -type d -exec rm -rf {} + 2>/dev/null; echo "wordlists ready: seclists + nuclei-templates"
configure:
	$(PYTHON) scripts/configure.py --program $(PROGRAM)
pull:
	$(PYTHON) scripts/pull_base_images.py
build:
	test "$$(git -C .local/upstream/decepticon rev-parse HEAD)" = "$(PIN)"
	$(DOCKER) build -t bug-bounty-langgraph:409ac92 -f .local/upstream/decepticon/containers/langgraph.Dockerfile .local/upstream/decepticon
	$(DOCKER) build -t bug-bounty-litellm:409ac92 -f .local/upstream/decepticon/containers/litellm.Dockerfile .local/upstream/decepticon
	$(DOCKER) build -t bug-bounty-sandbox:409ac92 -f .local/upstream/decepticon/containers/sandbox.Dockerfile .local/upstream/decepticon
	$(DOCKER) build -t bug-bounty-sandbox-local:409ac92 -f deployment/sandbox.Dockerfile deployment
up:
	$(COMPOSE) up -d --no-build --pull never
preflight:
	$(PYTHON) scripts/preflight.py
provider-check:
	$(PYTHON) scripts/provider_check.py
approve:
	$(PYTHON) scripts/approve.py --program $(PROGRAM)
run:
	$(PYTHON) scripts/supervise.py run
tick:
	$(PYTHON) scripts/supervise.py tick
status:
	$(PYTHON) scripts/supervise.py status
	$(COMPOSE) ps
test:
	$(PYTHON) -m unittest discover -s tests -v
stop:
	$(PYTHON) scripts/service.py stop
	$(COMPOSE) stop
panel:
	$(PYTHON) scripts/panel.py $(PANEL_ARGS)
