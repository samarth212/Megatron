# Runbook: hunting a HackerOne bounty with the rig

From HackerOne program page → live engagement, through the admission gates.
Every step below is a hard gate — the rig cannot touch a HackerOne asset
unless you authored the program file, compiled it, and signed the digest.

## 1. Pick the program and read the policy

On hackerone.com, open the policy page and pull out the facts that go into
the rig:

- **Scope** — the in-scope host list/wildcards (e.g. `*.example.com`), and
  anything explicitly excluded
- **Automation rules** — "automated scanning permitted with rate caps" or
  similar. If it says manual-only or bans automated tooling, **that program
  is not rig-compatible** — pick another. The rig's whole posture is
  "bounded, compliant, machine-limited," so policies that welcome it are the
  fit (DoD public scope, newer programs, wide VDPs)
- **Exclusions** — often things like support portals, status pages,
  third-party SaaS on subdomains. Those go in `out_of_scope`

## 2. Create the program definition

```sh
mkdir -p programs/<program-name>
cp templates/program.json programs/<program-name>/
cp templates/scope-program.md programs/<program-name>/scope.md
```

Fill in `program.json` — every field from the policy:

```json
{
  "kind": "vdp",
  "platform": "hackerone",
  "policy_url": "https://hackerone.com/<program>",
  "authorization": "Operator authorized <program> testing in chat on 2026-10-21",
  "targets": ["*.example.com", "example.com"],
  "out_of_scope": ["support.example.com"],
  "rate_limits": {
    "max_concurrent_connections": 2,
    "min_inter_request_delay_ms": 500
  },
  "window": { "start": "2026-10-21", "end": "2026-11-21" },
  "stop_after_verified_findings": 1
}
```

Edit `scope.md` — paste the actual policy's permitted/prohibited lists into
it. This file is mounted read-only into the engagement; it's what the
investigator reads as its brief.

**Validation floors to know:** targets must be `*.domain.tld` shape,
delay ≥ 200ms, concurrency ≤ 4, window end ≥ start. Invalid admission fails
before anything compiles.

## 3. Configure, approve, verify

```sh
make configure PROGRAM=<program-name> JOB=my-investigation  # new isolated job
make approve JOB=my-investigation        # approval of this job’s exact scope bytes
make up JOB=my-investigation             # boots this job’s live profile
make preflight JOB=my-investigation      # checks this job’s deployment
```

What `preflight` proves before a single request goes out:

- roe digest matches your approval — any scope edit after approve = hard fail
- `machine_enforcement.mode: enforce`, in-scope list non-empty, window unexpired
- live sandbox on exactly `labnet + targetnet`, no published ports, no
  docker socket
- nftables policy **loaded and blocking** — it probes a known out-of-scope
  host and asserts the connection is refused

Only after these checks does the launch activity start Decepticon.

## 4. Run it

Start the local Temporal service and shared worker as described in
[Temporal setup](temporal.md), then:

```sh
make run JOB=my-job       # submit once and return
make status JOB=my-job    # workflow phase and handles
make result JOB=my-job    # wait for outcome and report paths
```

Temporal monitors the saved Decepticon run. Decepticon retains its investigation,
independent reproduction, and draft reporting logic. Run or monitoring failures
require attention; Temporal does not send model-generated continuation messages.

## 5. Review the result

`ready_for_review` means the run succeeded and its saved report and verified-status
markers exist. Inspect raw requests, timestamps, controls, and reproduction limits
before deciding whether the finding is real. Reports stay under the selected
job's `engagement/report/`. Nothing submits automatically.

Use `make stop JOB=my-job` and inspect `make result JOB=my-job` for stop confirmation.
`make stack-stop JOB=my-job` separately stops that job's containers.

## Reminders that keep this safe

- Create a new job to change scope after submission. Do not edit an active job
  or delete its Temporal records to force a restart.
- To switch back to the lab: `make configure PROGRAM=local-lab && make up
  && make preflight`
- HackerOne policies also usually exclude social engineering, physical
  testing, DoS, and spam — those are already in the prohibited defaults,
  keep them there

The whole gate structure means: the only way the rig ever touches a
HackerOne asset is if you wrote the program file, compiled it, and signed
the digest yourself. The model can't widen it, the agent can't rewrite it,
and preflight re-proves it every turn.
