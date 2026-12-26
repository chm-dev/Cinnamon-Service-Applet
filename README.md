# Services as systemd --user services (config-driven)

Up to 6 background services, one config file, one command, one panel
applet. Currently: **llama-glimmer** (llama-server, 127.0.0.1:8080) and
**dsh-web** (DeepSeek Harness UI, 192.168.0.70:3080) — both `active`.

## Why systemd, not background scripts?

Decided 2026-12-26, after both services already ran this way. Plain
`nohup ... &` would lose:

- **Crash restart** — `Restart=on-failure` restarts a crashed service;
  an intentional `stop` stays stopped.
- **Reliable status** — `systemctl --user is-active` is what the panel
  applet polls (no PID files, no stale PIDs).
- **Clean stop** — systemd kills the whole process tree; a backgrounded
  shell often orphans children.
- **Logs** — one place: `journalctl --user`.

So the units stay systemd. What changed: units are now **generated** from
one config file instead of hand-written, so adding/removing/changing a
service is a config edit, not a new unit file.

## Files

| File | Purpose |
|---|---|
| `services.json` | **Single source of truth.** All services, parameters, health URLs. |
| `stackctl.py` | Engine (Python 3, stdlib only): renders units, drives systemctl. |
| `manage-stack.sh` | Thin wrapper around `stackctl.py` — use this one. |
| `~/.config/systemd/user/<id>.service` | Generated from `services.json` — never edit by hand. |
| `~/.local/share/cinnamon/applets/stack-status@chm/` | Panel applet, reads `services.json` and reloads it when it changes. |
| `~/.local/share/applications/*-services.desktop` | Start / Stop / Logs / Edit Services Config shortcuts. |

## Day-to-day

```sh
cd ~/Build/Daemon
./manage-stack.sh start            # all enabled services, waits for HTTP
./manage-stack.sh start llama-glimmer   # one service
./manage-stack.sh stop|restart|status|logs [id ...]
./manage-stack.sh list             # config + live state
```

Start/stop/restart with no id = all enabled services. `start` waits for
each service's `health_url` (up to `health_timeout` seconds).

## Changing parameters

Quick env-var change (re-renders, restarts that service if it was active):

```sh
./manage-stack.sh set llama-glimmer CTX=131072
./manage-stack.sh set dsh-web DSH_FOO=bar   # env only — see note below
./manage-stack.sh unset llama-glimmer CTX
```

Note: `set`/`unset` only touch `env`. Changing the command line itself
(e.g. DSH `--host`/`--port`, which live in `exec`) needs `edit`:

```sh
./manage-stack.sh edit        # opens services.json in $EDITOR, then renders
```

Then `render` regenerates the units and runs `daemon-reload`:

```sh
./manage-stack.sh render            # regenerate units from services.json
./manage-stack.sh render --check    # verify only; exit 1 if out of date
./manage-stack.sh validate
```

## Adding / removing a service

```sh
# Add (starts nothing — you run `start <id>` yourself):
./manage-stack.sh add myapp --label MYA --name "My App" \
    --exec "/usr/bin/python3 /opt/app/server.py --port 9000" \
    --workdir /opt/app --env A=1 --health-url http://127.0.0.1:9000/

# Add but keep it out of the panel / start-all until you're ready:
./manage-stack.sh add myapp --label MYA --name "My App" --exec "..." --disabled

# Remove: stops it first if active, drops the unit and the config entry:
./manage-stack.sh remove myapp
```

`--exec` is one shell-quoted string, split into argv tokens — no shell
is involved at runtime, so systemd runs exactly what you wrote. Use
`--autostart` to get an `[Install]` section (then `enable` starts it at
login). `enabled: false` in the JSON hides a service from the applet and
from `start`/`stop` with no arguments, without deleting its definition.

## Config format (`services.json`)

```json
{
  "version": 1,
  "terminal": "velocitty",
  "poll_seconds": 5,
  "services": [
    {
      "id": "llama-glimmer",
      "label": "LLA",
      "name": "Llama (glimmer)",
      "description": "Local llama-server (Glimmer Turbo)",
      "exec": ["/usr/bin/env", "bash", "/home/chm/Build/glimmer-turbo/serve.sh"],
      "working_dir": "/home/chm/Build/glimmer-turbo",
      "env": { "PORT": "8080", "CTX": "262144" },
      "after": "network.target",
      "restart": "on-failure",
      "restart_sec": 5,
      "health_url": "http://127.0.0.1:8080/",
      "health_timeout": 60,
      "autostart": false,
      "enabled": true
    }
  ]
}
```

- `id`: lowercase letters, digits, `. _ -` — becomes `<id>.service`.
- `label`: 1–6 chars shown in the panel. `name`: menu text.
- `exec`: argv tokens. `serve.sh` has no shebang, hence the `bash` prefix
  (systemd's `execve` fails with 203/EXEC otherwise).
- Defaults when omitted: `after=network.target`, `restart=on-failure`,
  `restart_sec=5`, `autostart=false`, `enabled=true`.
- Max **6** services. `render` refuses more.

## Panel applet

Reads `services.json` on load and re-checks its mtime every poll, so
adding/removing a service appears without restarting Cinnamon. Layout:
side-by-side normally; stacked vertically when the panel is tall enough
for every row (~16px per row, min 32px) — with 6 services it stays
horizontal. Left/right-click menus: one submenu per service
(Start/Stop/Restart/Logs) plus **All services** (start/stop/restart all,
logs, status, refresh, edit config).

## Autostart (opt-in, currently off)

`autostart: true` + `render` adds `[Install]`; then:

```sh
./manage-stack.sh enable        # all autostart services
./manage-stack.sh enable llama-glimmer
```

Surviving logout/reboot additionally needs `loginctl enable-linger`
(sudo, once). Both current services have `autostart: false` — manual
only, as before.
