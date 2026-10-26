# Postmortem: sandbox arsenal build ENOSPC + Colima disk-growth failure loop

Date: 2026-10-21. Status: root cause identified; fix pending execution.

## What we were doing

Adding a capability layer to the hunting sandbox (nuclei, subfinder, httpx,
katana, dnsx, naabu, ffuf, gau, dalfox + Kali apt scanners + SecLists +
nuclei-templates) so Decepticon can actually hunt, not just direct. The
Dockerfile is sound; the builds kept dying with `no space left on device`,
and every attempt to grow the VM disk failed in a confusing loop.

## The evidence chain (what actually happened, in order)

1. **First arsenal build failed**: `exit code 9` — I had guessed version
   tags (nuclei v3.4.2 etc.) that don't exist. Fixed by querying the GitHub
   API for real latest tags (nuclei v3.11.1, subfinder v2.17.0, httpx
   v1.12.0, katana v1.8.0, dnsx v1.3.1, naabu v2.6.1, ffuf v2.3.0, gau
   v2.2.4, dalfox v3.2.4) and verifying every asset URL returns 200.

2. **Second failure**: `exit code 2` in the download layer. Bisected with
   isolated probe builds: downloads + unzip worked standalone. Root causes
   found: (a) the base image runs as a non-root user — needed `USER root`;
   (b) **dalfox's tar member is `dalfox-v3.2.4-linux-aarch64/dalfox`, not
   `dalfox`** — fixed with `--strip-components=1`. Both fixed; tool layer
   then built clean.

3. **Third failure**: SecLists `git clone` → `fatal: write error: No space
   left on device`. Investigation:
   - `colima ssh df -h /` → **`/dev/root 19G, 18G used, 95%`**
   - `limactl list` → instance `colima`, **DISK 20GiB**
   - Profile config (`$COLIMA_HOME/default/colima.yaml`) says **`disk: 100`**
     (set at VM creation this morning — never questioned until now)
   - Boot disk file `_lima/colima/disk`: **20G**, GPT with a 19G partition
   - Additional data disk `_lima/_disks/colima/datadisk`: **0 bytes**,
     never attached inside the guest (only vda + cidata vdc exist)
   - `_store/colima.json` says `disk_formatted: true, disk_runtime: docker`
     — stale/misleading; docker actually runs on `/` (root), confirmed by
     `df` showing `/var/lib/docker` on `/dev/root`
   - Docker usage at that point: 10.5GB images + ~10.75GB build cache on a
     19GB filesystem → ~1GB free. The arsenal layer (apt scanner set
     ~2-3GB with dependency trees like samba libs + SecLists ~5-7GB +
     nuclei-templates ~1GB) cannot fit. **The VM was simply born too
     small for its own config.**

## The disk-growth loop: everything tried and why each failed

Attempt 1 — `truncate -s 100G` the boot disk file while VM stopped, then
start. Result: `disk shrinking is not supported — Resize instance colima's
disk from 100GiB to 20GiB`. Analysis: Lima compares the **disk file size**
(100G) against **lima.yaml `disk:`** (20GiB) and refuses config < file.
Also: truncating to 100G on HFS+ is NOT sparse — it allocated the full
100GB of zeros over ~25 minutes and hammered disk I/O; `du` confirmed
100G physically allocated.

Attempt 2 — edit `_lima/colima/lima.yaml` `disk: 20GiB → 100GiB` directly.
Result: the file **reverted itself**. Colima regenerates lima.yaml from its
own template on every `colima start`, overwriting hand edits.

Attempt 3 — set `disk: 100` in every config that has the field
(`default/colima.yaml`, `_lima/colima/colima.yaml`, `_lima/colima/lima.yaml`)
simultaneously. Result: lima.yaml still came back as `disk: 20GiB` and the
same shrink-refusal fired. This is the key observation.

Attempt 4 — set everything back to 20, boot clean (worked — VM and the bug
bounty stack came back healthy), then try growth in the supported direction
(file 20G < config 100): stop, truncate file to 100G, hand-set lima.yaml to
100GiB, start. Result: interrupted mid-sequence, but the outcome was already
determined by attempt 3's behavior.

## Root cause

**Self-inflicted file-vs-config conflict.** The supported growth mechanism
(colima ≥0.5.3: set a larger `disk:` value — or `colima start --disk <n>` —
then stop/start; colima/Lima grows the guest; growth-only, never shrink)
was never actually exercised. Instead, Attempt 1 manually `truncate`-ed the
boot disk file to 100G while the instance config said 20GiB. From that
point on, every start compared the oversized file against the (smaller)
configured size and refused with `disk shrinking is not supported`. The
error is exactly what a tampered file produces; it was mistaken for
evidence that growth itself was impossible. Attempts 2-4 inherited the
poisoned state (and added hand-edited lima.yaml, which colima regenerates
anyway), so none of them tested the clean path either.

Contributing factors:
- HFS+ does not allocate sparsely: the truncate physically wrote ~80GB of
  zeros over ~30+ minutes, saturating the drive and hanging every process
  that touched the file — turning a config problem into an I/O incident.
- A genuine capacity problem existed underneath: the VM root was born at
  ~20GB (colima default; `disk: 100` in the profile config was never
  applied at creation), 18GB consumed by stack images + build cache, so
  the ~8-11GB arsenal layer legitimately could not fit.
- `syncDiskSize` behavior was initially misread as "forces original size";
  in reality it syncs config↔file and the conflict was our own file
  tampering.

## The fix (chosen)

**Recreate the VM untampered, then grow it via the supported path, and stop
baking bulk static data into images.**

Why this over alternatives:
- Moving docker data-root to the virtiofs-mounted host drive: overlay2
  doesn't work over virtiofs; docker would fall back to the vfs storage
  driver — full layer copies, glacial builds. Rejected.
- Growing the boot disk in place: impossible per above (colima limitation).
- Attaching/formatting the 0-byte additional data disk and moving
  /var/lib/docker to it: possible but fiddly ( Lima `format:` semantics,
  guest daemon.json edits, colima doesn't manage data-root moves), fragile
  across colima restarts. Rejected for reliability.
- Slimming the arsenal only: buys 2-3GB on a 1GB-free filesystem. Doesn't
  fix the underlying 20GB ceiling. Rejected.

Recreation is cheap here BY DESIGN: every image is pinned and scripted
(`make pull`, `make build`), config is generated (`make configure`),
engagement evidence lives on the host (`.local/engagement`), and the only
lost state is named-volume data (postgres/neo4j/langgraph) containing one
dead local-lab thread from this morning's acceptance tick. Nothing of value
survives only inside the VM.

### Procedure

```sh
colima delete -f        # removes the poisoned instance; config (disk: 100) survives
colima start            # fresh VM (if born at default size, follow with growth step)
# if limactl list shows < 100GiB:
colima stop && colima start --disk 100   # supported growth, colima owns the resize
limactl shell colima -- df -h /          # verify guest root ~100G
make wordlists          # clone SecLists + nuclei-templates to host .local/wordlists
make pull               # re-pull pinned base images
make build              # rebuild stack + arsenal layer (tool binaries only now)
make up                 # live profile (enjin is the configured program)
make preflight          # re-prove all gates
```

### Design changes folded into the rebuild

1. **SecLists + nuclei-templates move OUT of the sandbox image.** Clone on
   the host into `.local/wordlists/` (gitignored), bind-mount read-only into
   the sandbox via compose (`./.local/wordlists:/opt/wordlists:ro`). They
   are static reference data — same treatment as roe.json. Image shrinks by
   ~6-8GB, wordlists become updatable without image rebuilds.
2. Tool binaries (nuclei, ffuf, etc.) and the apt scanner set stay in-image
   — they're the executable capability, ~2-3GB total, trivial on 100G.
3. TOOLS.md keeps its paths (`/opt/wordlists/...`) because the mount lands
   at the same location.

## Prevention

- **Never manually truncate VM disk files or hand-edit `_lima/colima/lima.yaml`.**
  Colima owns both. Grow disks through the supported path only:
  `colima stop && colima start --disk <n>` (or set `disk:` in the config,
  then stop/start). Growth-only; shrinking requires recreation.
- The lesson from this incident is not "colima can't grow disks" — it can
  (v0.5.3+). The lesson is: a tampered disk file poisons every subsequent
  start with a misleading shrink-refusal, and the only exit is recreating
  the VM.
- On HFS+, truncating large files is physically expensive (no sparse
  allocation) — it writes real zeros for the entire extension and can
  lock the file for the duration. Never do it to live VM disks.
- Verify VM resources with `limactl list` (shows actual disk/memory) right
  after any create/recreate — the profile config value is not proof the
  guest got it. If creation didn't apply the size, grow via the supported
  path immediately, before filling the disk.
- Bulk static assets (wordlists, templates) never belong in container
  images when a read-only bind mount can serve them.
