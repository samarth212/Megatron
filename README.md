# Megatron

A local bug-bounty research workspace built from the previous prototype.
Decepticon handles investigation, independent verification, and reporting.
OpenCode and the Python controller still provide supervision. An optional
Temporal workflow can launch and monitor a job until reports are ready for review; see
[Temporal setup](docs/temporal.md).

Each investigation now has its own job ID, scope, evidence, controller state,
model configuration, and Docker project. The authorized local fixture is described
in [lab/scope.md](lab/scope.md). Live assets require separate operator authorization.
Nothing submits reports automatically.

## Current flow

```text
Temporal CLI → job workflow → Decepticon → saved reports for human review
Legacy panel / CLI → job-specific controller → OpenCode → Decepticon
```

The Temporal path supports status checks and stopping the saved run. Existing
launch-only workflow histories remain compatible; new jobs use monitoring.

Decepticon keeps its existing research → verification → reporting workflow.
This change separates jobs; it does not add another verifier or change how
vulnerabilities are assessed.

## Setup

Requires macOS, Python 3, Node/npm, and Docker Compose. Pins: OpenCode `1.19.3`,
Decepticon `409ac92c0c3ee297cc74fbe0e5fdbe259168f42e`.

```sh
mkdir -p .local/upstream .local/opencode .local/secrets
chmod 700 .local/secrets
git clone https://github.com/BitterSecurity/Decepticon.git .local/upstream/decepticon
git -C .local/upstream/decepticon checkout --detach 409ac92c0c3ee297cc74fbe0e5fdbe259168f42e
npm install --prefix .local/opencode --save-exact opencode-ai@1.19.3
```

Write `.local/secrets/provider.json` with `base_url`, `api_key`, and `model`.
The prototype used 7api and `glm-5.3-uncensored`; credentials stay in ignored
files. New jobs snapshot these provider settings rather than reading another
job's credentials.

Build and pull once, with the Docker daemon already running:

```sh
make build pull
```

## Create and operate a job

Use an explicit ID when operating multiple jobs:

```sh
make configure PROGRAM=local-lab JOB=lab-one
make up JOB=lab-one
make preflight JOB=lab-one
make provider-check JOB=lab-one
make tick JOB=lab-one
make status JOB=lab-one
make stop JOB=lab-one
```

`preflight`, `provider-check`, `tick`, and `run` perform real work: deployment
checks, provider calls, or authorized testing. Unit tests do not require them.

Create a second independent job, including another job for the same program:

```sh
make configure PROGRAM=local-lab JOB=lab-two
```

Without `JOB`, commands use the last successfully configured job. `make configure`
reuses that job when the program matches. `make configure NEW=1` creates a fresh
ID. Specifying a different program without `JOB` also creates a new job; an
existing job ID cannot be reassigned to a different program.

Live jobs compile their scope from `programs/<program>/program.json` and
`scope.md`, and require approval of that job's exact RoE bytes:

```sh
make approve JOB=my-job
```

Reconfiguring a live job invalidates its approval. Configuration refuses to run
while that job's controller holds its lock. Stop work before changing scope.
The original scope and enforcement limitations still apply; job separation alone
does not establish readiness for live programs.

## Controller and panel

```sh
make run JOB=lab-one
python3 scripts/supervise.py pause --job lab-one
python3 scripts/supervise.py resume --job lab-one
python3 scripts/service.py install --job lab-one
python3 scripts/service.py start --job lab-one
make panel
```

Each controller is pinned to its job for its entire lifetime. Selecting or
configuring another job cannot redirect it. Each background service has a
separate label and log paths. Pause/resume requests remain queued until the
controller's next tick; stopping a service alone does not stop its containers.

The panel has separate **job** and **program** selectors. Select an existing job
to inspect or control it. Use **New job** with a program to create an independent
investigation. **Apply / Configure** updates only the selected job. See
[panel instructions](docs/panel.md).

## Saved files

```text
.local/
  active-job.json                 # default selection for new commands
  secrets/provider.json           # defaults for configuration
  jobs/<job-id>/
    job.json                      # job identity, program, port allocation
    program.json                  # private program snapshot
    secrets/                      # job-specific credentials and stack.env
    engagement/                   # scope, RoE, findings, evidence, reports
    supervisor/                   # state, run IDs, locks, controls, turn logs
    opencode/                     # separate model-session storage
    evidence/                     # preflight and provider-check results
```

Each named job also gets distinct local API/MCP ports, Docker networks, and
PostgreSQL/Neo4j/LangGraph volumes. Inspect the allocated ports in `job.json`:
slot 0 uses `12024`, `18765`, and `18766`; each subsequent slot adds 10.
External port conflicts fail at startup rather than reusing another job's stack.
Shared binaries, image builds, and read-only wordlists remain shared.

Old `.local/engagement` and `.local/supervisor` installations are preserved and
can still be read when no named job is selected. Stop an old deployment before
creating the first named job. Old findings and sessions are never imported into
a new job automatically.

## Verification

```sh
make test
```

Tests cover distinct same-program jobs, scope and credential separation,
completion isolation, controller handles, targeted cancellation, panel actions,
service identities, and preflight boundaries. When the Compose CLI is installed,
tests render both stacks locally without starting containers. Adapter tests
still require the pinned Decepticon image and otherwise skip.

A full concurrent investigate-to-verified-report run and live network isolation
require separate integration checks. Stronger evidence acceptance
and version-bound human approval remain later work.

## Runtime guard fixes

Megatron builds `megatron-langgraph:409ac92-guards1` on top of the pinned
Decepticon image. The tracked patches in `deployment/runtime/` check the exact
upstream source hashes and refuse to apply to unexpected versions. The upstream
checkout is unchanged. `make build` includes this image; Compose uses it for
LangGraph. Existing containers need recreation to use the new image.

- Tool calls share the configured concurrency limit across agents, sync/async
  handlers, and worker processes within a job. Slots live on that job's private
  checkpoint volume. Process death, exceptions, and cancellation release slots.
- When a USD budget is enabled, accounting is checked before every model call.
  Outages, failed HTTP requests, malformed data, and invalid spending values
  block the call instead of allowing unaccounted spending. Budget caps remain
  opt-in through `DECEPTICON_BUDGET__ENGAGEMENT_USD` and
  `DECEPTICON_BUDGET__PER_AGENT_USD` in the private job environment.

Run `make test-runtime` for offline runtime and adapter tests. It builds only the
small runtime layer, disables container networking, and mounts no credentials.
The runtime tests cover shared limits, mixed sync/async work, separate processes,
process death, cancelled waiters, handler errors, accounting outages, stale-cache
avoidance, and malformed accounting responses.

These controls count tool calls, not every connection a command opens internally.
Spend checks use recorded charges, not reservations: concurrent requests and
provider accounting delays can still overshoot a cap. A valid pricing setup is
required; a zero-priced route cannot measure actual charges. Crash recovery does
not guarantee exactly-once effects on a target, and a full concurrent
investigate-to-verified-report run remains a separate integration check.

The offline flow tests run two worker processes through the real workspace
verification tool, evidence contract, report quality checker, and supervisor
completion check. Sandbox outputs and reports are explicitly scripted fixtures.
They test wiring and job separation; they do not demonstrate a vulnerability,
independent agent reasoning, report generation by an agent, or full model-driven
completion. No model provider calls or credentials are needed.
