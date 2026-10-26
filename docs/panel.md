# Control panel

A local web console for operating the rig from any device on your Tailscale
network (phone, laptop). It shows live status and runs the same `make` targets
you'd run by hand — it adds no new capability and does not bypass the scope or
approval gates.

## How the pieces fit together

```
  make panel ──▶ scripts/panel.py  (stdlib HTTP server, bound to your tailnet IP)
                      │
                      ├─ reads   state.json, roe.json (scope), docker compose ps,
                      │          findings/ reports/  → the status you see
                      │
                      └─ runs    make <target> / supervise.py / service.py
                                 (one allowlisted action at a time)

  launchd ──▶ controller (supervise.py) ──▶ OpenCode ──▶ Decepticon ──▶ .local/engagement/
              durable liveness             decides turn   investigates    evidence, findings,
                                                                          report
```

The panel is just the operator's remote control. The **controller** (run under
launchd) is what actually keeps the engagement alive and wakes the agent when a
decision is needed. You can run the controller without the panel, and the panel
without the controller — they talk only through files (`state.json`) and the
`make`/`service` commands.

## Starting the panel

```sh
make panel
```

It prints a token link, e.g.

```
  open:   http://100.123.238.16:8787/?token=…
```

- It binds to your **Tailscale IPv4** by default, so it's reachable from the
  tailnet but not your LAN or the public internet.
- Open the link once on a device; the `?token=…` sets a cookie and that device
  stays signed in. Bookmark the bare `http://100.123.238.16:8787/`.
- Override the bind with `make panel PANEL_ARGS="--host 127.0.0.1 --port 9000"`.
- Stop it with `pkill -f scripts/panel.py`.

The token lives in `.local/secrets/panel.token` (gitignored, `0600`). Anyone on
your tailnet who has the link can drive the rig, **including Approve RoE** — treat
it like a key. To rotate it, delete that file and relaunch.

## What the dashboard shows

| Panel | Meaning |
|---|---|
| **State pill** (top) | The controller phase: `ready`/`supervising`/`monitoring` (green), `retry_wait`/`report_review` (amber), `needs_attention`/`paused` (red). |
| **Supervisor** | Phase, turns/failures, countdown to next tick, whether the launchd service is loaded, last update time, and the agent's last turn summary. |
| **Containers** | `docker compose ps` for the active profile — per-service state and health. Shows a connection error until the Docker daemon is up. |
| **Scope & approval** | The compiled engagement name, type, testing window, in-scope targets, and whether `roe.json` is **approved** (exact-byte digest match). |
| **Evidence** | Count of findings, how many are `verification_status: verified`, and draft reports saved. |
| **Job output** | Live tail of the last action you ran from the panel. One job runs at a time. |

## Starting the rig from the panel

The **program dropdown** (top right) picks which engagement everything acts on.
`local-lab` is the synthetic fixture; the others are your authorized live
programs under `programs/`.

### First time for a program (or after any scope change)

Do these in order. Each maps to a button:

1. **Apply / Configure** — pick the program in the dropdown, then click. Runs
   `make configure`, which compiles `roe.json` from `programs/<name>/program.json`.
   For a live program this **clears any prior approval**.
2. **Stack up** (Containers panel) — starts the pinned containers
   (`make up`). Needs the Docker daemon running first (`colima start`).
3. **Approve RoE** (Scope panel) — writes the exact-byte approval digest. Read
   the in-scope list first; this authorizes red-team actions within that scope.
   The approval pill flips to green.
4. **Preflight** — verifies authorization, network isolation, mounts, and the
   scoped firewall. It **fails closed**; fix anything red before continuing.
5. **Provider check** (once) — confirms the model provider does tool-calling.

> Build and image pulls (**Build**, **Pull images**) are normally one-time setup
> done from the terminal; they're on the panel for convenience but take a while.

### Running the engagement

- **Install service** then **Start** — loads the launchd controller so it ticks
  on its own (every ~15s) and survives reboots. This is the normal "run it" path.
- **Tick once** — runs a single controller pass *now* instead of the persistent
  loop: re-checks scope via preflight, reads progress, and, if a decision is
  needed, runs one bounded (≤15 min) supervisory turn. It does real work against
  the **active** program's scope — it is not a status refresh.
- **Pause** / **Resume** — queued; take effect on the next tick. An in-flight
  model call finishes first.
- **Stop service** — unloads the launchd controller (containers keep running).
- **Stack stop** — stops the containers (`make stop`); evidence is preserved.

### How it finishes

Completion is read from saved files, never from model prose: once a draft report
exists and enough findings are marked `verification_status: verified` (the RoE's
`stop_after_verified_findings`), the state pill goes to `report_review` and the
Evidence panel shows the counts. **Nothing is ever submitted automatically** —
drafts stay local for you to review and send by hand.

## Safety model

- The panel only runs a fixed allowlist of actions; free-form commands are
  rejected. Every action is an existing `make` target or `supervise.py`/
  `service.py` subcommand.
- It never reads or returns the secret files in `.local/secrets`
  (`stack.env`, `provider.json`, `runtime.json`). Scope (`roe.json`) is shown
  because it's authorization, not a credential.
- Configure → Approve → Preflight is the authorization chain, and the panel
  preserves it: configuring clears approval, approval is an exact-byte digest, and
  preflight fails closed. The agent never reaches the panel.
