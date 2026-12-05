# Kobo platform layer (sourced by common.sh). POSIX sh / BusyBox ash.
# shellcheck shell=sh
#
# *** EXPERIMENTAL - NOT TESTED ON A KOBO. *** Please report results (see README).
#
# Install: copy the package's .adds/ folder to the Kobo's USB storage (needs NickelMenu and an
# FBInk binary - KFMon/KOReader ship one, or put it at .adds/kindle-dashboard/bin/fbink).
#
# SCREEN_MODE
#   pause - freeze Nickel (and its watchdog) with SIGSTOP while the dashboard runs and resume
#           it with SIGCONT on exit. Nickel does not repaint by itself afterwards: turn a page /
#           open Home. While Nickel is frozen the device does not sleep (plugged-in use).
#           Touches made while frozen may be delivered to Nickel when it resumes.

PLAT_DEFAULT_MODE=pause
PLAT_NAME="Kobo"

nickel_pids() { pidof nickel sickel 2>/dev/null; }
framework_running() { pidof nickel >/dev/null 2>&1; }

plat_detect() {
    mode=pause; boot=none
    PLAT_DET_EXTRA="DET_FIRMWARE=\"$(cut -d, -f3 /mnt/onboard/.kobo/version 2>/dev/null)\"
DET_MODEL_CODE=$(cut -d, -f6 /mnt/onboard/.kobo/version 2>/dev/null)"
}
plat_info() {
    echo "kobo version file: $(cut -d, -f3,6 /mnt/onboard/.kobo/version 2>/dev/null) (firmware, model id)"
    echo "NickelMenu: $([ -d /mnt/onboard/.adds/nm ] && echo yes || echo no)"
}

_battery_dir() {
    for d in /sys/class/power_supply/*; do
        [ "$(cat "$d/type" 2>/dev/null)" = Battery ] && { echo "$d"; return 0; }
    done
    return 1
}
plat_battery() { d=$(_battery_dir) && cat "$d/capacity" 2>/dev/null; }
plat_charging() {
    d=$(_battery_dir) || return 0
    case "$(cat "$d/status" 2>/dev/null)" in Charging|Full) echo 1 ;; *) echo 0 ;; esac
}
plat_wifi_ok() {
    for i in /sys/class/net/wlan*/operstate /sys/class/net/eth*/operstate; do
        [ "$(cat "$i" 2>/dev/null)" = up ] && return 0
    done
    return 1
}
plat_wifi_reconnect() { log "wifi down; Nickel manages Wi-Fi on Kobo (no reconnect possible while it is paused)"; }
plat_ui_running() { framework_running; }
plat_status() { framework_running && echo "nickel: running" || echo "nickel: not running"; plat_wifi_ok && echo "wifi: up" || echo "wifi: down"; }

plat_takeover() {
    MODE="$SCREEN_MODE"
    pids=$(nickel_pids)
    [ -f "$KD_UISTATE" ] || printf 'SCREEN_MODE_USED=%s\nPAUSED_PIDS="%s"\n' "$MODE" "$pids" > "$KD_UISTATE"
    sleep 3
    if [ "$MODE" = pause ] && [ -n "$pids" ]; then
        event "pause mode (EXPERIMENTAL): SIGSTOP nickel/sickel ($pids)"
        kill -STOP $pids 2>/dev/null
    fi
}
plat_keep_awake() { return 0; }
plat_start_power_watch() { return 0; }
plat_after_wake() { return 0; }

restore_ui() {
    PAUSED_PIDS=""
    # shellcheck disable=SC1090
    [ -f "$KD_UISTATE" ] && . "$KD_UISTATE"
    pids="$PAUSED_PIDS $(nickel_pids)"
    kill -CONT $pids 2>/dev/null
    [ -n "$FBINK" ] && "$FBINK" -q -c -f >/dev/null 2>&1
    fb_msg "Dashboard stopped" "Turn a page or open Home to redraw"
    event "restore (kobo): SIGCONT $pids"
    rm -f "$KD_UISTATE" "$KD_RUN/paused"
}

plat_boot() { echo "start on boot is not supported on Kobo (use NickelMenu)" >&2; return 1; }
