# Operator dashboard

Run from Megatron, with Docker available and your local launch profile configured:

```sh
make dashboard
```

Requires Node 22.12+ and npm in addition to the existing Python/Temporal setup.
The command installs locked frontend dependencies when needed, builds React, and
starts the authenticated panel. Open the token link printed in your terminal.
Opening the dashboard does not launch a test or make model calls.

## Run an investigation

1. Choose **SeedMoney**. It is the only supported dashboard target for now.
2. Expand **Scope & run limits** and read the configured policy.
3. Check the authorization box and choose **Start investigation**.
4. Follow the stage tracker and plain-English activity. Temporal status is shown
   separately. **Technical details** contains identifiers for troubleshooting.
5. When the run finishes, read the assessment and finding details. Download the
   Markdown report if useful, then approve, request changes, or reject locally.

The browser uses the same deterministic launcher as `make start`. Setup starts
services and passes the existing checks before Temporal receives the job. The
configured model and limits come from the local launch profile; the UI cannot
expand scope, change the provider, or increase allowances.

Refreshing, disconnecting, or closing the browser does not stop execution.
Reopen a run from **Recent runs**. History selection is read-only: it never
starts or resumes an investigation. Configured jobs with no workflow show **Not
started** and have no Stop control. Run identifiers remain stable when history
changes. Repeated delivery of one start request uses
one saved request identity. A deliberate new investigation creates a fresh job.
**Stop investigation** confirms the displayed run identifier. The request pins
both job and workflow identity; changing selection dismisses its confirmation.
Pending stop state and errors stay attached to that run, including when a response
arrives after you navigate elsewhere. Native not-started or already-finished
responses are never relabelled as a successful stop. Keep the page open until
Temporal confirms the stop; an unavailable service is not a confirmed stop.

## Reports and decisions

Findings retain their native verification verdicts. A completed scope without a
qualifying High/Critical goal is displayed honestly. A report file alone does not
unlock human approval: the workflow must reach its native completed state.

Reviews are stored under `.local/jobs/<job>/reviews/`, pinned to report UUID,
revision, and saved-content hash. Repeated identical saves reuse the latest
review. Previous decisions remain in history. Editing a report invalidates an
older decision for its new content. No decision submits anything externally.
Requesting changes records notes; it does not launch another investigation.

Report HTML and remote images are not rendered. Documents are read only through
the selected job's registry; the API does not expose arbitrary filesystem paths,
provider keys, model prompts, or raw command logs. Internal report references are
shown as text; canonical finding details and pinned verifier proof can be expanded
in the assessment. Proof reads are bounded and checked against the recorded hash.

## Troubleshooting

- **Setup needs attention:** check the local scope/provider/profile described in
  [launcher settings](launcher.md#settings). No browser key-entry form is used.
- **Launch failed:** expand launch diagnostics for the stage and code. CLI details
  remain in `.local/launches/<request>/commands.log`. Unexpected API failures are
  recorded in `.local/dashboard/errors.jsonl` without prompts, evidence, or keys. Failed requests are not
  automatically retried with new allowances.
- **Status unavailable:** the last saved work is retained. Use **Reconnect**, or
  inspect the local Temporal service and worker. The job might still be active.
- **Report changed:** reload and inspect the current registered report. Approval
  cannot be applied to bytes that differ from the native snapshot.
- **Dashboard not built:** run `make dashboard-build`, then reload.

The previous infrastructure console remains available at `/legacy`. `make panel`
serves an already-built React app; `make dashboard` also builds it first.

## Development and offline checks

```sh
make dashboard-build
make dashboard-test
npm --prefix frontend exec playwright install chromium
npm --prefix frontend run test:e2e
python3 -m unittest discover -s tests -p 'test_dashboard*.py'
.local/temporal-venv/bin/python -m unittest discover -s tests/temporal -p 'test_dashboard_flow.py'
```

Browser tests run a disposable local HTTP server and synthetic agents. The Temporal
integration test uses the real local service and replays workflow history, with
synthetic preparation/agent activities. Neither makes provider or target requests.

For frontend development, run `make panel PANEL_ARGS="--host 127.0.0.1"`, open its
token link, then run `make dashboard-dev`. Vite proxies API requests to port 8787;
use the same `127.0.0.1` hostname so the sign-in cookie is available.
