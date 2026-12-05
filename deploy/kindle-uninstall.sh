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
  for n in Start Portrait Landscape Stop; do
    rm -rf "/mnt/us/documents/Dashboard - $n.sh" "/mnt/us/documents/Dashboard - $n.sh.sdr" "/mnt/us/documents/Dashboard - $n.sdr"
  done
  rm -rf /mnt/us/extensions/kindle-dashboard
  rm -rf $D /tmp/kindle-dashboard
  echo "removed. (backup, if any, kept at /mnt/us/kindle-dashboard-backup.tar)"
'
