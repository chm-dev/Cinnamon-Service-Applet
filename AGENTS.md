# AGENTS.md — project orientation

## What this is

A config-driven manager for up to 6 local `systemd --user` services, with
one command line and one Cinnamon panel applet (status lights + start/stop/
restart/logs menus). Environment: user `chm`, X11 + Cinnamon 6.8.7, Ubuntu,
systemd 259. The two main services are the agent's own runtime:

- `llama-glimmer` — llama-server on `127.0.0.1:8080`
- `dsh-web` — DeepSeek Harness GUI on `192.168.0.70:3080`

## Layout

| File | Purpose |
|---|---|
| `services.json` | **Single source of truth**: all services and parameters. |
| `stackctl.py` | Engine (Python 3 stdlib only): renders units, drives systemctl. |
| `manage-stack.sh` | Thin wrapper around `stackctl.py` — always use this. |
| `services-editor.py` | GTK4/libadwaita GUI editor (forms + Raw JSON tab). |
| `applet/` | Cinnamon applet source (`applet.js`, `metadata.json`, `icon.svg`), uuid `stack-status@chm`. |
| `desktop/*.desktop` | Desktop-entry templates (`@DAEMON_DIR@` substituted by `install.sh`). |
| `units/` | **Generated** units + llama launchers — gitignored, never edit by hand. |
| `install.sh` / `uninstall.sh` | Deploy (symlinks + render) / remove deployment. |

Deployment is symlink-based from this repo: `applet/` →
`~/.local/share/cinnamon/applets/stack-status@chm`, `units/*.service` →
`~/.config/systemd/user/`. Re-run `install.sh` only after moving the
project or changing `desktop/*.desktop`.

## Service model (`services.json`)

- `type: "llama-server"` + a `llama` parameter block (binary, models, ctx,
  sampling, spec decoding…) — `render` builds the unit and a generated
  `units/<id>.launch.sh` (launch-time env only: batch, tree drafts, date).
  Otherwise a generic service with an `exec` argv list.
- `enabled` (default true): `false` skips unit rendering and `start`/`stop`
  with no arguments, and hides the service from the applet.
- `hidden` (default false): applet-only state. Stays in config, unit still
  rendered, still startable; no dot or menu entry in the applet.
- `autostart` (default false): adds `[Install]`; only then does
  `enable`/`disable` do anything. Max 6 services.
- `readouts` (top-level, separate from `services`): applet-only polled
  text, no unit and not counted toward the 6-service cap (max 6). Each
  has `exec` (argv list, no shell), `regex` with capture groups, optional
  `format` (`{n}` / `{n:.Nf}`) + `scale` (numeric specs only, e.g.
  MiB→GB), its own `poll_seconds` and `timeout_seconds`, `hidden`
  (default false; true hides it from the panel), `fallback`.
  Validated by `stackctl.validate`; shown in the order their top-level
  key appears in `services.json`, one tab per readout in the GUI editor.
  Applet polls each async
  via `Gio.Subprocess` (cancel on timeout) — never sync, or a hung
  command freezes the panel.

## Commands

```sh
./manage-stack.sh render [--check]   # regenerate units + daemon-reload
./manage-stack.sh start|stop|restart|status|logs [id ...]  # no id = all enabled
./manage-stack.sh list | validate | is-active <id>
./manage-stack.sh add|remove|set|unset|enable|disable|hide|unhide ...
./manage-stack.sh edit | edit-gui    # $EDITOR / GTK editor, then render
```

After an edit: `services.json` → `render`; `applet/*` → `cinnamon --replace`;
`stackctl.py` / `services-editor.py` → nothing (picked up on next run).

## Hard rules

1. **Never start/stop/restart/enable/disable a live service on your own.**
   `llama-glimmer` and `dsh-web` are this agent's own model and GUI — touching
   them kills the session. Prepare files and verify read-only; the user
   transitions services manually. Only render-only operations are safe
   (`render`, `validate`, `hide`/`unhide` — they never restart anything).
2. **Manual only.** No `systemctl enable`, no `loginctl enable-linger`,
   `autostart` stays false unless the user explicitly asks otherwise.
   `Restart=on-failure` (intentional stops stay stopped).
3. **Never hand-edit `units/` or the symlinked copies.** Edit
   `services.json` (via `edit`/`edit-gui`/`add`/`set`) and `render`.
   `render` refuses to touch hand-written units and removes stale generated ones.
4. **Applet invariants** (Cinnamon 6.8):
   - The right-click context menu holds base-class cached items
     (separator/About/Configure/Remove) created once by
     `finalizeContextMenu()`. Rebuild only the applet's own tracked items
     (`_contextItems`), re-inserted at the front — never `removeAll()` it.
     The left-click menu is ours alone and may use `removeAll()`.
   - The poll timeout callback must be try/catch-wrapped and always return
     `GLib.SOURCE_CONTINUE`; an exception kills the timer and the dots
     stick.
   - Readout timers are per-readout; `_buildWidgets()` must stop them
     (`_stopReadoutPolls()`) before rebuilding, and `onAppletRemoved()`
     must stop them too, or reloads stack duplicate polls.
   - `_buildWidgets()` must reset `this._stacked = null` before
     `_applyLayout()`, or config-reload rebuilds leave the actor empty.
   - `St.BoxLayout` GIR here lacks `add(params)`/`pack_start`: use actor
     properties `x_expand`/`y_expand` + `x_align`/`y_align`.
   - Services are `hidden`-filtered in `_parseServices()`; an all-hidden
     config parses to `[]` (valid) — only unparseable configs fall back
     to `FALLBACK_SERVICES`.
5. **GUI editor**: single-instance — a stale process holding the app id
   makes new launches exit 0 silently. Find it by scanning `/proc/*/cmdline`
   for an exact `services-editor.py` argument match and kill by PID.
   **Never `pkill -f` with a pattern that also appears in your own command
   line** (it kills your own shell). Nothing is written until Save (Ctrl+S).
6. **Verify before claiming done**: `python3 -m py_compile stackctl.py
   services-editor.py`, `node --check applet/applet.js`,
   `./manage-stack.sh validate`, `./manage-stack.sh render --check`.
   Applet reload: `cinnamon --replace > /tmp/cinnamon-replace.log 2>&1 &`,
   wait ~6 s, then `grep -aiE 'stack-status|JS ERROR' /tmp/cinnamon-replace.log`
   (`-a`: the log may contain NUL bytes). The agent cannot see the panel —
   visual results are confirmed by the user via screenshot.
7. **Commit only if asked.** Changes stay uncommitted otherwise.
