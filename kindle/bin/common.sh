# Shared helpers for the e-reader dashboard client (POSIX sh / BusyBox ash).
# shellcheck shell=sh
#
# Settings, lowest to highest priority:
#   built-in defaults  <  etc/device.conf (written by `dashctl doctor`)  <  etc/client.conf (yours)
# A value of "auto" in client.conf means "use what doctor detected".
# Platform specifics (Kindle, Kobo) live in bin/platform-<name>.sh.

# Install dir = parent of this bin/ directory (can be overridden), so the client runs from
# /mnt/us/kindle-dashboard on a Kindle, /mnt/onboard/.adds/kindle-dashboard on a Kobo, or a
# test copy anywhere.
if [ -z "$KD_HOME" ]; then
    case "$0" in
        */bin/*) KD_HOME=$(cd "$(dirname "$0")/.." 2>/dev/null && pwd) ;;
    esac
    KD_HOME="${KD_HOME:-/mnt/us/kindle-dashboard}"
fi
export KD_HOME
KD_RUN="${KD_RUN:-/tmp/kindle-dashboard}"  # RAM-backed on Kindle (/tmp -> /var/tmp) and Kobo
KD_PIDFILE="$KD_RUN/client.pid"
KD_LOCK="$KD_RUN/client.lock"
KD_LOG="$KD_RUN/client.log"
KD_STATE="$KD_RUN/state"
KD_UISTATE="$KD_RUN/ui-state"
KD_EVENTS="$KD_HOME/logs/events.log"      # small persistent log (start/stop/errors only)
KD_DEVICE_CONF="$KD_HOME/etc/device.conf"
KD_LOG_MAX=262144

mkdir -p "$KD_RUN" "$KD_HOME/logs" "$KD_HOME/etc" 2>/dev/null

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
        [ "$sz" -gt "$max" ] && mv -f "$f" "$f.1"
    done
}

is_root() { [ "$(id -u)" = "0" ]; }
have() { command -v "$1" >/dev/null 2>&1; }

# ---- platform --------------------------------------------------------------------------
detect_platform() {
    if [ -x /usr/bin/lipc-get-prop ] || have lipc-get-prop; then echo kindle
    elif [ -d /mnt/onboard/.kobo ] || [ -d /usr/local/Kobo ]; then echo kobo
    else echo unknown
    fi
}

# ---- settings --------------------------------------------------------------------------
# shellcheck disable=SC1090
[ -f "$KD_DEVICE_CONF" ] && . "$KD_DEVICE_CONF"
# shellcheck disable=SC1090
[ -f "$KD_HOME/etc/client.conf" ] && . "$KD_HOME/etc/client.conf"

KD_PLATFORM="${KD_PLATFORM:-${DET_PLATFORM:-$(detect_platform)}}"
[ -f "$KD_HOME/bin/platform-$KD_PLATFORM.sh" ] || KD_PLATFORM=unknown
# shellcheck disable=SC1090
. "$KD_HOME/bin/platform-$KD_PLATFORM.sh"

# Checked by the commands that talk to the server (doctor works without it).
need_server() {
    case "$SERVER_URL" in
        "") echo "SERVER_URL not set in $KD_HOME/etc/client.conf" >&2; exit 2 ;;
        *"<"*|*">"*) echo "$KD_HOME/etc/client.conf: SERVER_URL still contains a placeholder ($SERVER_URL)" >&2; exit 2 ;;
    esac
}
SERVER_BASE=${SERVER_URL%/dashboard.png}

auto() { [ -z "$1" ] || [ "$1" = auto ]; }   # unset or "auto"
# Older configs used EXPECT_W/EXPECT_H and TOUCH_EXIT; keep honouring them.
[ -n "$EXPECT_W" ] && auto "$SCREEN_W" && SCREEN_W=$EXPECT_W
[ -n "$EXPECT_H" ] && auto "$SCREEN_H" && SCREEN_H=$EXPECT_H
[ -n "$TOUCH_EXIT" ] && auto "$EXIT_ON_INPUT" && EXIT_ON_INPUT=$TOUCH_EXIT
auto "$SCREEN_W" && SCREEN_W=$DET_W
auto "$SCREEN_H" && SCREEN_H=$DET_H
auto "$SCREEN_MODE" && SCREEN_MODE=${DET_SCREEN_MODE:-$PLAT_DEFAULT_MODE}
auto "$EXIT_ON_INPUT" && EXIT_ON_INPUT=1
auto "$FB_SCALE" && FB_SCALE=$DET_SCALE
: "${INTERVAL:=60}" "${FULL_REFRESH_EVERY:=30}" "${CONNECT_TIMEOUT:=8}" "${MAX_TIME:=25}" "${OFFLINE_AFTER:=2}"
: "${FB_SCALE:=3}"
if auto "$EXIT_HINT"; then
    case "$DET_EXIT_KIND" in
        keys) EXIT_HINT="Press a button to exit" ;;
        *) EXIT_HINT="Tap screen to exit" ;;
    esac
fi

# ---- FBInk ------------------------------------------------------------------------------
find_fbink() {
    for f in "$KD_HOME/bin/fbink" \
             /var/local/kmc/kindlehf/bin/fbink /var/local/kmc/bin/fbink /mnt/us/libkh/bin/fbink \
             /mnt/us/extensions/MRInstaller/bin/KHF/fbink /mnt/us/extensions/MRInstaller/bin/PW2/fbink \
             /mnt/us/extensions/MRInstaller/bin/K5/fbink /mnt/us/koreader/fbink \
             /usr/local/kfmon/bin/fbink /mnt/onboard/.adds/koreader/fbink /usr/bin/fbink; do
        [ -x "$f" ] && { echo "$f"; return 0; }
    done
    have fbink && { command -v fbink; return 0; }
    return 1
}
FBINK="${FBINK:-${DET_FBINK:-$(find_fbink)}}"
[ -n "$FBINK" ] && [ ! -x "$FBINK" ] && FBINK=$(find_fbink)

fb_msg() {   # centred message, full clear
    [ -n "$FBINK" ] || return 0
    "$FBINK" -q -c -f -M -m -S "$FB_SCALE" "$1" >/dev/null 2>&1
    s2=$((FB_SCALE - 1)); [ "$s2" -lt 1 ] && s2=1
    [ -n "$2" ] && "$FBINK" -q -M -m -y 3 -S "$s2" "$2" >/dev/null 2>&1
    return 0
}

# ---- screen size ------------------------------------------------------------------------
detect_screen() {   # prints "W H" (portrait) or nothing
    w=""; h=""
    if have eips; then           # Kindle: "xres: 1072 yres: 1448"
        set -- $(eips -i 2>/dev/null | awk '{for(i=1;i<NF;i++){if($i=="xres:")x=$(i+1); if($i=="yres:")y=$(i+1)}} END{if(x&&y)print x, y}')
        [ $# -eq 2 ] && { w=$1; h=$2; }
    fi
    if [ -z "$w" ] && [ -n "$FBINK" ]; then   # FBInk state dump (segfaults on some Kindle builds: harmless)
        set -- $( ("$FBINK" -e 2>/dev/null) | tr ';' '\n' | awk -F= '$1=="viewWidth"{x=$2} $1=="viewHeight"{y=$2} END{if(x&&y)print x, y}')
        [ $# -eq 2 ] && { w=$1; h=$2; }
    fi
    if [ -z "$w" ] && [ -r /sys/class/graphics/fb0/modes ]; then   # e.g. "U:1072x1448p-85"
        set -- $(sed -n '1s/^[^:]*:\([0-9]*\)x\([0-9]*\).*/\1 \2/p' /sys/class/graphics/fb0/modes)
        [ $# -eq 2 ] && { w=$1; h=$2; }
    fi
    case "$w$h" in ''|*[!0-9]*) return 1 ;; esac
    [ "$w" -gt "$h" ] && { t=$w; w=$h; h=$t; }      # the dashboard is portrait
    echo "$w $h"
}

# ---- exit input -------------------------------------------------------------------------
touch_device() {
    awk '
        /^N: Name=/ { name=tolower($0) }
        /^H: Handlers=/ {
            if (name ~ /goodix|cyttsp|zforce|elan|ektf|touch|_ts"|-ts"/) {
                if (match($0, /event[0-9]+/)) { print "/dev/input/" substr($0, RSTART, RLENGTH); exit }
            }
        }' ${KD_INPUT_DEVICES:-/proc/bus/input/devices} 2>/dev/null | head -n1
}
key_device() {   # page-turn / keyboard buttons on non-touch models (never the power key)
    awk '
        /^N: Name=/ { name=tolower($0) }
        /^H: Handlers=/ {
            if ($0 ~ /kbd/ && name !~ /power|pwrkey|powerkey|bd71827|max77696|snvs/) {
                if (match($0, /event[0-9]+/)) { print "/dev/input/" substr($0, RSTART, RLENGTH); exit }
            }
        }' ${KD_INPUT_DEVICES:-/proc/bus/input/devices} 2>/dev/null | head -n1
}

# ---- downloads (curl, or BusyBox wget) -----------------------------------------------------
# http_get URL OUTFILE HEADERFILE -> rc 0/1; sets HTTP_CODE
http_get() {
    HTTP_CODE=""
    rm -f "$2" "$3"
    if have curl; then
        HTTP_CODE=$(curl -sS -o "$2" -D "$3" -w '%{http_code}' \
            --connect-timeout "$CONNECT_TIMEOUT" --max-time "$MAX_TIME" "$1" 2>>"$KD_LOG") || return 1
    elif have wget; then
        wget -q -S -T "$MAX_TIME" -O "$2" "$1" 2>"$3.raw" || { rm -f "$3.raw"; return 1; }
        sed 's/^ *//' "$3.raw" > "$3"; rm -f "$3.raw"
        HTTP_CODE=$(awk '/^HTTP\//{c=$2} END{print c}' "$3")
        [ -n "$HTTP_CODE" ] || HTTP_CODE=200   # this wget can't show headers; rc 0 means OK
    else
        echo "neither curl nor wget available" >> "$KD_LOG"; return 1
    fi
    return 0
}
header() {   # header NAME FILE -> value
    tr -d '\r' < "$2" 2>/dev/null | awk -F': ' -v n="$(echo "$1" | tr 'A-Z' 'a-z')" 'tolower($1)==n{v=$2} END{print v}'
}

client_pid() {
    [ -f "$KD_PIDFILE" ] || return 1
    p=$(cat "$KD_PIDFILE" 2>/dev/null)
    [ -n "$p" ] && kill -0 "$p" 2>/dev/null && { echo "$p"; return 0; }
    return 1
}

# ---- detection (dashctl doctor) ------------------------------------------------------------
# Writes etc/device.conf. Safe to run any time; nothing on the device is changed.
kd_detect() {
    plat=$(detect_platform)
    fb=$(find_fbink)
    set -- $(FBINK="$fb" detect_screen)
    dw=${1:-}; dh=${2:-}
    scale=3; [ -n "$dw" ] && scale=$(( (dw + 178) / 357 )); [ "$scale" -lt 1 ] && scale=1
    td=$(touch_device); kd=$(key_device)
    if [ -n "$td" ]; then ek=touch; ed=$td; elif [ -n "$kd" ]; then ek=keys; ed=$kd; else ek=none; ed=""; fi
    dl=none; have curl && dl=curl; [ $dl = none ] && have wget && dl=wget
    mode=""; boot=none; PLAT_DET_EXTRA=""
    # shellcheck disable=SC1090
    [ -f "$KD_HOME/bin/platform-$plat.sh" ] && . "$KD_HOME/bin/platform-$plat.sh"
    have plat_detect && plat_detect          # sets mode / boot / PLAT_DET_EXTRA
    {
        echo "# Written by 'dashctl doctor' on $(date '+%Y-%m-%d %H:%M'). Override in client.conf."
        echo "DET_VERSION=$(cat "$KD_HOME/VERSION" 2>/dev/null)"
        echo "DET_PLATFORM=$plat"
        echo "DET_W=$dw"
        echo "DET_H=$dh"
        echo "DET_SCALE=$scale"
        echo "DET_FBINK=$fb"
        echo "DET_DOWNLOADER=$dl"
        echo "DET_EXIT_KIND=$ek"
        echo "DET_EXIT_DEV=$ed"
        echo "DET_SCREEN_MODE=$mode"
        echo "DET_BOOT=$boot"
        [ -n "$PLAT_DET_EXTRA" ] && printf '%s\n' "$PLAT_DET_EXTRA"
    } > "$KD_DEVICE_CONF.tmp" && mv -f "$KD_DEVICE_CONF.tmp" "$KD_DEVICE_CONF"
}

# Problems that stop the client from working; prints one per line (empty = OK).
kd_problems() {
    [ "$KD_PLATFORM" = unknown ] && echo "unsupported device (not a Kindle or Kobo); see README"
    [ -n "$FBINK" ] || echo "FBInk not found (install it: Kindle - KMC/KUAL MRPI package; Kobo - KFMon/NickelMenu)"
    { [ -n "$SCREEN_W" ] && [ -n "$SCREEN_H" ]; } || echo "screen size unknown: set SCREEN_W/SCREEN_H in etc/client.conf"
    have curl || have wget || echo "neither curl nor wget found"
    have flock || echo "flock not found (BusyBox without flock)"
    have setsid || echo "setsid not found"
    return 0
}
