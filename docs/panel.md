# Control panel

Run `make panel`. It binds to the Tailscale IPv4 when available, otherwise
loopback, and prints a token link. Override with
`make panel PANEL_ARGS="--host 127.0.0.1 --port 9000"`.

The token is stored in `.local/secrets/panel.token`. Anyone with that token and
panel access can operate jobs and approve scope. Secret files are not returned
to the browser.

## Start a job

1. Start the local Temporal service; see [setup](temporal.md).
2. Run `make temporal-worker`, or use **Install worker** and **Start worker**
   for the shared macOS LaunchAgent.
3. Select a job, or select a program and choose **New job**.
4. Configure its scope and choose **Stack up**. Inspect and approve live scope.
5. Choose **Preflight**, then **Start job**.

Start submits through Temporal and returns immediately. A second job can run
concurrently. Selecting another job changes the view, not any running workflow.
Once submitted, a job's configuration cannot be regenerated; create a new job.
Repeated starts reuse the same workflow identity, including after it finishes.
There is no pause/resume or automatic continuation action.

The panel uses the same `make run/status/stop` path as the CLI. A real worker can
make model calls and perform authorized target testing. **Provider check** also
makes a real model call.

## Stop and inspect

**Stop job** signals only the selected workflow and remains available during
another panel administrative action. Read the resulting phase and stop-confirmation
reason. **Stack stop** separately stops only that job's containers, preserving
volumes and evidence.

The worker serves all jobs. Its service indicator reports launchd state; a worker
running in a terminal may be available even when launchd says not loaded. Stopping
the shared worker stops polling all jobs and does not interrupt Decepticon runs;
use each job's stop action first when shutdown is intended.

The panel displays Temporal phase, workflow/thread/run IDs, reasons, report paths,
Decepticon activity, container health, scope approval, and evidence counts. It
reports a connection error when Temporal is unavailable rather than showing stale
controller files as live status.

`ready_for_review` is based on saved files and verified-status markers. Inspect
the evidence before approving a report. The panel never submits findings.

## Existing installations

OpenCode controller scripts, prompts, generated configuration code, and the outer
MCP/artifact services have been removed. The fixed-scope SDK adapter now runs in
the existing LangGraph container. Existing ignored credentials, transcripts,
findings, and approval files are preserved. Old supervisor LaunchAgents must be
unloaded before migration. New worker installs use the separate label
`local.megatron.worker`.
