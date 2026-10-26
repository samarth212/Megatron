# Tools available in this sandbox

All scope and rate limits still apply. The RoE middleware caps HTTP tooling
(2 concurrent connections, 500ms between requests). Tools with their own
packet engines MUST be invoked with compliant rate flags as shown — the
firewall fences destinations, the program policy rates requests.

## Recon

- `dig`, `whois` — DNS/WHOIS (egress only to allowlisted hosts)
- `subfinder -d <domain> -silent` — passive subdomain enumeration (OSINT
  sources must be allowlisted in program.json `osint_egress_hosts`)
- `gau <domain>` — known URLs from Wayback/Common Crawl (needs
  web.archive.org + index.commoncrawl.org allowlisted)
- `httpx -u <url> -title -tech-detect -status-code` — probe/fingerprint
- `katana -u <url> -d 2 -jc -rate 2` — crawler for endpoint discovery
- `dnsx -d <domain> -silent` — DNS probing/resolution
- `whatweb <url>` — tech fingerprinting
- `linkfinder.py -i <url-or-js-file> -o cli` — endpoint extraction from JS
- `secretfinder.py -i <js-url>` — secrets/keys in JS

## Discovery / fuzzing

- `ffuf -u https://HOST/FUZZ -w /opt/wordlists/seclists/Discovery/Web-Content/raft-medium-directories.txt -rate 2 -t 2 -mc all` — content discovery. ALWAYS pass `-rate` and `-t` at or below the RoE caps
- Wordlists in /opt/wordlists/seclists (SecLists full tree) and
  /opt/wordlists/dirb: raft-*, common.txt, burp-parameter-names.txt,
  api/, Authentication/, UserPasswd/

## Scanning / verification

- `nuclei -u <url> -rl 2 -c 2 -severity medium,high,critical -tags exposure,misconfig,takeover -t /opt/nuclei-templates` — template scanner. ALWAYS `-rl`/`-c` capped. Output is a candidate lead, never a finding by itself
- `nikto -h <url> -Tuning 123bde` — classic web scanner (no DoS tunings)
- `wapiti <url> -m common` — black-box web scanner
- `sqlmap -u <url> --batch --level 2 --risk 1 --delay 0.5 --threads 2` — SQLi. ALWAYS `--delay` and `--threads` capped. Bounded probing only; never dump beyond proof-of-concept rows
- `dalfox url <url> --rate 2 --only-poc r` — XSS verification (blind only with operator-provided callback host)
- `nmap -Pn -sV -p- --max-rate 2 -T2 <in-scope-host>` — port/service discovery. ONLY in-scope hosts, `--max-rate` mandatory
- `naabu -host <in-scope-host> -rate 2 -c 2 -silent` — port scan alternative, capped
- `hydra -l <user> -P /opt/wordlists/seclists/Passwords/Common-Credentials/10-million-password-list-top-100.txt -t 2 -W 1 <host> http-post-form` — auth brute force ONLY against operator-provided test accounts' login endpoints; never live user accounts

## Utility

- `jq`, `curl`, `wget`, `netcat`, `socat`, `openssl s_client`, `ping`,
  `traceroute`, `dnsutils` — manual verification and evidence capture

## Discipline (non-negotiable)

- Never point any tool outside the in-scope hosts; the nftables fence drops
  it and repeated attempts kill the engagement
- Every scanner hit is a lead, not a finding: candidates go through the
  verifier workflow with positive/negative controls before reporting
- Prefer the smallest request set that answers the question
- Auth brute force and password spraying are last-resort, test-accounts-only
