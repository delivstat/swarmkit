#!/bin/bash
# The desktop session: a virtual screen, a session bus with the accessibility bus (GTK apps
# expect one), and a window manager. Programs are started afterwards by the desktop server, each
# as an argv through `exec`, never through this script. "ready" on stdout is what the server
# waits for. DESKTOP_SCREEN is WIDTHxHEIGHT.
#
# The script is the container's main process, so when it ends the container stops, and it was
# created with --rm, so it is also removed. It ends at DESKTOP_TTL_SECONDS: the desktop keeps its own
# time limit and needs no SwarmKit process alive to do it (#1159).
set -u
Xvfb :1 -screen 0 "${DESKTOP_SCREEN:-1280x800}x24" -nolisten tcp &
for _ in $(seq 1 50); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
eval "$(dbus-launch --sh-syntax)"
echo "DBUS_SESSION_BUS_ADDRESS=$DBUS_SESSION_BUS_ADDRESS" > /tmp/session.env
/usr/libexec/at-spi-bus-launcher --launch-immediately >/dev/null 2>&1 &
openbox >/dev/null 2>&1 &
sleep 0.5
echo ready
sleep "${DESKTOP_TTL_SECONDS:-1800}"
echo "time limit reached"
