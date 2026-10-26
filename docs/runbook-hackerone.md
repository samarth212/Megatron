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

Only after all of that does the controller admit turns.

## 4. Run it

```sh
make run        # persistent controller (foreground)
# or:
make tick       # one bounded supervisory turn
```

Per turn: preflight re-checks → OpenCode supervises → Decepticon
investigates through the scoped path → rate limits enforced in middleware +
nftables → findings need independent reproduction (positive + negative
controls) → draft report lands in `.local/jobs/<job-id>/engagement/report/`.

```sh
make status     # phase, snapshot, verified findings
```

## 5. What you get and what you do with it

The controller stops itself at `report_review` — one verified finding +
draft report, or a blocker/coverage conclusion. **Nothing is ever submitted
automatically.** You read the draft in `.local/jobs/<job-id>/engagement/report/`, verify
the evidence chain yourself (raw requests, timestamps, controls), and
submit through HackerOne's UI manually if it holds up.

## Reminders that keep this safe

- **First live program should be a wide, automation-tolerant VDP** — DoD
  public scope is ideal proving ground; a rate mistake there costs nothing
- If you edit `program.json` mid-run: `make configure && make approve &&
  make preflight` again — the old approval is dead the moment roe changes
- To switch back to the lab: `make configure PROGRAM=local-lab && make up
  && make preflight`
- HackerOne policies also usually exclude social engineering, physical
  testing, DoS, and spam — those are already in the prohibited defaults,
  keep them there

The whole gate structure means: the only way the rig ever touches a
HackerOne asset is if you wrote the program file, compiled it, and signed
the digest yourself. The model can't widen it, the agent can't rewrite it,
and preflight re-proves it every turn.
