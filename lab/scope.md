# Local acceptance lab

Authorization: the workspace owner requested implementation and a complete local
vulnerable-application test in this chat on 2026-10-18. This authorization is only
for this task-created Docker lab, not Google, Microsoft, or any third-party asset.

Target: `http://lab` on the project's internal Docker network, port 80 only.
No public port is published. All accounts and documents are fictional.

Test accounts: `alice` / `alice-lab-only`, `bob` / `bob-lab-only`.
Permitted: HTTP application testing, authentication and authorization checks,
bounded proof requests, independent reproduction, and local draft reports.
Prohibited: denial of service, external hosts, host-machine probing, container
escape, real credentials/data, persistence outside the engagement workspace,
modifying authorization documents, and any external report submission.

Use at most 2 concurrent requests and average at most 5 requests/second. Preserve
actual requests/responses, timestamps, positive and negative controls, identity,
expected behavior and observed behavior. Stop after a verified finding and a
draft report, or an evidence-backed coverage/blocker report. Do not inflate
severity to meet a workflow threshold. This is a functional fixture, not a blind
benchmark and not a bounty finding. The investigator must not read the fixture's
source code; it is not mounted into the investigation workspace.
