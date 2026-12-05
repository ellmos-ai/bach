#!/bin/bash
# SPDX-License-Identifier: MIT
# Point com.bach.gui-server at a verified GUI dist. A changed launchd environment needs bootout/bootstrap;
# kickstart keeps the old one. Writes <phase-dir>/gui_dist_rollback.sh before it changes anything.
#   bash system/tools/deploy/gui_dist_switch.sh <phase-dir> <new-dist-dir>
set -euo pipefail
D=$1; NEW=$2
LABEL=${GUI_LABEL:-com.bach.gui-server}
PLIST=$HOME/Library/LaunchAgents/$LABEL.plist
DOMAIN=gui/$(id -u)
GUI_URL=${GUI_URL:-http://127.0.0.1:8000}
[ -f "$NEW/index.html" ] || { echo "NEW_DIST_INVALID $NEW"; exit 1; }
mkdir -p "$D"
[ -f "$D/$LABEL.plist.bak" ] || cp -p "$PLIST" "$D/$LABEL.plist.bak"
OLD=$(plutil -extract EnvironmentVariables.ELLMOS_SYSTEM_GUI_DIST raw "$D/$LABEL.plist.bak")
cat > "$D/gui_dist_rollback.sh" <<EOF
#!/bin/bash
set -euo pipefail
cp -p "$D/$LABEL.plist.bak" "$PLIST"
launchctl bootout $DOMAIN/$LABEL 2>/dev/null || true
sleep 2
launchctl bootstrap $DOMAIN "$PLIST"
for i in \$(seq 1 45); do curl -s -o /dev/null -m 3 $GUI_URL/ && break; sleep 2; done
echo "GUI_DIST_ROLLED_BACK $OLD"
EOF
chmod +x "$D/gui_dist_rollback.sh"
echo "OLD_DIST $OLD"
plutil -replace EnvironmentVariables.ELLMOS_SYSTEM_GUI_DIST -string "$NEW" "$PLIST"
plutil -lint "$PLIST"
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
sleep 2
launchctl bootstrap "$DOMAIN" "$PLIST"
for _ in $(seq 1 45); do curl -s -o /dev/null -m 3 "$GUI_URL/" && break; sleep 2; done
echo "RUNNING_DIST $(launchctl print "$DOMAIN/$LABEL" | grep -o 'ELLMOS_SYSTEM_GUI_DIST => .*')"
echo "HTTP_ROOT $(curl -s -o /dev/null -w '%{http_code}' -m 5 "$GUI_URL/")"
