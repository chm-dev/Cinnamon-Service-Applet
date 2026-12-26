#!/usr/bin/env bash
# Remove everything install.sh deployed. Running services keep their
# already-loaded config until you stop them — stop first if you want
# them gone now: ./manage-stack.sh stop
set -eu
cd "$(dirname "${BASH_SOURCE[0]}")"
DAEMON_DIR="$(pwd)"

APPLET_DIR="${HOME}/.local/share/cinnamon/applets/stack-status@chm"
if [ -L "$APPLET_DIR" ]; then
    rm "$APPLET_DIR"
    echo "removed applet symlink: $APPLET_DIR"
fi

for template in desktop/*.desktop; do
    rm -f "${HOME}/.local/share/applications/$(basename "$template")"
done
echo "removed desktop entries"

# Remove only unit symlinks pointing into this repo's units/ dir;
# hand-written units are left alone.
for link in "${HOME}/.config/systemd/user/"*.service; do
    [ -L "$link" ] || continue
    if [ "$(readlink -f "$link")" != "$DAEMON_DIR/units/$(basename "$link")" ]; then
        continue
    fi
    rm "$link"
    echo "removed unit symlink: $link"
done

systemctl --user daemon-reload
echo "Done. Restart the shell: cinnamon --replace"
