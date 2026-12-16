#!/bin/bash
# The desktop: a virtual 1280x800 screen, a session bus with the accessibility bus, a window
# manager, and the app. Writes the bus address so `docker exec` sessions can reach the same bus.
Xvfb :1 -screen 0 1280x800x24 -nolisten tcp &
sleep 1
eval "$(dbus-launch --sh-syntax)"
echo "export DBUS_SESSION_BUS_ADDRESS='$DBUS_SESSION_BUS_ADDRESS'" > /tmp/session.env
/usr/libexec/at-spi-bus-launcher --launch-immediately &
sleep 1
openbox &
sleep 1
mousepad &
echo ready
wait
