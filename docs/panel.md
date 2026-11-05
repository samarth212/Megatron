# Control panel

The main panel is now the React operator dashboard. See [dashboard setup and use](dashboard.md).

```sh
make dashboard
```

It binds to the Tailscale IPv4 when available, otherwise loopback. Override with
`make dashboard PANEL_ARGS="--host 127.0.0.1 --port 9000"`.
Open the authenticated link printed in the terminal. The token is stored in
`.local/secrets/panel.token`; anyone with panel access and that token can operate
and approve jobs. The browser receives no provider credentials.

The dashboard starts fresh jobs through the deterministic launcher, shows
investigation stages separately from Temporal status, and stores local human
review decisions. Jobs keep running independently of the browser.

## Infrastructure console

The previous console remains at `/legacy` for explicit configuration,
preflight, container, and worker administration. Its **Start job** action uses
`make run` for an already prepared named job. The React **Start investigation**
action instead invokes the full `scripts/start.py` admission pipeline.

`make panel` starts the server without rebuilding the frontend. Stop the selected
investigation before doing runtime maintenance. Stopping the panel or shared
worker does not itself stop job containers. Use the selected job's stop action
and check confirmation.
