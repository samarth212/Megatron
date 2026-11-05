PYTHON ?= python3
DOCKER ?= $(shell command -v docker || echo /usr/local/bin/docker)
JOB ?=
PROGRAM ?=
JOB_ARG = $(if $(JOB),--job $(JOB))
PROGRAM_ARG = $(if $(PROGRAM),--program $(PROGRAM))
MODEL ?=
REQUEST ?=
START_ARGS ?=
COMPOSE = $(PYTHON) scripts/stack.py $(JOB_ARG)

.PHONY: configure build pull up preflight provider-check approve run result status stack-stop test test-runtime stop wordlists panel
.PHONY: start start-check
start:
	$(PYTHON) scripts/start.py $(PROGRAM_ARG) $(if $(MODEL),--model $(MODEL)) $(if $(filter 1,$(APPROVE)),--approve) $(if $(REQUEST),--request-id $(REQUEST)) $(START_ARGS)
start-check:
	$(PYTHON) scripts/start.py $(PROGRAM_ARG) $(if $(MODEL),--model $(MODEL)) --check
wordlists:
	@test -d .local/wordlists/seclists || git clone --depth 1 https://github.com/danielmiessler/SecLists.git .local/wordlists/seclists
	@test -d .local/wordlists/nuclei-templates || git clone --depth 1 https://github.com/projectdiscovery/nuclei-templates.git .local/wordlists/nuclei-templates
	@find .local/wordlists -name .git -maxdepth 2 -type d -exec rm -rf {} + 2>/dev/null; echo "wordlists ready: seclists + nuclei-templates"
configure:
	$(PYTHON) scripts/configure.py $(PROGRAM_ARG) $(JOB_ARG) $(if $(NEW),--new-job)
pull:
	$(PYTHON) scripts/pull_base_images.py
build:
	$(PYTHON) scripts/fork_source.py build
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
	$(PYTHON) scripts/fork_source.py build --runtime-only
	$(DOCKER) run --rm --network none --memory 768m --cap-drop ALL -v "$(CURDIR)/tests/runtime:/tests:ro" -v "$(CURDIR)/scripts:/repo/scripts:ro" megatron-langgraph:local-fork python -m unittest discover -s /tests -v
	$(DOCKER) run --rm --network none --memory 512m --cap-drop ALL -e ADAPTER_TESTS=1 -e DECEPTICON_ENGAGEMENT=local-lab -v "$(CURDIR)/adapter:/adapter:ro" -v "$(CURDIR)/tests:/tests:ro" megatron-langgraph:local-fork python -m unittest discover -s /tests -p test_adapters.py -v
	$(DOCKER) run --rm --network none --memory 768m --cap-drop ALL -v "$(CURDIR)/../Decepticon/packages/decepticon/tests:/fork-tests:ro" megatron-langgraph:local-fork sh -c 'cd /fork-tests && python -m unittest unit.test_fixed_flow unit.test_megatron_runtime unit.test_automatic_assessment unit.test_investigation_submission -v'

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

.PHONY: dashboard dashboard-build dashboard-test dashboard-dev
frontend/node_modules/.package-lock.json: frontend/package.json frontend/package-lock.json
	npm --prefix frontend ci

dashboard-build: frontend/node_modules/.package-lock.json
	npm --prefix frontend run build

dashboard: dashboard-build
	$(PYTHON) scripts/panel.py $(PANEL_ARGS)

dashboard-test: frontend/node_modules/.package-lock.json
	npm --prefix frontend test

dashboard-dev: frontend/node_modules/.package-lock.json
	npm --prefix frontend run dev
