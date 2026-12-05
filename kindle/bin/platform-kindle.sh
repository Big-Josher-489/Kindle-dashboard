# Kindle platform layer (sourced by common.sh). POSIX sh / BusyBox ash.
# shellcheck shell=sh
#
# Verified on a Kindle Paperwhite 4, FW 5.18.1.1.1 (overlay + exclusive modes, power button,
# restore). Other models/firmware: see the compatibility table in README.md.
#
# SCREEN_MODE
#   overlay   - keep the Kindle UI running, park it on an inert blank webview (as Jobman does),
#               stop only the status bar. Exit ~10 s. Needs FW 5.x with com.lab126.webview;
#               if the webview does not come up, the client falls back to exclusive.
#   exclusive - stop the framework (+ pillow). Nothing draws over the dashboard. Exit ~75 s.
#   legacy    - UNTESTED: firmware without upstart (FW < 5): /etc/init.d/framework stop/start.

PLAT_DEFAULT_MODE=overlay
PLAT_NAME="Kindle"

has_upstart() { have initctl && [ -d /etc/upstart ]; }

framework_running() {
    if has_upstart; then initctl status framework 2>/dev/null | grep -q "start/running"
    else pidof cvm >/dev/null 2>&1      # legacy: the Java framework process
    fi
}
pillow_running() { has_upstart && initctl status pillow 2>/dev/null | grep -q "start/running"; }
statusbar_running() { has_upstart && initctl status statusbar 2>/dev/null | grep -q "start/running"; }

plat_detect() {   # called by kd_detect: set $mode, $boot, $PLAT_DET_EXTRA
    if has_upstart; then mode=overlay; boot=upstart; else mode=legacy; boot=none; fi
    fw=$(head -n1 /etc/prettyversion.txt 2>/dev/null | sed 's/ (.*//')
    hf=no; [ -e /lib/ld-linux-armhf.so.3 ] && hf=yes
    PLAT_DET_EXTRA="DET_FIRMWARE=\"$fw\"
DET_HARDFLOAT=$hf
DET_MODEL_CODE=$(cut -c3-6 /proc/usid 2>/dev/null)"
}

plat_info() {    # extra lines for `dashctl doctor`
    echo "firmware: $(head -n1 /etc/prettyversion.txt 2>/dev/null | sed 's/ (.*//')"
    echo "device code: $(cut -c3-6 /proc/usid 2>/dev/null) (model id only, not the serial)"
    echo "hard-float userland (FW >= 5.16.3): $([ -e /lib/ld-linux-armhf.so.3 ] && echo yes || echo no)"
    echo "upstart: $(has_upstart && echo yes || echo no)"
    echo "KMC/hdnext: $([ -d /var/local/kmc ] && echo yes || echo no) · KUAL extensions dir: $([ -d /mnt/us/extensions ] && echo yes || echo no)"
    echo "Library scriptlets (SH_Integration): $([ -x /var/local/kmc/kindlehf/bin/sh_integration_launcher ] && echo yes || echo no)"
}

plat_battery() { lipc-get-prop com.lab126.powerd battLevel 2>/dev/null; }
plat_charging() { lipc-get-prop com.lab126.powerd isCharging 2>/dev/null; }
plat_wifi_ok() { [ "$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)" = "CONNECTED" ]; }
plat_wifi_reconnect() {
    st=$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)
    log "wifi state: ${st:-unknown}; asking connection manager to reconnect"
    [ "$(lipc-get-prop com.lab126.cmd wirelessEnable 2>/dev/null)" = "1" ] || lipc-set-prop com.lab126.cmd wirelessEnable 1 2>/dev/null
    lipc-set-prop com.lab126.cmd ensureConnection "wifi" 2>/dev/null
}
plat_ui_running() { framework_running; }
plat_status() {
    framework_running && echo "kindle UI (framework): running" || echo "kindle UI (framework): STOPPED"
    echo "preventScreenSaver: $(lipc-get-prop com.lab126.powerd preventScreenSaver 2>/dev/null)"
    echo "wifi: $(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)"
}

# ---- take over the screen; remembers the previous state in $KD_UISTATE -----------------------
_set_mode_used() { sed -i "s/^SCREEN_MODE_USED=.*/SCREEN_MODE_USED=$1/" "$KD_UISTATE" 2>/dev/null; MODE=$1; }

plat_takeover() {   # uses/sets $MODE
    PREV_PSS=$(lipc-get-prop com.lab126.powerd preventScreenSaver 2>/dev/null || echo 0)
    FW=0; framework_running && FW=1
    PL=0; pillow_running && PL=1
    SB=0; statusbar_running && SB=1
    MODE="$SCREEN_MODE"
    [ "$MODE" = overlay ] && ! has_upstart && MODE=legacy
    [ "$FW" = 1 ] || { [ "$MODE" = legacy ] || MODE=exclusive; }   # UI already down (restart after a crash)
    if [ ! -f "$KD_UISTATE" ]; then
        printf 'SCREEN_MODE_USED=%s\nPREV_PREVENT_SCREENSAVER=%s\nFRAMEWORK_WAS_RUNNING=%s\nPILLOW_WAS_RUNNING=%s\nSTATUSBAR_WAS_RUNNING=%s\n' \
            "$MODE" "${PREV_PSS:-0}" "$FW" "$PL" "$SB" > "$KD_UISTATE"
    else
        MODE=$(sed -n 's/^SCREEN_MODE_USED=//p' "$KD_UISTATE"); MODE=${MODE:-exclusive}
    fi
    sleep 3   # let the Library/KUAL launcher finish first (as Jobman does)
    if [ "$MODE" = overlay ]; then
        # Keep the user's own screensaver setting so the power button works; plat_keep_awake
        # resets powerd's idle timer every cycle instead.
        saved=$(sed -n 's/^PREV_PREVENT_SCREENSAVER=//p' "$KD_UISTATE" 2>/dev/null)
        lipc-set-prop com.lab126.powerd preventScreenSaver "${saved:-0}" 2>/dev/null
        event "overlay mode: parking UI on a blank webview, stopping status bar"
        [ "$SB" = 1 ] && stop statusbar >/dev/null 2>&1
        lipc-set-prop com.lab126.appmgrd start "app://com.lab126.webview/?url=x" >/dev/null 2>&1
        i=0
        while [ $i -lt 15 ]; do
            [ "$(lipc-get-prop com.lab126.appmgrd activeApp 2>/dev/null)" = "com.lab126.webview" ] && break
            sleep 1; i=$((i + 1))
        done
        if [ $i -ge 15 ]; then
            event "overlay: blank webview did not come up on this firmware; falling back to exclusive"
            _set_mode_used exclusive
        else
            sleep 2   # let the webview finish drawing before we draw over it
        fi
    fi
    if [ "$MODE" = exclusive ]; then
        lipc-set-prop com.lab126.powerd preventScreenSaver 1 2>/dev/null
        if framework_running; then
            event "exclusive mode: stopping framework (UI)"
            stop framework >/dev/null 2>&1
            # appmgrd reports the killed home app as an abnormal exit and queues an
            # "Application Error" alert in pillow; restarting pillow on exit discards it.
            if pillow_running; then
                sleep 2
                event "stopping pillow (alerts/status bar)"
                stop pillow >/dev/null 2>&1
            fi
            sleep 2
        fi
    elif [ "$MODE" = legacy ]; then
        lipc-set-prop com.lab126.powerd preventScreenSaver 1 2>/dev/null
        if framework_running && [ -x /etc/init.d/framework ]; then
            event "legacy mode (UNTESTED): /etc/init.d/framework stop"
            /etc/init.d/framework stop >/dev/null 2>&1
            sleep 2
        fi
    fi
    plat_keep_awake
}

plat_keep_awake() {   # overlay: reset powerd's idle timer (power button keeps working)
    [ "$MODE" = overlay ] && lipc-set-prop com.lab126.powerd touchScreenSaverTimeout 1 2>/dev/null
    return 0
}

# Power button / screensaver: pause drawing while asleep, redraw on wake (signals $1 with USR1).
plat_start_power_watch() {
    have lipc-wait-event || return 0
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
                outOfScreenSaver) date +%s > "$KD_RUN/woke"; rm -f "$KD_RUN/paused"; kill -USR1 "$1" 2>/dev/null ;;
            esac
        done < "$KD_RUN/power.fifo"
    ) 9>&- &
    WATCHERS="$WATCHERS $!"
}

plat_after_wake() {   # give Wi-Fi a moment to reconnect after sleep
    i=0
    while [ $i -lt 20 ] && ! plat_wifi_ok; do sleep 1; i=$((i + 1)); done
}

# ---- restore the normal Kindle UI. Safe to call repeatedly / when nothing was changed. --------
restore_ui() {
    prev_pss=0; fw_was=1; pillow_was=1; sb_was=1; mode_used=exclusive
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

    if [ "$mode_used" = legacy ]; then
        if [ "$fw_was" = 1 ] && ! framework_running && [ -x /etc/init.d/framework ]; then
            fb_msg "Returning to Kindle..." "This takes about a minute"
            event "restore (legacy, UNTESTED): /etc/init.d/framework start"
            /etc/init.d/framework start >/dev/null 2>&1
        fi
        rm -f "$KD_UISTATE"
        return 0
    fi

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
    if [ "$pillow_was" = "1" ] && has_upstart && ! pillow_running; then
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

# ---- optional start on boot ---------------------------------------------------------------------
BOOT_JOB=/etc/upstart/kindle-dashboard.conf
with_rootfs_rw() {   # write to the root fs, then restore its previous ro/rw mode
    was_ro=0
    mount | grep -q " on / type .*(ro[,)]" && was_ro=1
    [ $was_ro = 1 ] && mntroot rw
    "$@"; rc=$?
    sync
    [ $was_ro = 1 ] && mntroot ro
    return $rc
}
plat_boot() {
    case "$1" in
        status) [ -f "$BOOT_JOB" ] && echo "boot start: enabled ($BOOT_JOB)" || echo "boot start: disabled" ;;
        enable)
            has_upstart || { echo "boot start needs upstart (FW 5.x); not available here" >&2; return 1; }
            sed "s#/mnt/us/kindle-dashboard#$KD_HOME#g" "$KD_HOME/share/kindle-dashboard.upstart.conf" > "$KD_RUN/boot.conf"
            with_rootfs_rw cp "$KD_RUN/boot.conf" "$BOOT_JOB" \
                && event "boot start enabled" && echo "enabled: dashboard will start ~60 s after the UI is ready on boot"
            ;;
        disable)
            [ -f "$BOOT_JOB" ] || { echo "already disabled"; return 0; }
            with_rootfs_rw rm -f "$BOOT_JOB" && event "boot start disabled" && echo "disabled"
            ;;
        *) echo "usage: dashctl boot {enable|disable|status}" >&2; return 2 ;;
    esac
}
