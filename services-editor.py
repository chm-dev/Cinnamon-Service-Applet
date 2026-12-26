#!/usr/bin/env python3
"""Visual editor for services.json.

Tabs: General | one tab per service | Raw JSON | + Add service.
Each service tab is a form; exec/env are plain text (one token / one
KEY=VALUE per line) with placeholders. Nothing touches disk until Save
(then `manage-stack.sh render` regenerates the systemd units). Reload
discards all edits. The Raw JSON tab is an alternative source of truth:
if it was edited, Save parses and validates it instead of the forms.

Usage:  ./manage-stack.sh edit-gui     (or run this file directly)
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stackctl  # noqa: E402  (load/save/validate live in one place)

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

try:
    gi.require_version("GtkSource", "4")
    from gi.repository import GtkSource as Source
except Exception:  # pragma: no cover - fallback if GtkSource is absent
    Source = None

try:
    gi.require_version("Adw", "1")
    from gi.repository import Adw
except Exception:  # pragma: no cover - fall back to plain Gtk chrome
    Adw = None

RESTART_CHOICES = ["no", "on-success", "on-failure", "on-abort", "on-watchdog", "always"]


# ------------------------------------------------------------ placeholders --
def placeholder_textview(placeholder, min_height=64):
    """A ScrolledWindow+TextView with a dim ghost placeholder when empty."""
    tv = Gtk.TextView()
    tv.add_css_class("textarea")
    tv.set_monospace(True)
    tv.set_wrap_mode(Gtk.WrapMode.NONE)
    tv.set_top_margin(6)
    tv.set_bottom_margin(6)
    tv.set_left_margin(6)
    tv.set_right_margin(6)
    scroll = Gtk.ScrolledWindow()
    scroll.set_hexpand(True)
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    scroll.set_min_content_height(min_height)
    scroll.set_child(tv)
    ghost = Gtk.Label(label=placeholder)
    ghost.set_margin_top(6)
    ghost.set_margin_start(6)
    ghost.set_halign(Gtk.Align.START)
    ghost.set_valign(Gtk.Align.START)
    ghost.add_css_class("dim-label")
    ghost.set_visible(True)
    overlay = Gtk.Overlay()
    overlay.set_hexpand(True)
    overlay.set_child(scroll)
    overlay.add_overlay(ghost)
    tv.get_buffer().connect("changed", lambda *_: ghost.set_visible(tv.get_buffer().get_text(
        tv.get_buffer().get_start_iter(), tv.get_buffer().get_end_iter(), False) == ""))
    return overlay, tv


def entry(placeholder="", text=""):
    e = Gtk.Entry()
    e.set_hexpand(True)
    e.set_placeholder_text(placeholder)
    e.set_text(text)
    return e


def spin(min_v, max_v, value, step=1):
    s = Gtk.SpinButton()
    s.set_hexpand(True)
    s.set_range(min_v, max_v)
    s.set_increments(step, step * 10)
    s.set_value(value)
    return s


def spin_float(min_v, max_v, value, step=0.05, digits=2):
    s = Gtk.SpinButton()
    s.set_hexpand(True)
    s.set_range(min_v, max_v)
    s.set_increments(step, step * 10)
    s.set_digits(digits)
    s.set_value(value)
    return s


def check(label_text, active):
    c = Gtk.CheckButton.new_with_label(label_text)
    c.set_hexpand(True)
    c.set_active(bool(active))
    return c


def label(text):
    l = Gtk.Label(label=text)
    l.set_halign(Gtk.Align.END)
    l.set_valign(Gtk.Align.CENTER)
    return l


def tv_text(tv):
    buf = tv.get_buffer()
    return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)


def tv_set(tv, text):
    tv.get_buffer().set_text(text)


# ------------------------------------------------------------------- editor --
class Editor:
    def __init__(self, app):
        self.app = app
        self.cfg = None
        self._dirty = False
        self._raw_dirty = False
        self._forms = []          # per-service widget dicts
        self._readout_forms = []  # per-readout widget dicts
        self._had_readouts = False  # config had a 'readouts' key (preserve on save)
        self._key_order = []       # top-level key order from disk (applet follows it)
        self._general = {}        # terminal / poll widgets
        self._raw_tv = None

        # Text areas (exec / env / Raw JSON) use the same themed
        # background + border as Gtk.Entry inputs.
        css = Gtk.CssProvider()
        css.load_from_string("""
            textview.textarea {
                background-color: @entry_background_color;
                border: 1px solid @border_color;
                border-radius: 6px;
            }
        """)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        # Adw window/header follow the system light/dark theme; plain Gtk
        # is only a fallback if libadwaita is missing.
        self.window = (Adw.ApplicationWindow(application=app) if Adw
                       else Gtk.ApplicationWindow(application=app))
        self.window.set_title("Services Editor")
        self.window.set_default_size(800, 640)

        header = Adw.HeaderBar() if Adw else Gtk.HeaderBar()
        header.set_title_widget(Gtk.Label(label="Services Editor"))
        save_btn = Gtk.Button()
        save_btn.set_icon_name("document-save")
        save_btn.set_tooltip_text("Save and regenerate units (Ctrl+S)")
        save_btn.connect("clicked", self.on_save)
        reload_btn = Gtk.Button()
        reload_btn.set_icon_name("view-refresh")
        reload_btn.set_tooltip_text("Discard edits and reload from disk")
        reload_btn.connect("clicked", self.on_reload)
        header.pack_end(save_btn)
        header.pack_end(reload_btn)
        if Adw:
            # Adw.ApplicationWindow forbids set_titlebar(); the header bar
            # is a regular first child of the content box instead.
            self._header = header
        else:
            self.window.set_titlebar(header)

        self.notebook = Gtk.Notebook()
        self.notebook.set_tab_pos(Gtk.PositionType.TOP)

        self.status = Gtk.Label()
        self.status.set_halign(Gtk.Align.START)
        self.status.set_wrap(True)
        self.status.set_selectable(True)
        self.status.set_margin_start(8)
        self.status.set_margin_end(8)
        self.status.set_margin_top(4)
        self.status.set_margin_bottom(4)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        if Adw:
            vbox.append(self._header)
        vbox.append(self.notebook)
        vbox.append(self.status)
        if Adw:
            self.window.set_content(vbox)
        else:
            self.window.set_child(vbox)

        # Ctrl+S via a ShortcutController (the idiomatic GTK4 way; a raw
        # key-pressed handler is easy to get wrong). CallbackAction is
        # used because Gtk.ActivateAction's constructor is unusable in
        # these PyGObject bindings.
        save_action = Gio.SimpleAction.new("save")
        save_action.connect("activate", lambda *_: self.on_save())
        self.window.add_action(save_action)
        shortcuts = Gtk.ShortcutController.new()
        shortcuts.add_shortcut(Gtk.Shortcut.new(
            Gtk.KeyvalTrigger.new(Gdk.KEY_s, Gdk.ModifierType.CONTROL_MASK),
            Gtk.CallbackAction.new(lambda *_: self.on_save(), None)))
        self.window.add_controller(shortcuts)

        self.reload_from_disk()
        self.window.present()

    # ------------------------------------------------------------ loading --
    def reload_from_disk(self):
        try:
            self.cfg = stackctl.load_config()
        except stackctl.ConfigError as e:
            print(f"services-editor: {e}", file=sys.stderr)
            sys.exit(1)
        self._dirty = False
        self._raw_dirty = False
        self._had_readouts = isinstance(self.cfg.get("readouts"), list)
        self._key_order = list(self.cfg.keys())
        self._rebuild_notebook()
        self._set_status(f"Loaded {stackctl.CONFIG_PATH} "
                          f"({len(self.cfg.get('services', []))} service(s))")

    def _rebuild_notebook(self):
        while self.notebook.get_n_pages():
            self.notebook.remove_page(0)
        self._forms = []
        self._readout_forms = []
        self._build_general_tab()
        for svc in self.cfg.get("services", []):
            self._build_service_tab(svc)
        for readout in self.cfg.get("readouts", []) if isinstance(self.cfg.get("readouts"), list) else []:
            self._build_readout_tab(readout)
        self._build_raw_tab()
        self._build_add_chooser_tab()
        self._update_title()

    def _build_add_chooser_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)
        heading = Gtk.Label(label="Add a new service")
        heading.add_css_class("heading")
        heading.set_halign(Gtk.Align.START)
        box.append(heading)
        generic_btn = Gtk.Button(label="Generic service")
        generic_btn.set_halign(Gtk.Align.START)
        generic_btn.set_tooltip_text(
            "Run any command: an exec argv list plus environment variables.")
        generic_btn.connect("clicked", self.on_add_service, "generic")
        box.append(generic_btn)
        generic_hint = Gtk.Label(label="exec argv list + env")
        generic_hint.set_halign(Gtk.Align.START)
        generic_hint.add_css_class("dim-label")
        box.append(generic_hint)
        llama_btn = Gtk.Button(label="Llama server")
        llama_btn.set_halign(Gtk.Align.START)
        llama_btn.set_tooltip_text(
            "llama-server with a parameter form: models, context, "
            "sampling, speculative decoding…")
        llama_btn.connect("clicked", self.on_add_service, "llama-server")
        box.append(llama_btn)
        llama_hint = Gtk.Label(label="llama-server parameters (ctx, models, sampling…)")
        llama_hint.set_halign(Gtk.Align.START)
        llama_hint.add_css_class("dim-label")
        box.append(llama_hint)
        readout_btn = Gtk.Button(label="Readout (polled text)")
        readout_btn.set_halign(Gtk.Align.START)
        readout_btn.set_tooltip_text(
            "Applet-only text: run a command on a loop, extract a value "
            "with a regex, show it in the panel. No systemd unit.")
        readout_btn.connect("clicked", self.on_add_readout)
        box.append(readout_btn)
        readout_hint = Gtk.Label(label="command + regex + format (e.g. VRAM from nvidia-smi)")
        readout_hint.set_halign(Gtk.Align.START)
        readout_hint.add_css_class("dim-label")
        box.append(readout_hint)
        self.notebook.append_page(box, Gtk.Label(label="+ Add"))

    def _update_title(self):
        self.window.set_title(("*" if self._dirty else "") + "Services Editor")

    def _set_status(self, text, error=False):
        self.status.set_text(text)
        self.status.remove_css_class("dim-label")
        if not error:
            self.status.add_css_class("dim-label")

    def _mark_dirty(self, *_args):
        self._dirty = True
        self._update_title()

    # ------------------------------------------------------------ General --
    def _build_general_tab(self):
        grid = Gtk.Grid()
        grid.set_hexpand(True)
        grid.set_column_spacing(8)
        grid.set_row_spacing(8)
        grid.set_margin_top(12)
        grid.set_margin_bottom(12)
        grid.set_margin_start(12)
        grid.set_margin_end(12)
        term = entry("velocitty", str(self.cfg.get("terminal", "velocicity")))
        poll = spin(1, 60, int(self.cfg.get("poll_seconds", 5)))
        self._general = {"terminal": term, "poll": poll}
        for w in (term, poll):
            w.connect("changed", self._mark_dirty)
        grid.attach(label("Terminal:"), 0, 0, 1, 1)
        grid.attach(term, 1, 0, 1, 1)
        hint = Gtk.Label(label="Terminal used by the panel applet for logs / edit. "
                               "Leave empty to keep the current value.")
        hint.set_halign(Gtk.Align.START)
        hint.add_css_class("dim-label")
        grid.attach(hint, 1, 1, 1, 1)
        grid.attach(label("Applet poll (s):"), 0, 2, 1, 1)
        grid.attach(poll, 1, 2, 1, 1)
        version = Gtk.Label(label=str(self.cfg.get("version", 1)))
        version.set_halign(Gtk.Align.START)
        version.add_css_class("dim-label")
        grid.attach(label("Config version:"), 0, 3, 1, 1)
        grid.attach(version, 1, 3, 1, 1)
        self.notebook.append_page(self._scrollable(grid),
                                  Gtk.Label(label="General"))

    @staticmethod
    def _scrollable(child):
        """Wrap a form page in a ScrolledWindow so tall forms (the
        llama parameter form) stay reachable in a short window."""
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        scroll.set_child(child)
        return scroll

    # ------------------------------------------------------- service tabs --
    def _build_service_tab(self, svc):
        grid = Gtk.Grid()
        grid.set_hexpand(True)
        grid.set_column_spacing(8)
        grid.set_row_spacing(8)
        grid.set_margin_top(12)
        grid.set_margin_bottom(12)
        grid.set_margin_start(12)
        grid.set_margin_end(12)

        row = 0

        def put(lbl, widget, wide=False):
            nonlocal row
            grid.attach(label(lbl), 0, row, 1, 1)
            grid.attach(widget, 1, row, 1, 1)
            row += 1
            return widget

        def put_wide(lbl, widget):
            nonlocal row
            grid.attach(label(lbl), 0, row, 1, 1)
            grid.attach(widget, 1, row, 1, 1)
            row += 1
            return widget

        f = {}
        f["id"] = put("id:", entry("my-service", svc.get("id", "")))
        f["label"] = put("label (panel):", entry("ABC", svc.get("label", "")))
        f["name"] = put("name:", entry("My Service", svc.get("name", "")))
        f["description"] = put("description:", entry("Optional description",
                                                     svc.get("description", "")))
        if svc.get("type") == "llama-server":
            f["params"] = self._build_llama_params(put, put_wide, svc)
        else:
            exec_view, f["exec"] = placeholder_textview(
                "/usr/bin/env\nbash\n/path/to/script.sh", min_height=72)
            put_wide("exec (one token per line):", exec_view)
            tv_set(f["exec"], "\n".join(svc.get("exec", [])))
        env_view, f["env"] = placeholder_textview("PORT=8080\nCTX=262144",
                                                  min_height=72)
        put_wide("env (one KEY=VALUE per line):", env_view)
        tv_set(f["env"], "\n".join(f"{k}={v}" for k, v in svc.get("env", {}).items()))
        f["working_dir"] = put("working dir:", entry("/home/chm",
                                                     svc.get("working_dir", "")))
        f["after"] = put("after:", entry("network.target", svc.get("after", "network.target")))
        restart_dd = Gtk.DropDown.new_from_strings(RESTART_CHOICES)
        restart_dd.set_hexpand(True)
        restart_dd.set_selected(RESTART_CHOICES.index(svc.get("restart", "on-failure"))
                                if svc.get("restart", "on-failure") in RESTART_CHOICES else 2)
        f["restart"] = put("restart:", restart_dd)
        f["restart_sec"] = put("restart sec:", spin(0, 3600, int(svc.get("restart_sec", 5))))
        f["health_url"] = put("health URL:", entry("http://127.0.0.1:9000/",
                                                   svc.get("health_url", "")))
        f["health_timeout"] = put("health timeout (s):",
                                  spin(1, 3600, int(svc.get("health_timeout", 60))))
        f["autostart"] = Gtk.CheckButton.new_with_label(
            "Start at login (autostart)")
        f["autostart"].set_hexpand(True)
        f["autostart"].set_active(bool(svc.get("autostart", False)))
        grid.attach(Gtk.Label(), 0, row, 1, 1)
        grid.attach(f["autostart"], 1, row, 1, 1)
        row += 1
        f["hidden"] = Gtk.CheckButton.new_with_label(
            "Hidden (not shown in panel applet)")
        f["hidden"].set_hexpand(True)
        f["hidden"].set_active(bool(svc.get("hidden", False)))
        grid.attach(Gtk.Label(), 0, row, 1, 1)
        grid.attach(f["hidden"], 1, row, 1, 1)
        row += 1

        remove_btn = Gtk.Button(label="Remove this service")
        remove_btn.set_halign(Gtk.Align.START)
        remove_btn.connect("clicked", self._on_remove_service, f)
        grid.attach(Gtk.Label(), 0, row, 1, 1)
        grid.attach(remove_btn, 1, row, 1, 1)

        for w in f.values():
            if isinstance(w, dict):  # params sub-form
                for pw in w.values():
                    self._watch_widget(pw)
            else:
                self._watch_widget(w)

        tab_label = Gtk.Label(label=svc.get("label") or svc.get("id") or "?")
        self.notebook.append_page(self._scrollable(grid), tab_label)
        f["tab_label"] = tab_label
        f["_svc"] = svc
        self._forms.append(f)

    def _watch_widget(self, w):
        if isinstance(w, Gtk.TextView):
            w.get_buffer().connect("changed", self._mark_dirty)
        elif isinstance(w, Gtk.CheckButton):
            w.connect("notify::active", self._mark_dirty)
        elif isinstance(w, Gtk.DropDown):
            w.connect("notify::selected", self._mark_dirty)
        elif isinstance(w, Gtk.Entry) or isinstance(w, Gtk.SpinButton):
            w.connect("changed", self._mark_dirty)

    # --------------------------------------------------------- readout tabs --
    def _build_readout_tab(self, readout):
        """Form for one applet-only readout: a command polled on its own
        interval, a regex to extract the value, and an optional format
        template ({n} / {n:.Nf}, divided by 'scale' for numeric specs)."""
        grid = Gtk.Grid()
        grid.set_hexpand(True)
        grid.set_column_spacing(8)
        grid.set_row_spacing(8)
        grid.set_margin_top(12)
        grid.set_margin_bottom(12)
        grid.set_margin_start(12)
        grid.set_margin_end(12)
        row = 0

        def put(lbl, widget):
            nonlocal row
            grid.attach(label(lbl), 0, row, 1, 1)
            grid.attach(widget, 1, row, 1, 1)
            row += 1
            return widget

        f = {}
        f["id"] = put("id:", entry("vram", readout.get("id", "")))
        f["label"] = put("label (prefix):", entry("VRAM", readout.get("label", "")))
        exec_view, f["exec"] = placeholder_textview(
            "nvidia-smi\n--query-gpu=memory.used,memory.total\n--format=csv,noheader,nounits",
            min_height=72)
        put("exec (one token per line):", exec_view)
        tv_set(f["exec"], "\n".join(readout.get("exec", [])))
        f["regex"] = put("regex (capture groups):",
                         entry(r"^(\d+), (\d+)$", readout.get("regex", "")))
        f["format"] = put("format (optional, {n} / {n:.Nf}):",
                          entry("{1:.1f}/{2:.1f} GB", readout.get("format", "")))
        f["scale"] = put("scale (numeric specs only):",
                         spin_float(0.001, 1000000, float(readout.get("scale", 1)), 0.05))
        f["poll"] = put("poll (s):", spin(1, 3600, int(readout.get(
            "poll_seconds", self.cfg.get("poll_seconds", 5)))))
        f["timeout"] = put("timeout (s):", spin(1, 3600, int(readout.get("timeout_seconds", 3))))
        f["fallback"] = put("fallback text:", entry("—", readout.get("fallback", "—")))
        f["hidden"] = Gtk.CheckButton.new_with_label("Hidden (not shown in panel applet)")
        f["hidden"].set_hexpand(True)
        f["hidden"].set_active(bool(readout.get("hidden", False)))
        grid.attach(Gtk.Label(), 0, row, 1, 1)
        grid.attach(f["hidden"], 1, row, 1, 1)
        row += 1
        hint = Gtk.Label(label="No systemd unit: the applet runs 'exec' directly, "
                               "cancels it after the timeout, and shows the "
                               "fallback text when there is no match.")
        hint.set_halign(Gtk.Align.START)
        hint.set_wrap(True)
        hint.add_css_class("dim-label")
        grid.attach(Gtk.Label(), 0, row, 1, 1)
        grid.attach(hint, 1, row, 1, 1)
        row += 1
        remove_btn = Gtk.Button(label="Remove this readout")
        remove_btn.set_halign(Gtk.Align.START)
        remove_btn.connect("clicked", self._on_remove_readout, f)
        grid.attach(Gtk.Label(), 0, row, 1, 1)
        grid.attach(remove_btn, 1, row, 1, 1)
        for w in f.values():
            self._watch_widget(w)
        tab_label = Gtk.Label(label=readout.get("label") or readout.get("id") or "?")
        self.notebook.append_page(self._scrollable(grid), tab_label)
        f["tab_label"] = tab_label
        f["_readout"] = readout
        self._readout_forms.append(f)

    def _build_llama_params(self, put, put_wide, svc):
        """Form for a 'llama-server' service's parameter block. Values
        fall back to stackctl.LLAMA_DEFAULTS for keys not yet in the
        config, so older configs still render a complete form."""
        p = dict(stackctl.LLAMA_DEFAULTS)
        p.update(svc.get("llama", {}) or {})
        hint = Gtk.Label(label="llama-server parameters (rendered into the "
                               "unit + launcher by manage-stack.sh render)")
        hint.set_halign(Gtk.Align.START)
        hint.add_css_class("dim-label")
        put("type:", hint)
        f = {}
        f["binary"] = put("binary:", entry("/path/to/llama-server", p["binary"]))
        f["models_dir"] = put("models dir:", entry("/path/to/models", p["models_dir"]))
        f["model"] = put("model file:", entry("model.gguf", p["model"]))
        f["draft_model"] = put("draft model:", entry("draft.gguf", p["draft_model"]))
        f["mmproj"] = put("mmproj file:", entry("mmproj.gguf", p["mmproj"]))
        f["mmproj_offload"] = put("offload mmproj:",
                                  check("Offload mmproj to GPU", p["mmproj_offload"]))
        f["host"] = put("host:", entry("127.0.0.1", p["host"]))
        f["port"] = put("port:", spin(1, 65535, int(p["port"])))
        f["ctx"] = put("context (ctx):", spin(1024, 1048576, int(p["ctx"])))
        f["ngl"] = put("GPU layers (ngl):", spin(0, 9999, int(p["ngl"])))
        f["ngld"] = put("draft GPU layers:", spin(0, 9999, int(p["ngld"])))
        f["np"] = put("parallel slots (np):", spin(1, 16, int(p["np"])))
        f["fa"] = put("flash attention:", check("Enable -fa on", p["fa"]))
        f["ctk"] = put("K cache type:", entry("q8_0", p["ctk"]))
        f["ctv"] = put("V cache type:", entry("q8_0", p["ctv"]))
        f["spec_type"] = put("spec type:", entry("draft-dflash", p["spec_type"]))
        f["dmax"] = put("spec draft n-max:", spin(1, 128, int(p["dmax"])))
        f["tree"] = put("tree drafts:", check("Use tree drafts (SPEC_TREE_*)", p["tree"]))
        f["batch"] = put("batch:", spin(1, 8192, int(p["batch"])))
        f["jinja"] = put("jinja template:", check("Use --jinja", p["jinja"]))
        f["temp"] = put("temperature:", spin_float(0.0, 2.0, float(p["temp"]), 0.05))
        f["top_p"] = put("top-p:", spin_float(0.0, 1.0, float(p["top_p"]), 0.01))
        f["top_k"] = put("top-k:", spin(0, 256, int(p["top_k"])))
        f["alias"] = put("alias:", entry("my-alias", p["alias"]))
        extra_view, f["extra_args"] = placeholder_textview(
            "--lora /path/to/adapter.gguf", min_height=48)
        put_wide("extra args (one flag per line):", extra_view)
        tv_set(f["extra_args"], "\n".join(p.get("extra_args", [])))
        return f

    def _collect_before_rebuild(self):
        """Preserve unsaved form edits before a notebook rebuild.
        Returns False (and shows why) if the Raw JSON tab is dirty or
        the forms don't collect cleanly."""
        if self._raw_dirty:
            self._set_status("Save or Reload the Raw JSON tab before "
                             "adding/removing services", error=True)
            return False
        if self._dirty:
            err = self._collect_forms()
            if err:
                self._set_status(err, error=True)
                return False
        return True

    def _on_remove_service(self, _btn, form):
        if not self._collect_before_rebuild():
            return
        sid = form["_svc"].get("id")
        self.cfg["services"] = [s for s in self.cfg["services"]
                                if s.get("id") != sid]
        self._dirty = True
        self._rebuild_notebook()
        self._set_status(f"Removed {sid} (not saved yet — "
                          "Save to apply, Reload to undo)", error=True)

    def _on_remove_readout(self, _btn, form):
        if not self._collect_before_rebuild():
            return
        rid = form["_readout"].get("id")
        if isinstance(self.cfg.get("readouts"), list):
            self.cfg["readouts"] = [r for r in self.cfg["readouts"]
                                    if r.get("id") != rid]
        self._dirty = True
        self._rebuild_notebook()
        self._set_status(f"Removed readout {rid} (not saved yet — "
                          "Save to apply, Reload to undo)", error=True)

    # ------------------------------------------------------------ Raw JSON --
    def _build_raw_tab(self):
        if Source is not None:
            manager = Source.LanguageManager.new()
            lang = manager.get_language("json")
            buffer = Source.Buffer()
            if lang:
                buffer.set_language(lang)
            buffer.set_highlight_syntax(True)
            tv = Source.View(buffer=buffer)
            tv.set_monospace(True)
        else:
            tv = Gtk.TextView()
            tv.set_monospace(True)
            buffer = tv.get_buffer()
        tv.add_css_class("textarea")
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(tv)
        tv_set(tv, json.dumps(self.cfg, indent=2, ensure_ascii=False))
        buffer.connect("changed", lambda *_: (setattr(self, "_raw_dirty", True),
                                             self._mark_dirty()))
        self._raw_tv = tv
        self.notebook.append_page(scroll, Gtk.Label(label="Raw JSON"))

    # -------------------------------------------------------------- actions --
    def on_add_service(self, _btn, service_type="generic"):
        if len(self.cfg.get("services", [])) >= stackctl.MAX_SERVICES:
            self._set_status(f"Maximum of {stackctl.MAX_SERVICES} services reached", error=True)
            return
        if not self._collect_before_rebuild():
            return
        taken = {s.get("id") for s in self.cfg["services"]}
        base, n = "new-service", 2
        sid = base
        while sid in taken:
            sid = f"{base}-{n}"
            n += 1
        if service_type == "llama-server":
            llama = dict(stackctl.LLAMA_DEFAULTS)
            llama["extra_args"] = []
            self.cfg["services"].append({
                "id": sid, "label": "LLM", "name": "Llama Server",
                "description": "Local llama-server",
                "type": "llama-server",
                "working_dir": str(Path(llama["models_dir"]).parent),
                "env": {}, "llama": llama,
                "after": "network.target", "restart": "on-failure",
                "restart_sec": 5, "autostart": False, "enabled": True, "hidden": False,
            })
        else:
            self.cfg["services"].append({
                "id": sid, "label": "NEW", "name": "New Service",
                "description": "", "exec": ["/bin/true"],
                "working_dir": str(Path.home()), "env": {},
                "after": "network.target", "restart": "on-failure",
                "restart_sec": 5, "autostart": False, "enabled": True, "hidden": False,
            })
        self._dirty = True
        self._rebuild_notebook()
        self.notebook.set_current_page(len(self.cfg["services"]))  # General=0, then services
        self._set_status(f"Added {sid} (not saved yet)")

    def on_add_readout(self, _btn):
        readouts = self.cfg.get("readouts") if isinstance(self.cfg.get("readouts"), list) else []
        if len(readouts) >= stackctl.MAX_READOUTS:
            self._set_status(f"Maximum of {stackctl.MAX_READOUTS} readouts reached", error=True)
            return
        if not self._collect_before_rebuild():
            return
        taken = {r.get("id") for r in self.cfg.get("readouts", [])}
        base, n = "vram", 2
        rid = base
        while rid in taken:
            rid = f"{base}-{n}"
            n += 1
        # VRAM preset: the headline use case. Other readouts only need
        # exec + regex; format/scale are optional refinements.
        self.cfg.setdefault("readouts", []).append({
            "id": rid, "label": "VRAM",
            "exec": ["nvidia-smi", "--query-gpu=memory.used,memory.total",
                     "--format=csv,noheader,nounits"],
            "regex": r"^\s*(\d+)\s*,\s*(\d+)\s*$",
            "format": "{1:.1f}/{2:.1f} GB",
            "scale": 1024,
            "poll_seconds": 5, "timeout_seconds": 3,
            "hidden": False, "fallback": "—",
        })
        self._had_readouts = True
        if "readouts" not in self._key_order:
            # First readout ever: place it before 'services' so the new
            # readout shows first, matching the VRAM-first layout.
            self._key_order.insert(
                self._key_order.index("services") if "services" in self._key_order
                else len(self._key_order), "readouts")
        self._dirty = True
        self._rebuild_notebook()
        # General=0, then services, then readouts: land on the new readout.
        self.notebook.set_current_page(
            1 + len(self.cfg.get("services", [])) + len(self.cfg["readouts"]) - 1)
        self._set_status(f"Added readout {rid} (not saved yet)")

    def on_reload(self, _btn):
        self.reload_from_disk()
        self._set_status("Reloaded from disk — edits discarded")

    def _collect_forms(self):
        """Read form widgets back into self.cfg; return error string or None."""
        cfg = {
            "version": int(self.cfg.get("version", 1)),
            "terminal": self._general["terminal"].get_text().strip() or "velocicity",
            "poll_seconds": self._general["poll"].get_value_as_int(),
            "services": [],
        }
        for f in self._forms:
            svc = {
                "id": f["id"].get_text().strip(),
                "label": f["label"].get_text().strip(),
                "name": f["name"].get_text().strip(),
                "description": f["description"].get_text().strip(),
                "working_dir": f["working_dir"].get_text().strip() or str(Path.home()),
                "env": {},
                "after": f["after"].get_text().strip() or "network.target",
                "restart": RESTART_CHOICES[f["restart"].get_selected()],
                "restart_sec": f["restart_sec"].get_value_as_int(),
                "autostart": f["autostart"].get_active(),
                "hidden": f["hidden"].get_active(),
            }
            # 'enabled' is deliberately not a form control: Hidden is the
            # panel-visibility toggle, while 'enabled' (unit rendering /
            # start-stop-all) is carried through untouched so Save can
            # never silently re-enable or disable a service.
            if "enabled" in f["_svc"]:
                svc["enabled"] = f["_svc"]["enabled"]
            if "params" in f:
                svc["type"] = "llama-server"
                pf = f["params"]
                svc["llama"] = {
                    "binary": pf["binary"].get_text().strip(),
                    "models_dir": pf["models_dir"].get_text().strip(),
                    "model": pf["model"].get_text().strip(),
                    "draft_model": pf["draft_model"].get_text().strip(),
                    "mmproj": pf["mmproj"].get_text().strip(),
                    "mmproj_offload": pf["mmproj_offload"].get_active(),
                    "host": pf["host"].get_text().strip(),
                    "port": pf["port"].get_value_as_int(),
                    "ctx": pf["ctx"].get_value_as_int(),
                    "ngl": pf["ngl"].get_value_as_int(),
                    "ngld": pf["ngld"].get_value_as_int(),
                    "np": pf["np"].get_value_as_int(),
                    "fa": pf["fa"].get_active(),
                    "ctk": pf["ctk"].get_text().strip(),
                    "ctv": pf["ctv"].get_text().strip(),
                    "spec_type": pf["spec_type"].get_text().strip(),
                    "dmax": pf["dmax"].get_value_as_int(),
                    "tree": pf["tree"].get_active(),
                    "batch": pf["batch"].get_value_as_int(),
                    "jinja": pf["jinja"].get_active(),
                    "temp": pf["temp"].get_value(),
                    "top_p": pf["top_p"].get_value(),
                    "top_k": pf["top_k"].get_value_as_int(),
                    "alias": pf["alias"].get_text().strip(),
                    "extra_args": [ln.strip() for ln in tv_text(pf["extra_args"]).splitlines()
                                   if ln.strip()],
                }
            else:
                svc["exec"] = [ln.strip() for ln in tv_text(f["exec"]).splitlines()
                               if ln.strip()]
            for ln in tv_text(f["env"]).splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                if "=" not in ln:
                    return f"env line without '=': {ln!r}"
                k, v = ln.split("=", 1)
                svc["env"][k.strip()] = v.strip()
            url = f["health_url"].get_text().strip()
            if url:
                svc["health_url"] = url
                svc["health_timeout"] = f["health_timeout"].get_value_as_int()
            cfg["services"].append(svc)
        readouts = []
        for f in self._readout_forms:
            r = {
                "id": f["id"].get_text().strip(),
                "exec": [ln.strip() for ln in tv_text(f["exec"]).splitlines() if ln.strip()],
                "regex": f["regex"].get_text().strip(),
                "scale": f["scale"].get_value(),
                "poll_seconds": f["poll"].get_value_as_int(),
                "timeout_seconds": f["timeout"].get_value_as_int(),
                "hidden": f["hidden"].get_active(),
                "fallback": f["fallback"].get_text(),
            }
            if f["label"].get_text().strip():
                r["label"] = f["label"].get_text().strip()
            if f["format"].get_text().strip():
                r["format"] = f["format"].get_text().strip()
            readouts.append(r)
        # Preserve a 'readouts' key that was there (or that the user just
        # created via + Add) even when every readout was removed; configs
        # that never had one stay without the key.
        if self._had_readouts or readouts:
            cfg["readouts"] = readouts
        # Re-emit the top-level keys in the order they had on disk: the
        # applet shows readouts/services in that order, so rebuilding
        # the dict with 'services' first would silently move readouts
        # to the end on every Save. New keys go after the known ones.
        ordered = {}
        for key in self._key_order:
            if key in cfg:
                ordered[key] = cfg.pop(key)
        for key in ("version", "terminal", "poll_seconds", "readouts", "services"):
            if key in cfg:
                ordered[key] = cfg.pop(key)
        ordered.update(cfg)  # any other top-level keys, still preserved
        cfg = ordered
        self._key_order = list(cfg.keys())
        self.cfg = cfg
        return None

    def on_save(self, _btn=None):
        if self._raw_dirty:
            try:
                parsed = json.loads(tv_text(self._raw_tv))
            except json.JSONDecodeError as e:
                self._set_status(f"Raw JSON is invalid: {e}", error=True)
                return
            if not isinstance(parsed, dict) or not isinstance(parsed.get("services"), list):
                self._set_status("Raw JSON must be an object with a 'services' list", error=True)
                return
            self.cfg = parsed
        else:
            err = self._collect_forms()
            if err:
                self._set_status(err, error=True)
                return
        problems = stackctl.validate(self.cfg)
        if problems:
            self._set_status("Not saved — validation failed:\n" + "\n".join(problems),
                             error=True)
            return
        stackctl.save_config(self.cfg)
        result = subprocess.run(
            [str(Path(__file__).resolve().parent / "manage-stack.sh"), "render"],
            capture_output=True, text=True)
        self._dirty = False
        self._raw_dirty = False
        self._update_title()
        if result.returncode == 0:
            self._set_status("Saved ✓ — units regenerated" +
                             (("\n" + result.stdout.strip()) if result.stdout.strip() else ""))
            self._rebuild_notebook()
        else:
            self._set_status("Saved, but render failed:\n" + (result.stdout + result.stderr).strip(),
                             error=True)
            self._rebuild_notebook()

def main():
    app_cls = Adw.Application if Adw else Gtk.Application
    app = app_cls.new("chm.services-editor", Gio.ApplicationFlags.FLAGS_NONE)
    # Keep a reference: without one, the Editor is garbage-collected as
    # soon as activate() returns and the window closes immediately.
    app.connect("activate", lambda a: setattr(a, "_editor", Editor(a)))
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
