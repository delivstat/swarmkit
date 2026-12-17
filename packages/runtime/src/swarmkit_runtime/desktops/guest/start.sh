#!/bin/bash
# The desktop session: a virtual screen, a session bus with the accessibility bus (GTK apps
# expect one), and a window manager. Programs are started afterwards by the desktop server, each
# as an argv through `exec`, never through this script. "ready" on stdout is what the server
# waits for. DESKTOP_SCREEN is WIDTHxHEIGHT.
#
# The script is the container's main process, so when it ends the container stops, and it was
# created with --rm, so it is also removed. It ends at the time (epoch seconds) in
# /tmp/desktop.expires, which it re-reads every two seconds: the desktop keeps its own time limit
# with no SwarmKit process alive (#1159), and the desktop server can extend it while a person is
# deciding about one of its calls (resumable-approvals.md §4). DESKTOP_EXPIRES is the first value.
set -u
EXPIRES_FILE=/tmp/desktop.expires
echo "${DESKTOP_EXPIRES:-$(( $(date +%s) + 1800 ))}" > "$EXPIRES_FILE"
# -nolisten local: no abstract socket, only /tmp/.X11-unix/X1 in this container's filesystem.
# Abstract sockets are shared with everything in the same network namespace, which under
# `network: host` is the host and every other host-network desktop.
Xvfb :1 -screen 0 "${DESKTOP_SCREEN:-1280x800}x24" -nolisten tcp -nolisten local &
for _ in $(seq 1 50); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
eval "$(dbus-launch --sh-syntax)"
echo "DBUS_SESSION_BUS_ADDRESS=$DBUS_SESSION_BUS_ADDRESS" > /tmp/session.env
/usr/libexec/at-spi-bus-launcher --launch-immediately >/dev/null 2>&1 &
openbox >/dev/null 2>&1 &
sleep 0.5
echo ready
while :; do
  expires=$(cat "$EXPIRES_FILE" 2>/dev/null)
  # A missing or garbled file ends the desktop: failing closed beats running for ever.
  case "$expires" in ''|*[!0-9]*) break ;; esac
  [ "$(date +%s)" -ge "$expires" ] && break
  sleep 2
done
echo "time limit reached"
