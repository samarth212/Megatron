# Temporal job workflow

The new path is `CLI → Temporal workflow → Decepticon → saved reports for review`.
It reuses the existing fixed-scope adapter and requires an explicit job ID.
Temporal is the default path for both the panel and job commands. The OpenCode
controller has been removed.

New submissions use `RunEngagement`: launch once, retain the thread/run IDs, and
poll that same run until it ends. The older `LaunchEngagement` workflow is still
registered so its histories can replay. Existing launch-only submissions do not
upgrade automatically; use a fresh job for the monitored path. Reading an old
result still returns its handles with status `launched`.

## Install

From the repository root:

```sh
python3 -m venv .local/temporal-venv
.local/temporal-venv/bin/python -m pip install -r requirements-temporal.txt
```

Install the [Temporal CLI](https://docs.temporal.io/cli). Start the local
development service with persistent history in one terminal:

```sh
temporal server start-dev --ip 127.0.0.1 --headless --db-filename .local/temporal.db
```

In another terminal:

```sh
make temporal-worker
```

The worker runs on the same host and repository as the job workspaces and Docker
daemon. It connects only to `127.0.0.1:7233`, using the default namespace and
`megatron-launch` task queue. It does not use Temporal Cloud.

## Operate a job

Use a newly configured, approved job with a running stack. Stop any existing
legacy controller process for that job first. The launcher checks the job
lock and preflight; it does not start Docker. Submitted jobs cannot be reconfigured.

Submitting a job performs real work: the worker can start model calls and target
testing. Verification during implementation used only fake activities and no
provider calls.

```sh
make configure PROGRAM=local-lab JOB=temporal-lab-one
make up JOB=temporal-lab-one
make run JOB=temporal-lab-one
make status JOB=temporal-lab-one
make result JOB=temporal-lab-one
```

`run` returns a workflow ID immediately. Duplicate submissions return the
existing identity instead of creating another workflow. `result` waits until the
monitored run ends. `status` reports the phase and saved thread/run IDs.

To stop that job's saved run:

```sh
make stop JOB=temporal-lab-one
make result JOB=temporal-lab-one
```

`stop` requests a workflow signal; it is not confirmation that the run stopped.
Check the result's `stop_confirmed` field. Use this command rather than raw Temporal
workflow cancellation or termination, which does not reliably stop Decepticon.
Stopping one job does not select or cancel another job's latest run.

## Outcomes and recovery

The default poll interval is 15 seconds. No new message/task checkpoint for
15 minutes is treated as a stall; the total monitoring limit is two hours after
launch. A long legitimate tool call can look stalled under this definition.
Polling is read-only and retries up to three times on transient failures. Launches
still have one attempt. A stop interrupts only the recorded run and checks its
terminal status, with up to three attempts. Poll/stop activity timeouts mean these
limits are not exact wall-clock shutdown guarantees.

Polling holds the controller lock only for local validation, not during SDK or
Docker reads. Temporary lock contention is retryable. Stopping the exact saved
run does not require that lock, so a stuck poll cannot block cancellation.

Progress includes job-local child event bytes and gateway counters, so long
specialist tasks do not look stalled just because parent messages have not yet
checkpointed. Touching an unchanged event file does not count as progress.

Stop first fences model/target access, then requests parent cancellation and
stops the job's isolated containers, including child tools. Confirmation requires
checking container exit; parent `interrupted` is not sufficient. Container labels
and full IDs bind shutdown to this job. Evidence and volumes are preserved, and
the stop marker prevents rearming a stopped job. Failure to verify exit returns
`needs_attention` with `stop_confirmed: false`. The live SDK endpoint is unavailable
after runtime shutdown; saved logs, artifacts and Temporal results remain local.

- `ready_for_review`: the run succeeded and its own saved report and verified
  finding markers were found. Result paths are relative to the repository root.
- `failed`, `timeout`, or `interrupted`: Decepticon ended with that outcome.
- `stalled`, `timed_out`, or `cancelled`: the workflow requested and confirmed a
  stop of the saved run.
- `needs_attention`: missing reports, changed scope/handles, monitoring failure,
  or an unconfirmed stop. The reason and `stop_confirmed` explain the limit.

A terminal run is not proof that every background shell process has ended.
Report readiness uses the same saved-file contract as the legacy controller; it
checks file ownership and status markers, not vulnerability truth or evidence
provenance. Stronger acceptance and final human approval remain separate work.

Deterministic closure: the native fork runtime accepts specialist returns,
advances objectives, reviews and finalizes without coordinator model calls
(`FIXED_FLOW_MODEL_FALLTHROUGH` refuses inference). Megatron accepts a run only
with a schema-2 native finalization receipt whose report and verified finding
hashes match saved workspace artifacts; a receiptless `success` or a
`scope_complete` disposition without a saved report routes to
`needs_attention`/`completed_scope` instead. An offline replay of the budget-
exhausted `job-606b0c2476ae` state confirmed the fixed flow would have closed
it with zero additional model calls.

Worker restart replays history and resumes durable polling timers with the saved
handles. It does not launch the engagement again or send a continuation message.
An ambiguous initial launch remains `starting` or `uncertain` in the private
`temporal-launch.json`; inspect Decepticon before any retry. Automatic
reconciliation of that initial ambiguity is still later work.

Scope, credentials, and raw responses remain local. Temporal history contains job
IDs, handles, progress fingerprints, outcome reasons, and report/finding paths.

If a terminated run has a committed independent verdict and reporter-complete
finding but lacks an aggregate assessment, disable its target gateway and run:

```sh
python3 scripts/recover_report.py --job JOB_ID
```

This offline export checks canonical finding and verifier evidence hashes, refuses
to overwrite a different assessment, and records `supervisor/report-recovery.json`.
It uses zero model calls and target requests. Its `report_only_complete` status
does not change the original Temporal result, OPPLAN or native finalization receipt.
The report is a recovered human-review draft, not proof of a successful swarm run.

## Tests

```sh
make test
make test-temporal
```

Tests start isolated local Temporal services on random ports and shut them down
when done. The first run downloads the public CLI into ignored
`.local/temporal-test-bin`. Activities use scripted responses, with no provider
credentials or model calls.

Coverage includes two concurrent jobs, worker shutdown/restart while waiting,
history replay, no relaunch on recovery, independent stopping, failed/stalled/timed
out runs, missing reports, unconfirmed stopping, CLI identity, scope changes, and
foreign handles/report paths. These checks do not demonstrate an agent-driven
investigation or real vulnerability reproduction.

The launch/read/stop bridge executes inside LangGraph with `adapter/` mounted
read-only; no outer MCP servers or artifact-serving ports are needed. The panel
uses the CLI for state and stop commands. One worker serves every job. Optional
macOS service commands are `python3 scripts/service.py install|start|stop|status`;
stopping that worker does not stop running Decepticon engagements.

`MEGATRON_TEMPORAL_ADDRESS` can select another localhost port. Remote hosts are
rejected by this local deployment. Submission is recorded before the workflow RPC
so a queued job's configuration is also frozen. An uncertain submission can be
retried with the same job ID; it must not be reset by deleting private records.
