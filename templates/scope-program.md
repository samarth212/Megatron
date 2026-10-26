# Program scope: <program-name>

Authorization: the workspace owner authorized this program in <where, when>.
This scope is operator-authored; it is mounted read-only into the engagement
workspace and must never be rewritten by the investigator.

Platform: <hackerone|bugcrowd|intigriti|direct>. Policy: <policy URL>.

Targets: only the host patterns in program.json. Anything not matching them is
out of scope, including third-party services referenced by the target.

Permitted: in-scope HTTP application testing, authentication and authorization
checks, bounded proof requests, independent reproduction, local draft reports.

Prohibited: denial of service, social engineering, out-of-scope hosts,
host-machine or container-internal probing, real credentials not provided by
the operator, persistence outside the engagement workspace, modifying
authorization documents, and any external report submission. Drafts stay
local for human approval; submission is manual.

Rate limits: as configured in program.json (machine-enforced by the RoE
middleware and the sandbox firewall).

Evidence: preserve actual requests/responses, timestamps, positive and
negative controls, identity, expected behavior and observed behavior. A
truthful coverage/blocker report is preferable to a fabricated finding. Do not
inflate severity.
