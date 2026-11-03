# Megatron

A local bug-bounty research workspace. Temporal owns job execution and recovery;
Decepticon handles investigation, independent verification, and draft reporting.

```text
panel / CLI → Temporal workflow → Decepticon → saved reports for human review
```

OpenCode is no longer required. Nothing submits reports automatically.

Agent/runtime changes live in the sibling user-owned fork at `../Decepticon`
(`https://github.com/samarth212/Decepticon`), currently on the local task branch
`fix/megatron-local-runtime`. Megatron owns the dashboard, jobs and launch adapter;
it does not copy or rewrite Decepticon middleware during a build. The remaining
unregistered-candidate handoff gap is native fork work, not solved by this migration.

Fresh bug-bounty v2 jobs start with one application-created investigation objective.
The runtime records the supplied scope and dispatches the `exploit` investigator
through the existing OPPLAN gate before the coordinator's first model call.
The first handoff is checkpointed; existing plans are preserved. The coordinator
still handles subsequent result acceptance, independent verification and reporting.
This removes the initial planning loop, not all later model-driven coordination.
Once that investigation is completed, code binds newly committed, published
findings in this private job's registry by UUID and appends verifier/reporter
objectives. Artifacts present before investigation are excluded. The workflow's
checkpointed IDs survive edits to progress notes, and candidate JSON filenames
need not match the registry's canonical Markdown filename. Existing objectives,
evidence references and facts are preserved. Stable IDs prevent duplicate handoffs
after checkpoint recovery.
For this fixed handoff, the model receives status/review/task tools rather than
`commit_opplan`; it does not rebuild the completed plan. Native `review_search`,
dispatch, independent-verdict and reporting gates still apply. The coordinator
accepts results and produces the aggregate assessment; no finding is automatically
marked verified and no report is submitted externally.
Full-plan replacement is also rejected at the tool boundary during this handoff.
The panel and completion checker accept Decepticon's quoted status frontmatter.
Offline runtime tests exercise the complete native verification, reporter import,
assessment publication and finalization receipt using scripted actors and proof
responses. These tests do not establish GLM reasoning quality or live completion.

The runtime binds current revisions for task dispatch, review and finalization.
For managed objectives, a successful worker return can be accepted directly from
pending to completed; ordinary/skipped/failed work still uses the normal transition
rules. Required stage artifact paths come from the pinned workflow and are checked
on disk. Completion outcomes are enum-typed. A verifier cannot commit `verified`
without explicit, nonempty saved evidence references and native hashes. Invalid
verification metadata returns a repair error and restores the prior canonical
verdict while retaining the raw proof files; repair does not require new target traffic.
Rebuild the runtime image (`make test-runtime` or `make build`) before starting a
new job; already-running containers retain their existing runtime.

The coordinator stops with `PLANNING_STALLED` after eight planning tool calls
without a successful specialist handoff or new/changed nonempty evidence under
`evidence/`, `recon/`, `findings/` or `report/`. The counter survives checkpoints.
Plan revisions, objective status edits, logs and rejected dispatches do not reset
it. Saved file changes indicate activity, not verified vulnerability truth.
The failure reason appears in the Temporal result and panel; a local
`plan/progress-cutoff.json` records the cutoff without model output or secrets.

## Setup

Requires Python 3.10+, Docker Compose, and the [Temporal CLI](https://docs.temporal.io/cli).
The optional background worker service uses macOS launchd. Temporal Python SDK
is pinned to `1.34.0`. Decepticon is built from the exact committed revision of
`../Decepticon`, recorded in `.local/decepticon-source.json` and image labels.
Preflight rejects missing/wrong fork checkouts, dirty source, stale builds and
containers without the expected fork revision and native runtime contract.

```sh
mkdir -p .local/secrets
chmod 700 .local/secrets
git -C ../Decepticon remote get-url origin
python3 scripts/fork_source.py show
python3 -m venv .local/temporal-venv
.local/temporal-venv/bin/python -m pip install -r requirements-temporal.txt
```

Write `.local/secrets/provider.json` with `base_url`, `api_key`, and `model`.
Keep credentials local. New jobs snapshot these settings separately.
The sibling checkout must contain the native Megatron integration; these local
changes have not been pushed or released. Commit fork changes before building.
With Docker running, build all Decepticon images from that fork and pull external
infrastructure images:

```sh
make build pull
```

After fork changes, commit and rebuild before creating a fresh job. Running
containers do not hot-reload source. Old `.local/upstream` checkouts and guard
images are retained only for rollback and are never a build/runtime fallback.
The rollback tag before this migration is `checkpoint/pre-local-fork-20261028`.

Start Temporal with persistent local history in one terminal:

```sh
temporal server start-dev --ip 127.0.0.1 --headless --db-filename .local/temporal.db
```

Start the shared worker in another:

```sh
make temporal-worker
```

For the configured SeedMoney read-only profile, the [deterministic launcher](docs/launcher.md)
creates a fresh isolated job, checks services and safety gates, and submits Temporal:

```sh
make start-check PROGRAM=seedmoney-readonly
make start PROGRAM=seedmoney-readonly MODEL=glm-5.3-uncensored APPROVE=1
```

The owner-controlled SeedMoney profile needs no daily date edits; `APPROVE=1`
authorizes one fresh bounded run. External program windows remain enforced.
The launcher does not reset counters or run a coding agent. Progress and failures are saved as
structured JSON events with diagnostic paths. It can start absent local Temporal
services; manual service startup above remains available.

Use `make panel`, or operate an explicit lab job from the CLI:

```sh
make configure PROGRAM=local-lab JOB=lab-one
make up JOB=lab-one
make preflight JOB=lab-one
make run JOB=lab-one
make status JOB=lab-one
make result JOB=lab-one
```

Monitoring limits can be supplied explicitly, for example a 25-minute cap:

```sh
make run JOB=lab-one RUN_ARGS="--max-seconds 1500 --stall-seconds 240 --poll-seconds 10"
```

These flags do not extend the approved scope, testing window, gateway deadline,
model-request allowance or donor-read cap. Those limits must independently permit
the requested run. Existing submitted jobs are unchanged; use a fresh job for a
new runtime/configuration. CLI defaults remain unchanged when flags are omitted.

`run` submits a job and returns immediately. `result` waits for its outcome and
saved report paths. Starting an existing job again returns its existing workflow;
it does not create a second investigation. The local fixture's authorization is
in [lab/scope.md](lab/scope.md). Live programs need recorded authorization and
`make approve JOB=<id>` before launch. `provider-check` makes a real model call.

## Stop and review

```sh
make stop JOB=lab-one          # request interruption of this job's saved run
make result JOB=lab-one        # check stop_confirmed and outcome
make stack-stop JOB=lab-one    # separately stop this job's containers
```

Stop requests do not stop the shared worker or other jobs. Worker restart resumes
monitoring the saved thread/run IDs without relaunching or sending continuation
messages. Failed runs or missing reports require attention; they are not silently
resumed. A submitted job's configuration is frozen; create a new job to change
scope, credentials, or restart an investigation. Reconfiguring an unsubmitted live
job invalidates its approval.

`ready_for_review` uses saved report files and verified-status markers. Review the
underlying evidence yourself; these checks do not establish vulnerability truth.
Full agent-driven completion remains untested under the current offline-only
preference. See [Temporal details](docs/temporal.md) and [panel controls](docs/panel.md).

## Job isolation

Each `.local/jobs/<id>/` contains its identity, private program/provider snapshots,
workspace, evidence, and Temporal submission/launch records. The existing
`supervisor/` directory name is retained for these private records and locks.
Each job has its own Docker project, networks, volumes, and loopback API port:
`12024 + slot * 10`. The worker and built images are shared.

The launch adapter mounts read-only inside LangGraph. Outer MCP/artifact services
and their published ports have been removed. `make up` removes obsolete services
within that job's Compose project. Existing ignored sessions, credentials, and
reports are preserved; new jobs do not inherit them. Legacy single-job data can
be inspected in place, but Temporal requires a named job. Unload any old supervisor
LaunchAgent before migrating; the current worker service is `local.megatron.worker`.

## Offline verification

```sh
make test
make test-temporal
make test-runtime
```

Tests cover two concurrent jobs, worker recovery, targeted stopping, report
routing, scope checks, and the actual panel HTTP → make → CLI → local Temporal
path. Agent responses are scripted. Runtime containers use disabled networking;
no tests make provider calls. The Temporal suite may download its public local
service binary on first use.

## Runtime guards

The tracked runtime layer checks exact upstream source hashes before applying
patches. It shares tool-call concurrency limits across agents and worker processes
within a job. When a USD budget is enabled, accounting outages or invalid data
block the next model call. Caps remain opt-in through the private environment's
`DECEPTICON_BUDGET__ENGAGEMENT_USD` and `DECEPTICON_BUDGET__PER_AGENT_USD` settings.

These controls count tool calls, not every connection created inside a command.
Recorded spending is not a reservation: concurrent calls and delayed billing can
overshoot a cap, and valid model pricing is required. Stopping confirms the saved
LangGraph run's terminal state; background shell processes may still require
cleanup. Crash recovery does not guarantee exactly-once target effects.
