#!/usr/bin/env bash
# Deploy this project: link the applet and desktop entries into place,
# then regenerate the systemd units (which are symlinked too).
#
# Everything lives in this directory as the single source of truth:
#   services.json / stackctl.py / services-editor.py / manage-stack.sh
#   applet/            Cinnamon applet source (applet.js, metadata.json, icon.svg)
#   desktop/*.desktop  desktop entry templates (@DAEMON_DIR@ substituted)
#   units/             GENERATED systemd units (never edit by hand)
#
# Re-run this after moving the project, or after changing desktop/*.desktop.
# Editing applet/ or services.json afterwards needs only `cinnamon --replace`
# (applet) or `manage-stack.sh render` (units) — no re-install.
set -eu
cd "$(dirname "${BASH_SOURCE[0]}")"
DAEMON_DIR="$(pwd)"

APPLET_DIR="${HOME}/.local/share/cinnamon/applets/stack-status@chm"
mkdir -p "${HOME}/.local/share/cinnamon/applets" \
         "${HOME}/.local/share/applications" \
         "${HOME}/.config/systemd/user"

# Applet: symlink the whole source dir, so edits in applet/ are live.
if [ -e "$APPLET_DIR" ] && [ ! -L "$APPLET_DIR" ]; then
    echo "Backing up existing applet dir to ${APPLET_DIR}.bak"
    mv "$APPLET_DIR" "${APPLET_DIR}.bak"
fi
ln -sfn "$DAEMON_DIR/applet" "$APPLET_DIR"
echo "applet: $APPLET_DIR -> $DAEMON_DIR/applet"

# Desktop entries: generated from templates with the real path baked in.
for template in desktop/*.desktop; do
    name="$(basename "$template")"
    sed "s|@DAEMON_DIR@|$DAEMON_DIR|g" "$template" > "${HOME}/.local/share/applications/$name"
    echo "desktop: $name"
done

# Units: generated into ./units and symlinked into ~/.config/systemd/user.
"$DAEMON_DIR/manage-stack.sh" render
echo
echo "Done. Restart the shell once to load the applet: cinnamon --replace"
