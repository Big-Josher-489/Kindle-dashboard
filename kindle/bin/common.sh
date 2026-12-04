# Shared helpers for the Kindle dashboard client (POSIX sh / BusyBox ash).
# shellcheck shell=sh

KD_HOME="${KD_HOME:-/mnt/us/kindle-dashboard}"
KD_RUN="/tmp/kindle-dashboard"            # /tmp -> /var/tmp (tmpfs, RAM-backed)
KD_PIDFILE="$KD_RUN/client.pid"
KD_LOCK="$KD_RUN/client.lock"
KD_LOG="$KD_RUN/client.log"
KD_STATE="$KD_RUN/state"
KD_UISTATE="$KD_RUN/ui-state"
KD_EVENTS="$KD_HOME/logs/events.log"      # small persistent log (start/stop/errors only)
KD_LOG_MAX=262144

mkdir -p "$KD_RUN" "$KD_HOME/logs" 2>/dev/null

[ -f "$KD_HOME/etc/client.conf" ] && . "$KD_HOME/etc/client.conf"
: "${SERVER_URL:?SERVER_URL not set in etc/client.conf}"
case "$SERVER_URL" in
    *"<"*|*">"*) echo "etc/client.conf: SERVER_URL still contains a placeholder ($SERVER_URL)" >&2; exit 2 ;;
esac
: "${INTERVAL:=60}" "${FULL_REFRESH_EVERY:=30}" "${EXPECT_W:=1072}" "${EXPECT_H:=1448}"
: "${SCREEN_MODE:=overlay}" "${TOUCH_EXIT:=1}" "${CONNECT_TIMEOUT:=8}" "${MAX_TIME:=25}" "${OFFLINE_AFTER:=2}"

# --- FBInk: prefer the KMC (hdnext) build, fall back to libkh -------------------------
find_fbink() {
    for f in /var/local/kmc/kindlehf/bin/fbink /var/local/kmc/bin/fbink /mnt/us/libkh/bin/fbink /usr/bin/fbink; do
        [ -x "$f" ] && { echo "$f"; return 0; }
    done
    return 1
}
FBINK="${FBINK:-$(find_fbink)}"

log() {
    printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$KD_LOG"
}

event() {   # persistent + RAM log
    log "$*"
    printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$KD_EVENTS"
}

rotate_logs() {
    for f in "$KD_LOG" "$KD_EVENTS"; do
        [ -f "$f" ] || continue
        sz=$(wc -c < "$f" 2>/dev/null || echo 0)
        max=$KD_LOG_MAX
        [ "$f" = "$KD_EVENTS" ] && max=65536
        if [ "$sz" -gt "$max" ]; then
            mv -f "$f" "$f.1"
        fi
    done
}

is_root() { [ "$(id -u)" = "0" ]; }

framework_running() { initctl status framework 2>/dev/null | grep -q "start/running"; }
pillow_running() { initctl status pillow 2>/dev/null | grep -q "start/running"; }
statusbar_running() { initctl status statusbar 2>/dev/null | grep -q "start/running"; }

client_pid() {
    [ -f "$KD_PIDFILE" ] || return 1
    p=$(cat "$KD_PIDFILE" 2>/dev/null)
    [ -n "$p" ] && kill -0 "$p" 2>/dev/null && { echo "$p"; return 0; }
    return 1
}

# Touchscreen event device, detected from /proc (falls back to event2 on PW4)
touch_device() {
    awk '
        /^N: Name=/ { name=tolower($0) }
        /^H: Handlers=/ {
            if (name ~ /goodix|cyttsp|zforce|touch|_ts"|-ts"/) {
                if (match($0, /event[0-9]+/)) { print "/dev/input/" substr($0, RSTART, RLENGTH); exit }
            }
        }' /proc/bus/input/devices 2>/dev/null | head -n1
}

fb_msg() {   # centred message, full clear
    [ -n "$FBINK" ] || return 0
    "$FBINK" -q -c -f -M -m -S 3 "$1" >/dev/null 2>&1
    [ -n "$2" ] && "$FBINK" -q -M -m -y 3 -S 2 "$2" >/dev/null 2>&1
    return 0
}

# Restore the normal Kindle UI. Safe to call repeatedly / when nothing was changed.
restore_ui() {
    prev_pss=0
    fw_was=1
    pillow_was=1
    sb_was=1
    mode_used=exclusive
    if [ -f "$KD_UISTATE" ]; then
        # shellcheck disable=SC1090
        . "$KD_UISTATE"
        prev_pss=${PREV_PREVENT_SCREENSAVER:-0}
        fw_was=${FRAMEWORK_WAS_RUNNING:-1}
        pillow_was=${PILLOW_WAS_RUNNING:-1}
        sb_was=${STATUSBAR_WAS_RUNNING:-1}
        mode_used=${SCREEN_MODE_USED:-exclusive}
    fi
    lipc-set-prop com.lab126.powerd preventScreenSaver "$prev_pss" 2>/dev/null
    rm -f "$KD_RUN/paused"

    if [ "$mode_used" = overlay ] && framework_running; then
        t0=$(date +%s)
        [ "$sb_was" = 1 ] && ! statusbar_running && start statusbar >/dev/null 2>&1
        lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home >/dev/null 2>&1
        i=0
        while [ $i -lt 20 ]; do
            sleep 1; i=$((i + 1))
            [ "$(lipc-get-prop com.lab126.appmgrd activeApp 2>/dev/null)" = "com.lab126.KPPMainApp" ] && break
        done
        sleep 1
        DISPLAY=:0 xrefresh >/dev/null 2>&1
        sleep 2
        DISPLAY=:0 xrefresh >/dev/null 2>&1
        event "restore (overlay): UI back after $(( $(date +%s) - t0 ))s (activeApp=$(lipc-get-prop com.lab126.appmgrd activeApp 2>/dev/null))"
        rm -f "$KD_UISTATE"
        return 0
    fi
    [ "$sb_was" = 1 ] && framework_running && ! statusbar_running && start statusbar >/dev/null 2>&1

    # Pillow (status bar / dialogs) first, as at boot. It was stopped together with the
    # framework so that appmgrd's spurious "Application Error" alert is discarded.
    if [ "$pillow_was" = "1" ] && ! pillow_running; then
        event "restore: starting pillow"
        start pillow >/dev/null 2>&1
        sleep 2
    fi

    if [ "$fw_was" = "1" ] && ! framework_running; then
        fb_msg "Returning to Kindle..." "This takes about a minute"
        event "restore: starting framework"
        # Behaviour verified on PW4 / FW 5.18.1.1.1:
        #  * ~60 s after `start framework`, appmgrd launches the default app (KPPMainApp = Home)
        #    by itself and emits appActivating.
        #  * Sending "go home" before that makes appmgrd fail and pop an "Application Error"
        #    alert; sending it while KPPMainApp is already in front is unnecessary.
        #  * The UI then only repaints regions it thinks changed, so force a full X redraw.
        t0=$(date +%s)
        lipc-wait-event -s 240 com.lab126.appmgrd appActivating > "$KD_RUN/appwait.out" 2>&1 &
        waiter=$!
        start framework >/dev/null 2>&1
        wait "$waiter" 2>/dev/null
        rm -f "$KD_RUN/appwait.out"
        # lipc-wait-event may return early without reporting the event; poll as well.
        i=0
        while [ $i -lt 120 ] && [ -z "$(lipc-get-prop com.lab126.appmgrd activeApp 2>/dev/null)" ]; do
            sleep 2; i=$((i + 2))
        done
        sleep 6
        app=$(lipc-get-prop com.lab126.appmgrd activeApp 2>/dev/null)
        if [ "$app" != "com.lab126.KPPMainApp" ]; then
            event "restore: activeApp=$app, opening Home"
            lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home >/dev/null 2>&1
            i=0
            while [ $i -lt 30 ]; do
                sleep 2; i=$((i + 2))
                [ "$(lipc-get-prop com.lab126.appmgrd activeApp 2>/dev/null)" = "com.lab126.KPPMainApp" ] && break
            done
        fi
        sleep 2
        DISPLAY=:0 xrefresh >/dev/null 2>&1
        sleep 3
        DISPLAY=:0 xrefresh >/dev/null 2>&1   # second pass catches late redraws
        event "restore: UI back after $(( $(date +%s) - t0 ))s (activeApp=$(lipc-get-prop com.lab126.appmgrd activeApp 2>/dev/null))"
    elif framework_running; then
        # UI was never stopped (e.g. `dashctl once` / `test`): just make X repaint everything.
        DISPLAY=:0 xrefresh >/dev/null 2>&1
    fi
    rm -f "$KD_UISTATE"
}
