# Local bug-bounty agent lab

OpenCode supervises an unchanged, pinned Decepticon deployment. Both use
`glm-5.3-uncensored` through 7api. A durable local controller owns liveness and
wakes OpenCode when a decision is needed; Decepticon owns the investigation,
independent verification and reporting.

Only the synthetic application in [lab/scope.md](lab/scope.md) is authorized. No
real target, no external submission.

## Architecture

```
 launchd ──▶ controller ──▶ OpenCode ──▶ Decepticon ──▶ .local/engagement/
             (liveness)     (decides)    (investigates)  evidence, findings,
                 ▲                            │           report
                 └────── saved evidence ◀──────┘
```

- **Controller** (`scripts/supervise.py`) — durable state, single-controller
  lock, retry backoff, duplicate-run prevention. It never tests a target.
- **OpenCode** — makes the supervisory decision for one bounded turn using only
  allowlisted MCP tools.
- **Decepticon** — runs its own `bug-bounty` workflow: investigate, verify with
  independent reproduction, draft the report. Source is unmodified.
- **Artifacts** (`supervisor/artifacts.py`) — read-only, paginated access to
  saved evidence.

Completion is read from files, not model prose: a draft report plus a finding
marked `verification_status: verified` moves the controller to `report_review`.
Scope or isolation failures cancel and stop. Transient outages back off and
retry. A draft is never submitted automatically.

## Operation

```sh
make pull           # pull only the pinned external base images (up uses --pull never)
make up             # start pinned images; never rebuilds or pulls implicitly
make preflight      # authorization, network, mounts, firewall, connectivity
make tick           # one bounded supervisory turn, then return
make run            # persistent controller in the foreground
make status         # saved state and live container status
make test           # controller and adapter boundary tests
make stop           # stop this project's containers; preserve evidence
```

Background service:

```sh
python3 scripts/service.py install|start|status|stop
python3 scripts/supervise.py pause|resume
```

`resume` takes effect on the next tick; an in-flight model call finishes first.
This v1 admits one local lab job.

## Layout

| Path | Purpose |
|---|---|
| `compose.yaml` | Control and internal lab networks, local-only API bindings, persistent graph storage, no Docker socket in agents |
| `supervisor/control.py` | Launch adapter fixing target, name, workflow and credentials |
| `supervisor/artifacts.py` | Read-only saved-evidence access |
| `scripts/` | Configure, preflight, provider check, controller, service |
| `lab/` | Synthetic vulnerable application and its scope |
| `.local/` | Ignored: evidence, supervisor state, credentials, upstream pin |

The sandbox has no Internet route. Authorization is verified before supervisory
work, and a separate image layer supplies nftables without editing upstream
Decepticon source.

## Setup

Requires macOS with a Docker daemon (Colima or Docker Desktop), Python 3 and
Node/npm. Pins: OpenCode `1.19.3`, Decepticon
`409ac92c0c3ee297cc74fbe0e5fdbe259168f42e`.

```sh
mkdir -p .local/upstream .local/opencode .local/secrets
chmod 700 .local/secrets
git clone https://github.com/BitterSecurity/Decepticon.git .local/upstream/decepticon
git -C .local/upstream/decepticon checkout --detach 409ac92c0c3ee297cc74fbe0e5fdbe259168f42e
npm install --prefix .local/opencode --save-exact opencode-ai@1.19.3
```

Write `.local/secrets/provider.json` with `base_url`, `api_key` and `model`.
Endpoint `https://7api.st/v1`, model `glm-5.3-uncensored`. Never pass the key on a
command line.

Start the Docker daemon before the stack. With Colima, keep the VM — and
therefore every image layer and the build cache — on the external drive by
pointing `COLIMA_HOME` there; the daemon then depends on that drive staying
mounted:

```sh
export COLIMA_HOME=/Volumes/Samsung/colima
colima start --cpu 6 --memory 10 --disk 100 --vm-type vz --vz-rosetta
```

```sh
make configure build pull up preflight provider-check
```

`make configure` preserves existing authorization; an expired scope needs
operator review. `make pull` fetches only the pinned base images, since `make up`
runs `--pull never`. `make provider-check` verifies tool-calling compatibility once.
