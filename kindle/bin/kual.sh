#!/bin/sh
# Launcher for the KUAL menu (and similar menus): runs dashctl detached for long actions and
# shows the result of short ones on screen with FBInk.
[ -n "$KD_HOME" ] || KD_HOME=$(cd "$(dirname "$0")/.." && pwd)
export KD_HOME
out=/tmp/kindle-dashboard-launcher.log
case "$1" in
    start|stop|restore)
        # The launcher may be killed when the UI goes away: detach.
        setsid sh "$KD_HOME/bin/dashctl" "$@" >> "$out" 2>&1 < /dev/null &
        ;;
    *)
        res=$(sh "$KD_HOME/bin/dashctl" "$@" 2>&1)
        printf '%s\n' "$res" >> "$out"
        . "$KD_HOME/bin/common.sh" 2>/dev/null
        if [ -n "$FBINK" ]; then
            # bottom of the screen, a few lines, then leave it for the user to read
            # Draw the last lines near the top; the menu repaints itself on the next tap.
            row=2
            printf '%s\n' "$res" | tail -n 14 | while IFS= read -r l; do
                "$FBINK" -q -h -y "$row" -S 2 " $l " >/dev/null 2>&1
                row=$((row + 1))
            done
        fi
        ;;
esac
exit 0
