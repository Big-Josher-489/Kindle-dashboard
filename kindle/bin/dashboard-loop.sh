#!/bin/sh
# E-reader dashboard main loop. Started (detached) by `dashctl start`; do not run directly.
# Downloads a finished PNG (sized for this screen) from the server every minute, validates it
# and shows it with FBInk. Device specifics: bin/platform-*.sh.

[ -n "$KD_HOME" ] || KD_HOME=$(cd "$(dirname "$0")/.." && pwd)
. "$KD_HOME/bin/common.sh"
need_server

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
{ [ -n "$SCREEN_W" ] && [ -n "$SCREEN_H" ]; } || { event "FATAL: screen size unknown (run dashctl doctor)"; exit 1; }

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
event "starting (pid $$, $PLAT_NAME, ${SCREEN_W}x${SCREEN_H}, mode $SCREEN_MODE, server $SERVER_URL, fbink $FBINK)"

# ---- take over the screen (previous state is remembered for restore) ---------------------
plat_takeover
"$FBINK" -q -c -f >/dev/null 2>&1

# ---- watchers --------------------------------------------------------------------------
MAIN=$$
EXIT_DEV=${DET_EXIT_DEV:-$(touch_device)}
if [ "$EXIT_ON_INPUT" = 1 ] && [ -c "$EXIT_DEV" ]; then
    (
        sleep 5   # ignore the tap/press that launched us
        # Any input event (the first 16-byte input_event) ends the dashboard, except while
        # paused (sleep screen) or within 5 s of waking up.
        while :; do
            dd if="$EXIT_DEV" of=/dev/null bs=16 count=1 2>/dev/null 9>&- &
            echo $! > "$KD_RUN/touch.pid"
            wait $! || exit 0
            woke=$(cat "$KD_RUN/woke" 2>/dev/null || echo 0)
            if [ -f "$KD_RUN/paused" ] || [ $(( $(date +%s) - ${woke:-0} )) -lt 5 ]; then
                sleep 1; continue
            fi
            printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "input on $EXIT_DEV -> exit" >> "$KD_LOG"
            rm -f "$KD_RUN/touch.pid"
            kill -TERM "$MAIN" 2>/dev/null
            exit 0
        done
    ) 9>&- &
    WATCHERS="$WATCHERS $!"
    log "exit watcher on $EXIT_DEV (${DET_EXIT_KIND:-touch})"
else
    log "no exit input watcher (EXIT_ON_INPUT=$EXIT_ON_INPUT, device '${EXIT_DEV}'); stop via dashctl/launcher"
fi
plat_start_power_watch "$MAIN"
echo "$WATCHERS" > "$KD_RUN/watchers.pid"

# ---- helpers ---------------------------------------------------------------------------
png_dims() {   # prints "W H" from the IHDR chunk, or nothing
    magic=$(head -c 8 "$1" 2>/dev/null | od -An -tx1 | tr -d ' \n')
    [ "$magic" = "89504e470d0a1a0a" ] || return 1
    set -- $(od -An -tu1 -j16 -N8 "$1" 2>/dev/null)
    [ $# -eq 8 ] || return 1
    echo "$(( ($1<<24) + ($2<<16) + ($3<<8) + $4 )) $(( ($5<<24) + ($6<<16) + ($7<<8) + $8 ))"
}

ensure_wifi() { plat_wifi_ok || { plat_wifi_reconnect; return 1; }; }

fetch() {   # -> 0 and $PART validated, or 1 with $FETCH_ERR
    rm -f "$PART" "$HDRS"
    # Layout chosen by the launcher item that started us (dashctl start portrait|landscape);
    # none = the server's default. The image always matches the portrait framebuffer
    # (landscape pages come pre-rotated).
    ORIENT=$(cat "$KD_HOME/etc/orientation" 2>/dev/null)
    case "$ORIENT" in portrait|landscape) ;; *) ORIENT="" ;; esac
    batt=$(plat_battery)
    chg=$(plat_charging)
    hint=$(printf '%s' "$EXIT_HINT" | sed 's/ /%20/g')
    [ "$EXIT_ON_INPUT" = 1 ] || hint=""
    url="$SERVER_URL?battery=${batt:-}&charging=${chg:-}&hint=$hint&w=$SCREEN_W&h=$SCREEN_H${ORIENT:+&orientation=$ORIENT}"
    http_get "$url" "$PART" "$HDRS" || { FETCH_ERR="download failed (network)"; return 1; }
    if [ "$HTTP_CODE" != "200" ]; then FETCH_ERR="HTTP $HTTP_CODE"; return 1; fi
    dims=$(png_dims "$PART") || { FETCH_ERR="not a PNG"; return 1; }
    [ "$dims" = "$SCREEN_W $SCREEN_H" ] || { FETCH_ERR="unexpected size $dims (screen ${SCREEN_W}x$SCREEN_H; old server?)"; return 1; }
    want=$(header x-content-sha256 "$HDRS")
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
    # FBInk's default font is 8x8 px; at scale FB_SCALE a cell is 8*FB_SCALE px (24 px at
    # scale 3 on a 1072 px screen = 44 columns). Rows -2/-1 are counted from the bottom.
    msg="OFFLINE since $1 - retrying"
    cols=$(( SCREEN_W / (8 * FB_SCALE) ))
    [ ${#msg} -gt "$cols" ] && msg="OFFLINE $1"
    pad=$(( (cols - ${#msg}) / 2 )); [ $pad -lt 0 ] && pad=0
    rest=$(( cols - pad - ${#msg} )); [ $rest -lt 0 ] && rest=0
    line=$(printf "%${pad}s%s%${rest}s" "" "$msg" "")
    blank=$(printf "%${cols}s" "")
    "$FBINK" -q -h -y -2 -S "$FB_SCALE" "$blank" >/dev/null 2>&1
    "$FBINK" -q -h -y -1 -S "$FB_SCALE" "$line" >/dev/null 2>&1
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
        if [ "$ORIENT" != "${SHOWN_ORIENT-unset}" ]; then
            [ "${SHOWN_ORIENT-unset}" = unset ] || event "orientation: ${ORIENT:-server default}"
            SHOWN_ORIENT=$ORIENT; force_full=1       # new layout: flash once to clear ghosting
        fi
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

    [ -f "$KD_RUN/paused" ] || plat_keep_awake
    # Sleep until just after the next minute boundary (server renders the current minute).
    now=$(date +%s)
    if [ "$INTERVAL" -eq 60 ]; then
        delay=$((60 - now % 60 + 2))
    else
        delay=$INTERVAL
    fi
    [ $fails -gt 0 ] && [ $delay -gt 30 ] && [ $fails -lt 3 ] && delay=20   # quick first retries
    # A wake request (power button, or `dashctl start <layout>`) that arrived while we were
    # downloading is not lost: it skips this sleep.
    if [ "$WAKE" != 1 ]; then
        sleep "$delay" 9>&- &
        SLEEP_PID=$!
        wait "$SLEEP_PID" 2>/dev/null
        kill "$SLEEP_PID" 2>/dev/null
        SLEEP_PID=""
    fi
    if [ "$WAKE" = 1 ] && [ ! -f "$KD_RUN/paused" ]; then
        log "woke up (power event or layout change): full refresh"
        force_full=1
        plat_after_wake
    fi
    WAKE=0          # handled (a wake while paused means nothing: the screensaver is up)
    if [ "$RELOAD" = 1 ]; then
        event "reloading client script (version $(cat "$KD_HOME/VERSION" 2>/dev/null))"
        for f in "$KD_RUN/touch.pid" "$KD_RUN/lipcwait.pid"; do
            [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null; rm -f "$f"
        done
        for p in $WATCHERS; do kill "$p" 2>/dev/null; done
        rm -f "$KD_RUN/watchers.pid" "$KD_RUN/power.fifo"
        exec sh "$KD_HOME/bin/dashboard-loop.sh"   # re-reads config + device.conf
    fi
done
