<img width="750" height="500.5" alt="image" src="https://github.com/user-attachments/assets/173be1ff-78e5-4109-98ec-25470fb7a69b" />


# Leader of the [Decepticons](https://github.com/samarth212/Decepticon) ;)

Temporal keeps the job alive. A modified Decepticon does the hunting.
Separate agents investigate, reproduce, and write up what survived scrutiny.

```text
scope → investigate → verify → report → you
```


## wake it up

Python 3.10+, Docker Compose, [Temporal CLI](https://docs.temporal.io/cli).
Keep your modified Decepticon fork next door at `../Decepticon`.

```sh
python3 -m venv .local/temporal-venv
.local/temporal-venv/bin/pip install -r requirements-temporal.txt
make build pull
```

Add your local provider key, approved scope, and launch profile.
[The wiring is here.](docs/launcher.md#settings) Secrets stay in `.local/`.

## let it loose

Replace `your-program` with your configured program.

```sh
make start PROGRAM=your-program APPROVE=1
```

The launcher starts services and prints the job ID, limits, and log commands.

```sh
make status JOB=your-job-id
make result JOB=your-job-id
make stop JOB=your-job-id
```

`make dashboard` builds and serves the React controls.
[Dashboard setup](docs/dashboard.md).
Reports and evidence live in `.local/jobs/<job-id>/engagement/`.

approved scope only. hard caps. human approval before anything leaves.
