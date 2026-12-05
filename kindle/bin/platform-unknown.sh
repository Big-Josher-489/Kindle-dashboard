# Fallback for devices that are neither Kindle nor Kobo: lets `dashctl doctor` explain what is
# missing. The dashboard itself does not run here. (PocketBook / reMarkable: see HANDOFF.md.)
# shellcheck shell=sh
PLAT_DEFAULT_MODE=none
PLAT_NAME="unsupported device"
framework_running() { return 0; }
plat_detect() { mode=none; boot=none; }
plat_info() { echo "platform: unsupported (no lipc = not a Kindle; no /mnt/onboard/.kobo = not a Kobo)"; }
plat_battery() { :; }
plat_charging() { :; }
plat_wifi_ok() { return 0; }
plat_wifi_reconnect() { :; }
plat_ui_running() { return 0; }
plat_status() { echo "platform: unsupported"; }
plat_takeover() { echo "unsupported device" >&2; exit 1; }
plat_keep_awake() { :; }
plat_start_power_watch() { :; }
plat_after_wake() { :; }
restore_ui() { :; }
plat_boot() { echo "not supported" >&2; return 1; }
