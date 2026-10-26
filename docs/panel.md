# Control panel

Run `make panel` to start the local operator console. It binds to the Tailscale
IPv4 address when available, otherwise loopback, and prints a token link.
Override with `make panel PANEL_ARGS="--host 127.0.0.1 --port 9000"`.

The token is stored in `.local/secrets/panel.token`. Anyone with access to the
panel and token can operate jobs, including approving scope. The panel never
returns secret-file contents to the browser.

## Select the job first

The **job** dropdown selects the investigation shown and controlled by the panel.
Its scope, findings, turn logs, controller state, service status, and containers
all come from that one job. Selecting another job does not redirect a running
controller.

The **program** dropdown is used when configuring or creating a job:

- **New job:** create a fresh investigation for the chosen program, with new
  state, scope files, credentials, and Docker project. This also works for a
  second investigation of the same program.
- **Apply / Configure:** regenerate the selected job's configuration. A live
  job loses its previous approval. A job cannot change programs; use New job.
- Before the first job exists, Apply / Configure creates the default local lab.

A newly configured job becomes the default selection for commands without `JOB`.
For terminal commands, specify `JOB=<job-id>` whenever more than one job exists.

## Operating a job

1. Configure the job.
2. Start its stack with **Stack up** (images must already be built/pulled).
3. For a live program, inspect the scope and use **Approve RoE**.
4. Run **Preflight** to check authorization, job-specific mounts and networks,
   firewall application, and connectivity. This is an active deployment check.
5. Optionally run **Provider check**, which calls the job's configured model.
6. Use **Tick once** for a bounded supervisor turn, or install/start that job's
   background service for continued operation.

**Pause / Resume** writes a request for the selected controller's next tick.
**Stop service** unloads only that job's launchd service; containers keep running.
**Stack stop** stops that job's service and containers, preserving saved evidence.
The panel runs one administrative action at a time, while already-running job
controllers are independent.

## What the panel displays

- Controller phase, retries, thread ID, and recent summary.
- Decepticon activity from the selected job's local API.
- Container state for the selected job's Compose project.
- Scope and exact-byte approval status.
- Findings/report counts and recent supervisor turn.
- Output from the last panel action, labelled with its job.

The existing completion rule still uses report files and verification labels.
This panel does not independently establish that a vulnerability is real and
never submits a report. Inspect evidence and review reports manually.

## Existing installations

Old single-job data is read in place until a named job is selected. Nothing is
moved or deleted. Stop the old deployment before creating a named job; new jobs
use separate Docker projects and never inherit old findings or sessions.
