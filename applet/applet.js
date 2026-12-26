const Applet = imports.ui.applet;
const Clutter = imports.gi.Clutter;
const Gio = imports.gi.Gio;
const GLib = imports.gi.GLib;
const PopupMenu = imports.ui.popupMenu;
const St = imports.gi.St;

// Service list comes from services.json (the single source of truth shared
// with manage-stack.sh / stackctl.py). Editing that file — or `manage-stack.sh
// add/remove` — updates this applet on the next poll, no cinnamon restart.
// FALLBACK_SERVICES only apply if the config is missing or unparseable.
const CONFIG_PATH = '/home/chm/Build/Daemon/services.json';
const MANAGE_SCRIPT = '/home/chm/Build/Daemon/manage-stack.sh';
const FALLBACK_SERVICES = [
    { id: 'llama-glimmer', label: 'LLA', name: 'Llama (glimmer)', unit: 'llama-glimmer.service' },
    { id: 'dsh-web', label: 'DSH', name: 'DSH web', unit: 'dsh-web.service' },
];
const MAX_SERVICES = 6;
const DEFAULT_POLL_SECONDS = 5;
const DEFAULT_TERMINAL = 'velocitty';
const COLOR_ON = '#3fb950';
const COLOR_OFF = '#e5484d';
// Stack vertically only when the panel is tall enough for every row:
// services are grouped in columns of at most 2, so a 32px panel (two
// ~16px rows) is enough at any service count: 4 services become
// 2 columns x 2 rows, 5 become 2+2+1, etc.
const STACK_MIN_HEIGHT = 32;
const STACK_MAX_PER_COLUMN = 2;

class StackStatusApplet extends Applet.Applet {
    constructor(metadata, orientation, panelHeight, instanceId) {
        super(orientation, panelHeight, instanceId);

        this._state = {};        // unit -> boolean (active?)
        this._dots = {};         // unit -> St.Label (coloured ● glyph)
        this._labels = {};       // unit -> St.Label (short label)
        this._groups = [];
        this._columns = [];      // St.BoxLayout columns holding the groups
        this._timeoutId = 0;
        this._terminal = DEFAULT_TERMINAL;
        this._pollSeconds = DEFAULT_POLL_SECONDS;
        this._configMtime = -1;  // mtime of the config we last built from
        this._stacked = null;    // null until the first _applyLayout()
        this._services = [];

        this._loadConfig();
        this._buildWidgets(panelHeight);
        this.set_applet_tooltip('Services status');

        // --- left-click menu ----------------------------------------------------
        this.menuManager = new PopupMenu.PopupMenuManager(this);
        this.menu = new Applet.AppletPopupMenu(this, orientation);
        this.menuManager.addMenu(this.menu);
        this._populateMenu(this.menu);

        // --- right-click (applet) context menu: same submenus ----------------
        // finalizeContextMenu() appends About/Remove after these, once,
        // at load. Keep our own items tracked so _rebuildContextMenu()
        // can replace just ours and leave the base class's cached items
        // (separator/About/Remove) untouched.
        this._contextItems = this._populateMenu(this._applet_context_menu, true);

        this.actor.connect('button-release-event', (actor, event) => {
            if (event.get_button() === Clutter.BUTTON_PRIMARY) {
                this.menu.open();
                return Clutter.EVENT_STOP;
            }
            return Clutter.EVENT_PROPAGATE;
        });

        this._refresh();
        this._timeoutId = GLib.timeout_add_seconds(
            GLib.PRIORITY_DEFAULT, this._pollSeconds, () => {
                // Never let a reload problem kill the poll timer: an
                // exception in a GLib timeout callback removes the source,
                // which used to leave the lights stuck red.
                try {
                    this._maybeReloadConfig();
                } catch (e) {
                    global.logError('stack-status: config reload failed: ' + e);
                }
                try {
                    this._refresh();
                } catch (e) {
                    global.logError('stack-status: refresh failed: ' + e);
                }
                return GLib.SOURCE_CONTINUE;
            });
    }

    onAppletRemoved() {
        if (this._timeoutId) {
            GLib.source_remove(this._timeoutId);
            this._timeoutId = 0;
        }
    }

    // --- config ----------------------------------------------------------------
    // GLib load_contents returns a Uint8Array; decode it without relying on
    // TextDecoder being exposed as a global in this GJS build.
    _decodeBytes(bytes) {
        if (typeof TextDecoder !== 'undefined')
            return new TextDecoder().decode(bytes);
        let out = '';
        for (let i = 0; i < bytes.length; i++)
            out += String.fromCharCode(bytes[i]);
        return out; // ASCII-safe fallback; services.json is normally ASCII
    }

    _readConfig() {
        try {
            const file = Gio.File.new_for_path(CONFIG_PATH);
            const [ok, contents] = file.load_contents(null);
            if (!ok)
                return null;
            const cfg = JSON.parse(this._decodeBytes(contents));
            if (!cfg || !Array.isArray(cfg.services))
                return null;
            if (typeof cfg.terminal === 'string' && cfg.terminal)
                this._terminal = cfg.terminal;
            if (typeof cfg.poll_seconds === 'number' && cfg.poll_seconds > 0)
                this._pollSeconds = cfg.poll_seconds;
            return cfg;
        } catch (e) {
            global.logError('stack-status: cannot read ' + CONFIG_PATH + ': ' + e);
            return null;
        }
    }

    _configMtimeNow() {
        return Gio.File.new_for_path(CONFIG_PATH)
            .query_info(Gio.FILE_ATTRIBUTE_TIME_MODIFIED, Gio.FileQueryInfoFlags.NONE, null)
            .get_modification_time();
    }

    // Parse the config into a service list, or null if unusable. Does not
    // touch this._services, so a bad/half-written file never blanks the panel.
    _parseServices() {
        const cfg = this._readConfig();
        if (!cfg)
            return null;
        // 'hidden': true keeps the service in the config (still rendered
        // and startable via manage-stack.sh) but out of this applet.
        const svcs = cfg.services.filter(s => s && s.enabled !== false &&
            s.hidden !== true &&
            typeof s.id === 'string' && typeof s.label === 'string' &&
            typeof s.name === 'string' &&
            ((Array.isArray(s.exec) && s.exec.length > 0) ||
             (s.type === 'llama-server' && s.llama && typeof s.llama === 'object')))
            .slice(0, MAX_SERVICES);
        // An empty list is a valid result (e.g. everything hidden), not a
        // parse failure: only a missing/unparseable config returns null,
        // so the caller can fall back without resurrecting hidden services.
        return svcs.map(s => ({
            id: s.id, label: s.label, name: s.name, unit: s.id + '.service',
        }));
    }

    // Initial load: fall back to the built-in list only if the config is
    // unusable (null); an empty parsed list means everything is hidden.
    _loadConfig() {
        const parsed = this._parseServices();
        this._services = (parsed === null) ? FALLBACK_SERVICES.slice() : parsed;
        try {
            this._configMtime = this._configMtimeNow();
        } catch (e) {
            this._configMtime = -1;
        }
    }

    // Rebuild widgets and both menus when services.json changed.
    _maybeReloadConfig() {
        let mtime;
        try {
            mtime = this._configMtimeNow();
        } catch (e) {
            return; // config vanished; keep the current view
        }
        if (mtime === this._configMtime)
            return;
        this._configMtime = mtime; // accept even a bad parse: don't thrash
        const svcs = this._parseServices();
        if (svcs === null) {
            global.logError('stack-status: ignoring unusable ' + CONFIG_PATH +
                            ' on reload, keeping current services');
            return;
        }
        this._services = svcs;
        this._buildWidgets(this._panelHeight);
        this._rebuildMainMenu();
        this._rebuildContextMenu();
    }

    _rebuildMainMenu() {
        // PopupMenuBase has no removeMenuItem() in this Cinnamon build;
        // removeAll() is the supported way to clear a menu. The left-click
        // menu is ours alone, so nothing cached needs preserving.
        this.menu.removeAll();
        this._populateMenu(this.menu);
    }

    _rebuildContextMenu() {
        // The context menu also holds the base class's separator,
        // About/Configure and Remove items. finalizeContextMenu() creates
        // them once (cached as context_menu_item_*) and only runs at
        // load / orientation change, so removeAll() here would destroy
        // actors it can never recreate. Destroy only the items we added
        // (tracked in _contextItems), then re-insert the new ones at the
        // front so they stay above the separator.
        for (const item of this._contextItems || []) {
            try {
                item.destroy();
            } catch (e) {
                // Already destroyed; keep rebuilding the rest.
            }
        }
        this._contextItems = this._populateMenu(this._applet_context_menu, true);
    }

    // --- widgets ---------------------------------------------------------------
    _buildWidgets(panelHeight) {
        // Drop previous columns (and with them, the groups inside).
        for (const col of this._columns)
            this.actor.remove_child(col);
        this._columns = [];
        this._groups = [];
        this._dots = {};
        this._labels = {};
        // Keep last known states so a rebuild doesn't flash every dot red
        // before the next refresh.
        const prevState = this._state;

        // Groups are distributed into columns by _distributeColumns():
        // one per column in a short panel, up to two per column in a
        // tall one. Each group expands and left-aligns itself, so the
        // dots line up at the left edge of their column regardless of
        // how wide the label text is.
        for (const svc of this._services) {
            // Expand + align via actor properties: this St.BoxLayout GIR
            // exposes neither add(params) nor pack_start, so the layout
            // honours these Clutter properties instead.
            const group = new St.BoxLayout({
                vertical: false,
                x_expand: true,
                y_expand: true,
                x_align: Clutter.ActorAlign.START,
                y_align: Clutter.ActorAlign.CENTER,
            });
            group.set_style('spacing: 4px;');
            const dot = new St.Label({
                text: '●',
                x_align: Clutter.ActorAlign.START,
                y_align: Clutter.ActorAlign.CENTER,
            });
            this._setDotStyle(dot, false);
            this._dots[svc.unit] = dot;
            const label = new St.Label({
                text: svc.label,
                style: 'font-size: 11px; color: #dddddd;',
                y_align: Clutter.ActorAlign.CENTER,
            });
            this._labels[svc.unit] = label;
            group.add_child(dot);
            group.add_child(label);
            this._groups.push(group);
        }
        this._state = prevState;
        this._built = true;
        // Force a full redistribution: the columns were just removed
        // above, and _applyLayout only re-distributes on a mode change —
        // without this, a config-reload rebuild left the actor empty.
        this._stacked = null;
        this._applyLayout(panelHeight);
    }

    _setDotStyle(dot, on) {
        dot.set_style('font-size: ' + (this._stacked ? '12px' : '18px') + '; ' +
                      'color: ' + (on ? COLOR_ON : COLOR_OFF) + ';');
    }

    // Distribute the service groups into columns: one group per column
    // in a short panel, up to STACK_MAX_PER_COLUMN per column when tall.
    _distributeColumns() {
        for (const col of this._columns) {
            this.actor.remove_child(col);
            for (const child of col.get_children())
                col.remove_child(child);
        }
        this._columns = [];
        this.actor.set_vertical(false);
        this.actor.set_style('spacing: 8px;');
        const perColumn = this._stacked ? STACK_MAX_PER_COLUMN : 1;
        for (let i = 0; i < this._groups.length; i += perColumn) {
            const col = new St.BoxLayout({
                vertical: true,
                x_expand: true,
                y_expand: true,
                x_align: Clutter.ActorAlign.START,
                y_align: Clutter.ActorAlign.CENTER,
            });
            col.set_style('spacing: 0px;');
            for (const group of this._groups.slice(i, i + perColumn))
                col.add_child(group);
            this._columns.push(col);
            this.actor.add_child(col);
        }
    }

    // Re-arrange column grouping according to the panel height.
    _applyLayout(height) {
        if (!this._built)
            return;
        const stacked = height >= STACK_MIN_HEIGHT;
        if (stacked !== this._stacked) {
            this._stacked = stacked;
            this._distributeColumns();
        }
        for (const svc of this._services) {
            this._setDotStyle(this._dots[svc.unit], !!this._state[svc.unit]);
            this._labels[svc.unit].set_style(
                'font-size: ' + (this._stacked ? '9px' : '11px') + '; color: #dddddd;');
        }
    }

    // Base class calls this on every panel resize.
    on_panel_height_changed() {
        this._applyLayout(this._panelHeight);
    }

    // --- status ----------------------------------------------------------------
    _isActive(unit) {
        try {
            const [ok, _out, _err, status] = GLib.spawn_command_line_sync(
                'systemctl --user is-active ' + GLib.shell_quote(unit));
            return ok && GLib.spawn_check_exit_status(status);
        } catch (e) {
            global.logError('stack-status: is-active check failed for ' + unit + ': ' + e);
            return false;
        }
    }

    _refresh() {
        const parts = [];
        for (const svc of this._services) {
            const active = this._isActive(svc.unit);
            this._state[svc.unit] = active;
            this._setDotStyle(this._dots[svc.unit], active);
            parts.push(svc.name + ': ' + (active ? 'active' : 'not active'));
        }
        this.set_applet_tooltip(parts.join('\n'));
    }

    // --- actions -----------------------------------------------------------------
    _run(tokens) {
        try {
            GLib.spawn_command_line_async(
                tokens.map(t => GLib.shell_quote(t)).join(' '));
        } catch (e) {
            global.logError('stack-status: failed to run ' + tokens.join(' ') + ': ' + e);
        }
    }

    _runSystemctl(action, unit) {
        this._run(['systemctl', '--user', action, unit]);
    }

    _openTerminal(tokens) {
        // velocitty -e <command> [args...]
        this._run([this._terminal, '-e'].concat(tokens));
    }

    // --- menu --------------------------------------------------------------------
    _addSubItem(submenu, text, fn) {
        const item = new PopupMenu.PopupMenuItem(text);
        item.connect('activate', fn);
        submenu.menu.addMenuItem(item);
        return item;
    }

    // Each _add* helper returns the menu item it added; `position`
    // (undefined = append) is only used for the context menu, whose
    // base-class items must stay at the end.
    _addServiceSubmenu(menu, svc, position) {
        const sub = new PopupMenu.PopupSubMenuMenuItem(svc.name);
        this._addSubItem(sub, 'Start ' + svc.name, () => this._runSystemctl('start', svc.unit));
        this._addSubItem(sub, 'Stop ' + svc.name, () => this._runSystemctl('stop', svc.unit));
        this._addSubItem(sub, 'Restart ' + svc.name, () => this._runSystemctl('restart', svc.unit));
        this._addSubItem(sub, 'Logs: ' + svc.name, () =>
            this._openTerminal(['journalctl', '--user', '-fu', svc.unit]));
        menu.addMenuItem(sub, position);
        return sub;
    }

    _addAllSubmenu(menu, position) {
        const sub = new PopupMenu.PopupSubMenuMenuItem('All services');
        this._addSubItem(sub, 'Start all', () => this._run([MANAGE_SCRIPT, 'start']));
        this._addSubItem(sub, 'Restart all', () => this._run([MANAGE_SCRIPT, 'restart']));
        this._addSubItem(sub, 'Stop all', () => this._run([MANAGE_SCRIPT, 'stop']));
        this._addSubItem(sub, 'Logs (all)', () => this._openTerminal([MANAGE_SCRIPT, 'logs']));
        this._addSubItem(sub, 'Status (all)', () => this._openTerminal([MANAGE_SCRIPT, 'status']));
        this._addSubItem(sub, 'Refresh status now', () => this._refresh());
        menu.addMenuItem(sub, position);
        return sub;
    }

    // Top-level (not inside any submenu) edit entry point. The GUI editor
    // has a Raw JSON tab, so there is no separate raw-JSON menu item.
    _addEditItems(menu, position) {
        const gui = new PopupMenu.PopupMenuItem('Edit services…');
        gui.connect('activate', () => this._run([MANAGE_SCRIPT, 'edit-gui']));
        menu.addMenuItem(gui, position);
        return gui;
    }

    // With insertAtStart, items go in at positions 0, 1, 2, … (each
    // insert pushes existing items right), so they land above the
    // context menu's separator/About/Remove. Returns the added items.
    _populateMenu(menu, insertAtStart = false) {
        const items = [];
        for (const svc of this._services)
            items.push(this._addServiceSubmenu(menu, svc, insertAtStart ? items.length : undefined));
        items.push(this._addAllSubmenu(menu, insertAtStart ? items.length : undefined));
        items.push(this._addEditItems(menu, insertAtStart ? items.length : undefined));
        return items;
    }
}

function main(metadata, orientation, panelHeight, instanceId) {
    return new StackStatusApplet(metadata, orientation, panelHeight, instanceId);
}
