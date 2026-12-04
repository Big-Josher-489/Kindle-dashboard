#!/usr/bin/env bash
# Deploy (or update) the Kindle client over SSH. Uses tar over the SSH channel,
# so it works even if the Kindle's SSH server has no SFTP subsystem.
#
#   deploy/kindle-deploy.sh            deploy/update client + Library scriptlets
#   KINDLE=kindle deploy/kindle-deploy.sh
#
# Before overwriting, the previous install (minus logs) is saved on the Kindle as
# /mnt/us/kindle-dashboard-backup.tar for rollback (see README).
set -euo pipefail
cd "$(dirname "$0")/.."

KINDLE="${KINDLE:-kindle}"           # ssh alias (see ~/.ssh/config)
REMOTE=/mnt/us/kindle-dashboard
SSH=(ssh -o BatchMode=yes -o LogLevel=ERROR "$KINDLE")

echo "== checking device"
"${SSH[@]}" 'set -e
  [ "$(id -u)" = 0 ] || { echo "not root" >&2; exit 1; }
  uname -m | grep -q armv7 || { echo "unexpected arch $(uname -m)" >&2; exit 1; }
  [ -e /lib/ld-linux-armhf.so.3 ] || echo "warning: no armhf loader"
  for f in /var/local/kmc/kindlehf/bin/fbink /mnt/us/libkh/bin/fbink; do [ -x "$f" ] && { echo "fbink: $f"; break; }; done
  command -v tar >/dev/null && command -v curl >/dev/null && command -v flock >/dev/null
'

if "${SSH[@]}" "[ -d $REMOTE ]"; then
  echo "== backing up existing install to /mnt/us/kindle-dashboard-backup.tar"
  "${SSH[@]}" "cd /mnt/us && tar -cf kindle-dashboard-backup.tar --exclude=kindle-dashboard/logs kindle-dashboard 2>/dev/null || tar -cf kindle-dashboard-backup.tar kindle-dashboard"
fi

echo "== copying client to $REMOTE"
tar -C kindle -cf - bin etc share VERSION | "${SSH[@]}" "mkdir -p $REMOTE/logs && tar -C $REMOTE -xf - && chmod +x $REMOTE/bin/*"

echo "== installing Library scriptlets"
tar -C kindle/documents -cf - . | "${SSH[@]}" "tar -C /mnt/us/documents -xf - && ls -1 /mnt/us/documents | grep '^Dashboard'"

echo "== verifying"
"${SSH[@]}" "sh -n $REMOTE/bin/dashboard-loop.sh && sh -n $REMOTE/bin/dashctl && cat $REMOTE/VERSION && $REMOTE/bin/dashctl env"
if "${SSH[@]}" "sh $REMOTE/bin/dashctl status | grep -q 'dashboard: running'"; then
  "${SSH[@]}" "sh $REMOTE/bin/dashctl reload"
else
  echo "done. Start with:  ssh $KINDLE $REMOTE/bin/dashctl start"
fi
