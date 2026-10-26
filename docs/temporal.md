# Temporal: first integration step

The new path is `CLI → Temporal workflow → launch activity → Decepticon`.
It reuses the existing fixed-scope adapter and requires an explicit job ID.
OpenCode remains available through the existing commands while migration continues.

This workflow only starts or adopts an engagement and returns its thread/run IDs.
**A completed launch workflow does not mean the investigation is finished.**
Monitoring, cancellation of the underlying investigation, report acceptance, and
human review are later steps. Cancelling this workflow does not reliably stop an
already dispatched Decepticon run; use the existing job controls for that.

## Install

From the repository root:

```sh
python3 -m venv .local/temporal-venv
.local/temporal-venv/bin/python -m pip install -r requirements-temporal.txt
```

Install the [Temporal CLI](https://docs.temporal.io/cli) for the development
service. In one terminal, start a localhost service with persistent history:

```sh
temporal server start-dev --ip 127.0.0.1 --headless --db-filename .local/temporal.db
```

In a second terminal, start the worker:

```sh
make temporal-worker
```

This first worker runs on the same host and repository as the job workspaces and
Docker daemon. It connects only to `127.0.0.1:7233`, using the default namespace
and `megatron-launch` task queue. It does not use Temporal Cloud.

## Submit a job

Start with a newly configured, approved job and its running stack. Existing
controller processes must be stopped for that job. The launcher checks the same
controller lock and preflight as the existing path; it does not start Docker.

These commands perform real work once submitted: a worker can start model calls
and target testing. They were not executed against real agents during this step.

```sh
make configure PROGRAM=local-lab JOB=temporal-lab-one
make up JOB=temporal-lab-one
make temporal-start JOB=temporal-lab-one
make temporal-result JOB=temporal-lab-one
```

`start` returns immediately with a workflow ID. `result` waits for the launch
result. Repeating `start` reports the existing submission instead of creating a
second workflow, including after the first workflow completes.

Only job IDs and engagement handles enter workflow history. Scope and credentials
stay in the private job configuration. The activity stores its launch marker and
handles in `.local/jobs/<id>/supervisor/temporal-launch.json`, with the scope digest.
A successfully saved launch can be read again without another dispatch.

The launch activity has one attempt. If a request may have been accepted but its
response was lost, the local marker remains `starting` or `uncertain`; another
launch is blocked. Inspect the job's Decepticon threads and runs before proceeding.
Do not delete the marker to force a retry. Automatic reconciliation is later work.
This avoids blind retries; it does not guarantee exactly-once target effects.

## Tests

```sh
make test
make test-temporal
```

The Temporal suite starts an isolated local development service on a random port,
uses fake launch activities, and shuts the service down afterward. On its first
run it downloads the public Temporal CLI binary into ignored
`.local/temporal-test-bin`. Tests make no model calls and load no provider credentials.

Coverage includes two concurrent workflows, duplicate rejection, saved results
after worker shutdown, actual workflow-history replay, and no automatic launch
retry. Host-only tests cover separate job handles, controller locks, scope changes,
preflight failures, and ambiguous launch outcomes.
