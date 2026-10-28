PYTHON ?= python3
DOCKER ?= $(shell command -v docker || echo /usr/local/bin/docker)
JOB ?=
PROGRAM ?=
JOB_ARG = $(if $(JOB),--job $(JOB))
PROGRAM_ARG = $(if $(PROGRAM),--program $(PROGRAM))
COMPOSE = $(PYTHON) scripts/stack.py $(JOB_ARG)
PIN = 409ac92c0c3ee297cc74fbe0e5fdbe259168f42e

.PHONY: configure build pull up preflight provider-check approve run result status stack-stop test test-runtime stop wordlists panel
wordlists:
	@test -d .local/wordlists/seclists || git clone --depth 1 https://github.com/danielmiessler/SecLists.git .local/wordlists/seclists
	@test -d .local/wordlists/nuclei-templates || git clone --depth 1 https://github.com/projectdiscovery/nuclei-templates.git .local/wordlists/nuclei-templates
	@find .local/wordlists -name .git -maxdepth 2 -type d -exec rm -rf {} + 2>/dev/null; echo "wordlists ready: seclists + nuclei-templates"
configure:
	$(PYTHON) scripts/configure.py $(PROGRAM_ARG) $(JOB_ARG) $(if $(NEW),--new-job)
pull:
	$(PYTHON) scripts/pull_base_images.py
build:
	test "$$(git -C .local/upstream/decepticon rev-parse HEAD)" = "$(PIN)"
	$(DOCKER) build -t bug-bounty-langgraph:409ac92 -f .local/upstream/decepticon/containers/langgraph.Dockerfile .local/upstream/decepticon
	$(DOCKER) build -t megatron-langgraph:409ac92-guards6 -f deployment/runtime.Dockerfile deployment
	$(DOCKER) build -t bug-bounty-litellm:409ac92 -f .local/upstream/decepticon/containers/litellm.Dockerfile .local/upstream/decepticon
	$(DOCKER) build -t bug-bounty-sandbox:409ac92 -f .local/upstream/decepticon/containers/sandbox.Dockerfile .local/upstream/decepticon
	$(DOCKER) build -t bug-bounty-sandbox-local:409ac92 -f deployment/sandbox.Dockerfile deployment
up:
	$(COMPOSE) up -d --no-build --pull never --remove-orphans
preflight:
	$(PYTHON) scripts/preflight.py $(JOB_ARG)
provider-check:
	$(PYTHON) scripts/provider_check.py $(JOB_ARG)
approve:
	$(PYTHON) scripts/approve.py $(PROGRAM_ARG) $(JOB_ARG)
run:
	$(TEMPORAL_PYTHON) scripts/temporal_jobs.py start $(JOB_ARG) $(RUN_ARGS)
result:
	$(TEMPORAL_PYTHON) scripts/temporal_jobs.py result $(JOB_ARG)
status:
	$(TEMPORAL_PYTHON) scripts/temporal_jobs.py status $(JOB_ARG)
test:
	$(PYTHON) -m unittest discover -s tests -v
stop:
	$(TEMPORAL_PYTHON) scripts/temporal_jobs.py stop $(JOB_ARG)
stack-stop:
	$(COMPOSE) stop
panel:
	$(PYTHON) scripts/panel.py $(PANEL_ARGS)

# No target access, model requests, or provider configuration required.
test-runtime:
	$(DOCKER) build --network none -t megatron-langgraph:409ac92-guards6 -f deployment/runtime.Dockerfile deployment
	$(DOCKER) run --rm --network none --memory 512m --cap-drop ALL -v "$(CURDIR)/tests/runtime:/tests:ro" -v "$(CURDIR)/scripts:/repo/scripts:ro" megatron-langgraph:409ac92-guards6 python -m unittest discover -s /tests -v
	$(DOCKER) run --rm --network none --memory 512m --cap-drop ALL -e ADAPTER_TESTS=1 -e DECEPTICON_ENGAGEMENT=local-lab -v "$(CURDIR)/adapter:/adapter:ro" -v "$(CURDIR)/tests:/tests:ro" megatron-langgraph:409ac92-guards6 python -m unittest discover -s /tests -p test_adapters.py -v

TEMPORAL_PYTHON ?= .local/temporal-venv/bin/python
.PHONY: temporal-worker temporal-start temporal-result temporal-status temporal-stop test-temporal
temporal-worker:
	$(TEMPORAL_PYTHON) scripts/temporal_jobs.py worker
temporal-start:
	$(TEMPORAL_PYTHON) scripts/temporal_jobs.py start $(JOB_ARG) $(RUN_ARGS)
temporal-result:
	$(TEMPORAL_PYTHON) scripts/temporal_jobs.py result $(JOB_ARG)
temporal-status:
	$(TEMPORAL_PYTHON) scripts/temporal_jobs.py status $(JOB_ARG)
temporal-stop:
	$(TEMPORAL_PYTHON) scripts/temporal_jobs.py stop $(JOB_ARG)
test-temporal:
	$(TEMPORAL_PYTHON) -m unittest discover -s tests -p 'test_temporal_*.py' -v
	$(TEMPORAL_PYTHON) -m unittest discover -s tests/temporal -v
