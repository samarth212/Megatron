# Deterministic launch command

For a configured read-only program, run from the Megatron repository:

```sh
make start-check PROGRAM=seedmoney-readonly
make start PROGRAM=seedmoney-readonly MODEL=glm-5.3-uncensored APPROVE=1
```

`start-check` validates local program, model and limit settings. It does not start
services, create a job or send requests. `APPROVE=1` explicitly authorizes the
fresh job using the operator's current program scope, provider and launch profile.
SeedMoney uses owner approval per run, with no calendar-date requirement. No daily
file edits are needed. External programs retain their explicit testing windows;
expired or future windows still block launch.

The launch stages are validation, image provenance, fresh job configuration,
Temporal/worker readiness, stack startup, normal preflight, gateway checks and
Temporal submission. There are no model calls for initialization. Docker images
must already be built from the clean sibling Decepticon fork (`make build`), and
external infrastructure images must already be available (`make pull`). The
launcher starts local Temporal and a worker when absent. An active worker with
older code blocks admission with a diagnostic; it is never killed automatically.

## Settings

Program scope and authorization remain in `programs/<name>/program.json` and
`scope.md`. Reusable launch settings live in the ignored private file
`.local/launch-profiles/<name>.json`:

```json
{
  "gateway": "seedmoney-readonly",
  "provider_file": ".local/secrets/glm-provider.json",
  "model": "glm-5.3-uncensored",
  "public_key": "<deployed publishable browser key>",
  "limits": {
    "max_model_calls": 50,
    "max_target_requests": 80,
    "max_donor_reads": 3,
    "max_seconds": 2700,
    "stall_seconds": 240,
    "poll_seconds": 10
  }
}
```

The provider file contains `base_url`, `api_key` and `model`. Keys remain local;
the launcher snapshots the selected model into each job without changing global
defaults. `MODEL=...` must match the profile.

Limits are capped per gateway profile. SeedMoney reads live donor data, so its
ceiling stays privacy-tight (50 model calls, 80 target requests, 45 minutes).
The anonymous Google VRP profile permits research-scale budgets: up to 400
model calls, 600 target requests, and 4 hours per run. Larger values require
editing the approved policy ceiling explicitly, the same as any scope change.
Supported gateways are `seedmoney-readonly` and `google-readonly`; unsupported
programs fail instead of launching with unrestricted live networking. The
legacy lab commands remain available.

The fixed gateway retains allowlisted GET/HEAD, one upstream request at a time,
at most one request per second (and honors slower program pacing), presence-only donor filtering, redaction, all-role model
request counting and output-token limits. Both gateway and model forwarding stay
unarmed during preparation. The deadline is created once immediately before
submission and cannot exceed the approved program window. Restarts preserve
counters; rerunning setup cannot reset them. Startup probes use denied routes or
local metadata and do not forward upstream requests.

The browser-key field accepts the supported `sb_publishable_` key format; it
rejects privileged keys. Backend rows with unexpected fields or shapes are withheld
instead of passing through unredacted. Donor limits cover public credentials in
either the API-key or authorization header. Actual counter mounts, compiled scope,
gateway limits and provider routing are checked against the approved job snapshot.

## Progress and errors

The command emits one JSON object per progress event and a final result containing
the job ID, workflow ID, API address, limits and exact monitoring commands.

Each request keeps:

- `.local/launches/<request>/events.jsonl`: stage, timestamp, status and error code.
- `.local/launches/<request>/commands.log`: sanitized command diagnostics.
- `.local/launches/<request>/result.json`: job identity, last stage and outcome.
- `.local/temporal/server.log` and `worker.log`: automatically started service logs.
- `.local/jobs/<job>/engagement/events.jsonl`: agent events after dispatch.

An error identifies its stage. `AUTHORIZATION_WINDOW` means explicit approval dates
need attention. An image error requires a rebuild; stale worker diagnostics require
stopping the old worker before rerunning. A failed gateway or preflight check never
submits the swarm. After stack startup, failure attempts to stop only that job's
stack and records whether cleanup was confirmed. Evidence and volumes are retained.

Ctrl-C and SIGTERM also attempt to stop this job's stack and save an interrupted
result; logging failure cannot prevent the stop attempt. A forced SIGKILL cannot
run cleanup: inspect the recorded job and workflow rather than rerunning the same
request. Losing a frontend/output observer does not cancel an authorized launch;
the private request journal remains the source of submission identity.

`submitted` means Temporal accepted the workflow, not that the investigation
finished. Use the printed `make status`, `make result` and `make stop` commands.
Native finalization and Temporal `ready_for_review` remain the success criteria.

## Retries and frontend integration

For an explicit retry identity:

```sh
make start PROGRAM=seedmoney-readonly APPROVE=1 REQUEST=my-launch-request
```

A completed request returns the saved submission without creating another job.
A failed or interrupted request cannot be rerun under the same ID. If submission
was uncertain, inspect its exact saved job/workflow before any new attempt; the
launcher records `submission_may_have_started` and attempts to stop its stack.
Never use another request ID to bypass an exhausted allowance in an existing job.

Owner projects explicitly declare `"platform": "owner-project"`,
`"authorization_mode": "owner-approved"` and `"window": null` in their operator
manifest. Their RoE has no calendar restriction, but still requires the exact-byte
approval marker and all scope/rate limits. Each gateway deadline is created once
at submission from the per-job duration. Fixed-window external programs cannot
use this mode without an explicit change to their operator-owned authorization.

The configured SeedMoney duration is 45 minutes for fresh jobs. The 50-model-call,
80-target-request and 3-donor-read caps remain unchanged; the first limit reached
stops further forwarding. The four-minute no-progress cutoff also remains, but
it now observes child-agent events and gateway counters during running tasks.
Existing jobs retain their original deadlines and counters.

On a stall, timeout, interruption or failed run, the worker fences external calls,
requests cancellation and stops the isolated job containers. It verifies their
actual exit before setting `stop_confirmed`. A terminal parent API status alone
is insufficient. `supervisor/stop-confirmation.json` records the runtime check.
Logs/evidence/volumes are retained; stopped jobs cannot rearm their gateways.

`scripts.start.launch(...)` accepts structured arguments and an event callback.
A future authenticated frontend can call that same pipeline, supply a request ID
as an idempotency key, and render the events without using a coding agent. This
change does not add an HTTP endpoint or modify the existing dashboard's buttons.

## Offline verification

Tests cover stage order, no-approval rejection, expiry, request replay, ambiguous
submission, cleanup, secret redaction, actual Compose merging, worker readiness,
and gateway HTTP enforcement using synthetic upstream transport. No live target
or paid provider call is required. A live model run is a separate operator action.
