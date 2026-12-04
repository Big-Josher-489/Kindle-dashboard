#!/bin/sh
# Kindle dashboard main loop. Started (detached) by `dashctl start`; do not run directly.
# Downloads a finished PNG from the Ubuntu host every minute, validates it and shows it with FBInk.

KD_HOME="${KD_HOME:-/mnt/us/kindle-dashboard}"
. "$KD_HOME/bin/common.sh"

CUR="$KD_RUN/current.png"
PART="$KD_RUN/next.png.part"
HDRS="$KD_RUN/next.headers"

# ---- single instance ------------------------------------------------------------------
reap_helpers() {   # helpers left behind by an instance that was killed hard (kill -9)
    for f in "$KD_RUN/touch.pid" "$KD_RUN/lipcwait.pid" "$KD_RUN/watchers.pid"; do
        [ -f "$f" ] && kill $(cat "$f") 2>/dev/null
        rm -f "$f"
    done
}
exec 9>"$KD_LOCK"
if ! flock -n 9; then
    if client_pid >/dev/null && [ "$(client_pid)" != "$$" ]; then
        echo "dashboard already running (pid $(client_pid))" >&2
        exit 1
    fi
    # Main process is gone but orphans still hold the lock: clean up and retry once.
    reap_helpers
    sleep 2
    flock -n 9 || { echo "lock still held; see /tmp/kindle-dashboard" >&2; exit 1; }
fi
echo $$ > "$KD_PIDFILE"
reap_helpers

[ -n "$FBINK" ] || { event "FATAL: fbink not found"; exit 1; }

WATCHERS=""
SLEEP_PID=""
STOPPING=0

cleanup() {
    [ "$STOPPING" = 1 ] && return
    STOPPING=1
    trap '' INT TERM HUP USR1
    event "stopping (reason: ${1:-signal})"
    [ -n "$SLEEP_PID" ] && kill "$SLEEP_PID" 2>/dev/null
    # Kill helper processes by recorded PID only (never by pattern: Jobman runs a
    # similar lipc-wait-event of its own).
    for f in "$KD_RUN/touch.pid" "$KD_RUN/lipcwait.pid"; do
        [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null
        rm -f "$f"
    done
    for p in $WATCHERS; do kill "$p" 2>/dev/null; done
    rm -f "$KD_RUN/watchers.pid" "$KD_RUN/woke"
    rm -f "$KD_RUN/power.fifo"
    restore_ui
    rm -f "$KD_PIDFILE" "$PART" "$HDRS"
    event "stopped"
    exit 0
}
trap 'cleanup TERM' TERM
trap 'cleanup INT' INT
trap 'cleanup HUP' HUP
trap 'WAKE=1' USR1
RELOAD=0
trap 'RELOAD=1' USR2     # dashctl reload: re-exec the (updated) script, keep the screen

rotate_logs
event "starting (pid $$, server $SERVER_URL, fbink $FBINK)"

# ---- take over the screen (remember previous state for restore) -----------------------
# SCREEN_MODE=overlay   : keep the Kindle UI running underneath; park it on an inert blank
#                         webview (as Jobman does) and stop only the status bar. Exit ~5 s.
# SCREEN_MODE=exclusive : stop the framework (+ pillow). Nothing can draw over the
#                         dashboard, but returning to the UI takes ~75 s (cvm cold start).
PREV_PSS=$(lipc-get-prop com.lab126.powerd preventScreenSaver 2>/dev/null || echo 0)
FW=0; framework_running && FW=1
PL=0; pillow_running && PL=1
SB=0; statusbar_running && SB=1
MODE="$SCREEN_MODE"
[ "$FW" = 1 ] || MODE=exclusive     # UI already down (e.g. restart after a crash)
if [ ! -f "$KD_UISTATE" ]; then
    printf 'SCREEN_MODE_USED=%s\nPREV_PREVENT_SCREENSAVER=%s\nFRAMEWORK_WAS_RUNNING=%s\nPILLOW_WAS_RUNNING=%s\nSTATUSBAR_WAS_RUNNING=%s\n' \
        "$MODE" "${PREV_PSS:-0}" "$FW" "$PL" "$SB" > "$KD_UISTATE"
else
    MODE=$(sed -n 's/^SCREEN_MODE_USED=//p' "$KD_UISTATE"); MODE=${MODE:-exclusive}
fi
# Let the Library's scriptlet launcher finish first (as Jobman does).
sleep 3
# Keep the Kindle awake:
#  overlay   - reset powerd's idle timer every cycle (touchScreenSaverTimeout). The power
#              button keeps working (sleep screen; we pause drawing until wake-up).
#  exclusive - preventScreenSaver=1 (powerd then ignores the power button; there is no
#              UI to draw a sleep screen anyway).
keep_awake() {
    if [ "$MODE" = overlay ]; then
        lipc-set-prop com.lab126.powerd touchScreenSaverTimeout 1 2>/dev/null
    fi
}
if [ "$MODE" = overlay ]; then
    # Use the user's own setting (saved at first takeover), so the power button works.
    saved=$(sed -n 's/^PREV_PREVENT_SCREENSAVER=//p' "$KD_UISTATE" 2>/dev/null)
    lipc-set-prop com.lab126.powerd preventScreenSaver "${saved:-0}" 2>/dev/null
else
    lipc-set-prop com.lab126.powerd preventScreenSaver 1 2>/dev/null
fi
keep_awake
if [ "$MODE" = overlay ]; then
    event "overlay mode: parking UI on a blank webview, stopping status bar"
    [ "$SB" = 1 ] && stop statusbar >/dev/null 2>&1
    lipc-set-prop com.lab126.appmgrd start "app://com.lab126.webview/?url=x" >/dev/null 2>&1
    i=0
    while [ $i -lt 15 ]; do
        [ "$(lipc-get-prop com.lab126.appmgrd activeApp 2>/dev/null)" = "com.lab126.webview" ] && break
        sleep 1; i=$((i + 1))
    done
    sleep 2   # let the webview finish drawing before we draw over it
elif [ "$FW" = 1 ]; then
    event "exclusive mode: stopping framework (UI)"
    stop framework >/dev/null 2>&1
    # appmgrd reports the killed home app as an abnormal exit and queues an
    # "Application Error" alert in pillow; restarting pillow on exit discards it.
    if [ "$PL" = 1 ]; then
        sleep 2
        event "stopping pillow (alerts/status bar)"
        stop pillow >/dev/null 2>&1
    fi
    sleep 2
fi
"$FBINK" -q -c -f >/dev/null 2>&1

# ---- watchers --------------------------------------------------------------------------
MAIN=$$
TOUCH_DEV=$(touch_device); [ -n "$TOUCH_DEV" ] || TOUCH_DEV=/dev/input/event2
if [ "$TOUCH_EXIT" = 1 ] && [ -c "$TOUCH_DEV" ]; then
    (
        sleep 5   # ignore the tap that launched us
        # Any touch event (the first 16-byte input_event) ends the dashboard, except while
        # paused (sleep screen) or within 5 s of waking up.
        while :; do
            dd if="$TOUCH_DEV" of=/dev/null bs=16 count=1 2>/dev/null 9>&- &
            echo $! > "$KD_RUN/touch.pid"
            wait $! || exit 0
            woke=$(cat "$KD_RUN/woke" 2>/dev/null || echo 0)
            if [ -f "$KD_RUN/paused" ] || [ $(( $(date +%s) - ${woke:-0} )) -lt 5 ]; then
                sleep 1; continue
            fi
            printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "touch detected on $TOUCH_DEV -> exit" >> "$KD_LOG"
            rm -f "$KD_RUN/touch.pid"
            kill -TERM "$MAIN" 2>/dev/null
            exit 0
        done
    ) 9>&- &
    WATCHERS="$WATCHERS $!"
    log "touch-exit watcher on $TOUCH_DEV"
fi
# Power button / screensaver: redraw immediately when the device wakes up again.
rm -f "$KD_RUN/power.fifo"; mkfifo "$KD_RUN/power.fifo"
lipc-wait-event -m com.lab126.powerd '*' > "$KD_RUN/power.fifo" 2>/dev/null 9>&- &
echo $! > "$KD_RUN/lipcwait.pid"
(
    while read -r ev _; do
        case "$ev" in
            goingToScreenSaver|outOfScreenSaver|readyToSuspend|resuming)
                printf '%s power event: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$ev" >> "$KD_LOG" ;;
        esac
        case "$ev" in
            goingToScreenSaver) : > "$KD_RUN/paused" ;;
            outOfScreenSaver) date +%s > "$KD_RUN/woke"; rm -f "$KD_RUN/paused"; kill -USR1 "$MAIN" 2>/dev/null ;;
        esac
    done < "$KD_RUN/power.fifo"
) 9>&- &
WATCHERS="$WATCHERS $!"
echo "$WATCHERS" > "$KD_RUN/watchers.pid"

# ---- helpers ---------------------------------------------------------------------------
png_dims() {   # prints "W H" from the IHDR chunk, or nothing
    magic=$(head -c 8 "$1" 2>/dev/null | od -An -tx1 | tr -d ' \n')
    [ "$magic" = "89504e470d0a1a0a" ] || return 1
    set -- $(od -An -tu1 -j16 -N8 "$1" 2>/dev/null)
    [ $# -eq 8 ] || return 1
    echo "$(( ($1<<24) + ($2<<16) + ($3<<8) + $4 )) $(( ($5<<24) + ($6<<16) + ($7<<8) + $8 ))"
}

ensure_wifi() {
    st=$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)
    [ "$st" = "CONNECTED" ] && return 0
    log "wifi state: ${st:-unknown}; asking connection manager to reconnect"
    [ "$(lipc-get-prop com.lab126.cmd wirelessEnable 2>/dev/null)" = "1" ] || lipc-set-prop com.lab126.cmd wirelessEnable 1 2>/dev/null
    lipc-set-prop com.lab126.cmd ensureConnection "wifi" 2>/dev/null
    return 1
}

fetch() {   # -> 0 and $PART validated, or 1 with $FETCH_ERR
    rm -f "$PART" "$HDRS"
    batt=$(lipc-get-prop com.lab126.powerd battLevel 2>/dev/null)
    chg=$(lipc-get-prop com.lab126.powerd isCharging 2>/dev/null)
    hint=$(printf '%s' "$EXIT_HINT" | sed 's/ /%20/g')
    [ "$TOUCH_EXIT" = 1 ] || hint=""
    url="$SERVER_URL?battery=${batt:-}&charging=${chg:-}&hint=$hint"
    code=$(curl -sS -o "$PART" -D "$HDRS" -w '%{http_code}' \
        --connect-timeout "$CONNECT_TIMEOUT" --max-time "$MAX_TIME" "$url" 2>>"$KD_LOG")
    rc=$?
    if [ $rc -ne 0 ]; then FETCH_ERR="curl exit $rc"; return 1; fi
    if [ "$code" != "200" ]; then FETCH_ERR="HTTP $code"; return 1; fi
    dims=$(png_dims "$PART") || { FETCH_ERR="not a PNG"; return 1; }
    [ "$dims" = "$EXPECT_W $EXPECT_H" ] || { FETCH_ERR="unexpected size $dims"; return 1; }
    want=$(tr -d '\r' < "$HDRS" | awk -F': ' 'tolower($1)=="x-content-sha256"{print $2}')
    if [ -n "$want" ]; then
        got=$(sha256sum "$PART" | cut -d' ' -f1)
        [ "$got" = "$want" ] || { FETCH_ERR="checksum mismatch"; return 1; }
    fi
    if tr -d '\r' < "$HDRS" | grep -qi '^x-dashboard-mock: 1'; then
        FETCH_ERR="server sent mock data on the live endpoint"; return 1
    fi
    return 0
}

show() {   # $1 = full|partial
    if [ "$1" = full ]; then
        "$FBINK" -q -f -W GC16 -g file="$CUR" >/dev/null 2>&1
    else
        "$FBINK" -q -W GL16 -g file="$CUR" >/dev/null 2>&1
    fi
}

offline_banner() {   # inverted 2-row bar replacing the footer band at the bottom
    # This FBInk build's default font is 8x8; at scale 3 a cell is 24x24 px and the
    # screen is 44 columns wide. Rows -2/-1 (counted from the bottom) cover y ~1396-1444.
    msg="OFFLINE since $1 - retrying"
    cols=$(( EXPECT_W / 24 ))
    pad=$(( (cols - ${#msg}) / 2 )); [ $pad -lt 0 ] && pad=0
    line=$(printf "%${pad}s%s%$(( cols - pad - ${#msg} ))s" "" "$msg" "")
    blank=$(printf "%${cols}s" "")
    "$FBINK" -q -h -y -2 -S 3 "$blank" >/dev/null 2>&1
    "$FBINK" -q -h -y -1 -S 3 "$line" >/dev/null 2>&1
}

# ---- main loop -------------------------------------------------------------------------
fails=0
ok_count=0
offline_since=""
force_full=1
WAKE=0
rm -f "$KD_RUN/paused"
while :; do
    rotate_logs
    if [ -f "$KD_RUN/paused" ]; then
        # Screensaver/sleep (power button): don't draw over the sleep screen.
        log "paused (screensaver)"
        force_full=1
    elif fetch; then
        mv -f "$PART" "$CUR"          # atomic replace on tmpfs
        if [ $force_full = 1 ] || [ $((ok_count % FULL_REFRESH_EVERY)) -eq 0 ]; then
            show full; mode=full
        else
            show partial; mode=partial
        fi
        ok_count=$((ok_count + 1))
        [ $fails -gt 0 ] && event "recovered after $fails failed attempt(s)"
        fails=0; offline_since=""; force_full=0
        log "ok #$ok_count ($mode)"
        printf 'last_ok=%s\nok_count=%s\nfails=0\n' "$(date +%s)" "$ok_count" > "$KD_STATE"
    else
        fails=$((fails + 1))
        [ -z "$offline_since" ] && offline_since=$(date '+%H:%M')
        if [ $fails -eq 1 ] || [ $((fails % 30)) -eq 0 ]; then
            event "update failed ($fails): $FETCH_ERR"     # also goes to the RAM log
        else
            log "update failed ($fails): $FETCH_ERR"
        fi
        ensure_wifi
        if [ $fails -ge "$OFFLINE_AFTER" ]; then
            [ -f "$CUR" ] || fb_msg "Dashboard offline" "Waiting for $(echo "$SERVER_URL" | cut -d/ -f3)"
            offline_banner "$offline_since"
            force_full=1               # repaint cleanly once we're back
        fi
        printf 'last_ok=%s\nok_count=%s\nfails=%s\nlast_error=%s\n' \
            "$(sed -n 's/^last_ok=//p' "$KD_STATE" 2>/dev/null)" "$ok_count" "$fails" "$FETCH_ERR" > "$KD_STATE"
    fi

    [ -f "$KD_RUN/paused" ] || keep_awake
    # Sleep until just after the next minute boundary (server renders the current minute).
    now=$(date +%s)
    if [ "$INTERVAL" -eq 60 ]; then
        delay=$((60 - now % 60 + 2))
    else
        delay=$INTERVAL
    fi
    [ $fails -gt 0 ] && [ $delay -gt 30 ] && [ $fails -lt 3 ] && delay=20   # quick first retries
    WAKE=0
    sleep "$delay" 9>&- &
    SLEEP_PID=$!
    wait "$SLEEP_PID" 2>/dev/null
    kill "$SLEEP_PID" 2>/dev/null
    SLEEP_PID=""
    if [ "$WAKE" = 1 ] && [ ! -f "$KD_RUN/paused" ]; then
        log "woke up (power event): full refresh"
        force_full=1
        i=0   # give Wi-Fi a moment to reconnect after sleep
        while [ $i -lt 20 ] && [ "$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)" != "CONNECTED" ]; do
            sleep 1; i=$((i + 1))
        done
    fi
    if [ "$RELOAD" = 1 ]; then
        event "reloading client script (version $(cat "$KD_HOME/VERSION" 2>/dev/null))"
        for f in "$KD_RUN/touch.pid" "$KD_RUN/lipcwait.pid"; do
            [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null; rm -f "$f"
        done
        for p in $WATCHERS; do kill "$p" 2>/dev/null; done
        rm -f "$KD_RUN/watchers.pid" "$KD_RUN/power.fifo"
        exec sh "$KD_HOME/bin/dashboard-loop.sh"
    fi
done
