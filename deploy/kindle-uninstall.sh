#!/usr/bin/env bash
# Remove the dashboard from the Kindle: stops it (restoring the UI), disables
# boot start if enabled, deletes the client folder and the Library scriptlets.
# Does not touch the jailbreak, KPM/KMC, Jobman, FBInk or update blocking.
set -euo pipefail
KINDLE="${KINDLE:-kindle}"
ssh -o BatchMode=yes -o LogLevel=ERROR "$KINDLE" '
  D=/mnt/us/kindle-dashboard
  if [ -x $D/bin/dashctl ]; then
    sh $D/bin/dashctl stop || true
    sh $D/bin/dashctl boot disable || true
  fi
  rm -f "/mnt/us/documents/Dashboard - Start.sh" "/mnt/us/documents/Dashboard - Stop.sh"
  rm -rf "/mnt/us/documents/Dashboard - Start.sdr" "/mnt/us/documents/Dashboard - Stop.sdr"
  rm -rf /mnt/us/extensions/kindle-dashboard
  rm -rf $D /tmp/kindle-dashboard
  echo "removed. (backup, if any, kept at /mnt/us/kindle-dashboard-backup.tar)"
'
