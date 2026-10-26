# Megatron

A local bug-bounty research workspace built from the previous prototype.
Decepticon handles investigation, independent verification, and reporting.
OpenCode and the Python controller still provide supervision; Temporal is not
implemented yet.

Each investigation now has its own job ID, scope, evidence, controller state,
model configuration, and Docker project. The authorized local fixture is described
in [lab/scope.md](lab/scope.md). Live assets require separate operator authorization.
Nothing submits reports automatically.

## Current flow

```text
panel / CLI → job-specific controller → OpenCode → Decepticon
                         ↑                           │
                         └──── saved job evidence ───┘
```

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

Actual concurrent agent execution, crash recovery inside containers, and live
network isolation require a separate authorized integration run. Temporal,
stronger evidence acceptance, and version-bound human approval remain later work.
