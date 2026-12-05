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
REMOTE="${REMOTE:-/mnt/us/kindle-dashboard}"
SSH=(ssh -o BatchMode=yes -o LogLevel=ERROR "$KINDLE")

echo "== checking device"
"${SSH[@]}" 'set -e
  [ "$(id -u)" = 0 ] || { echo "not root" >&2; exit 1; }
  [ -d /mnt/us ] || { echo "not a Kindle (no /mnt/us); for Kobo use the USB package" >&2; exit 1; }
  echo "arch: $(uname -m), hard-float: $([ -e /lib/ld-linux-armhf.so.3 ] && echo yes || echo no)"
  command -v tar >/dev/null || { echo "tar missing" >&2; exit 1; }
'

if "${SSH[@]}" "[ -d $REMOTE ]"; then
  echo "== backing up existing install to /mnt/us/kindle-dashboard-backup.tar"
  "${SSH[@]}" "cd /mnt/us && tar -cf kindle-dashboard-backup.tar --exclude=kindle-dashboard/logs kindle-dashboard 2>/dev/null || tar -cf kindle-dashboard-backup.tar kindle-dashboard"
fi

echo "== copying client to $REMOTE (an existing etc/client.conf is kept)"
tar -C kindle -cf - bin share VERSION | "${SSH[@]}" "mkdir -p $REMOTE/logs $REMOTE/etc && tar -C $REMOTE -xf - && chmod +x $REMOTE/bin/*"
"${SSH[@]}" "cat > $REMOTE/etc/client.conf.default" < kindle/etc/client.conf
if ! "${SSH[@]}" "[ -f $REMOTE/etc/client.conf ]"; then
  "${SSH[@]}" "cat > $REMOTE/etc/client.conf" < kindle/etc/client.conf
  echo "   installed etc/client.conf: set SERVER_URL in it (or deploy with SERVER_URL=... set)"
fi
if [ -n "${SERVER_URL:-}" ]; then
  "${SSH[@]}" "sed -i 's#^SERVER_URL=.*#SERVER_URL=\"$SERVER_URL\"#' $REMOTE/etc/client.conf"
fi

if "${SSH[@]}" "[ -d /mnt/us/extensions ]"; then
  echo "== installing KUAL menu (extensions/kindle-dashboard)"
  tar -C kindle/extensions -cf - kindle-dashboard | "${SSH[@]}" "tar -C /mnt/us/extensions -xf -"
fi

echo "== installing Library scriptlets"
# "Dashboard - Start" was replaced by "Dashboard - Portrait" / "Dashboard - Landscape" (client 1.3.0)
"${SSH[@]}" "rm -rf '/mnt/us/documents/Dashboard - Start.sh' '/mnt/us/documents/Dashboard - Start.sh.sdr' '/mnt/us/documents/Dashboard - Start.sdr'"
tar -C kindle/documents -cf - . | "${SSH[@]}" "tar -C /mnt/us/documents -xf - && ls -1 /mnt/us/documents | grep '^Dashboard'"

echo "== verifying"
"${SSH[@]}" "for f in $REMOTE/bin/*.sh $REMOTE/bin/dashctl; do sh -n \$f || exit 1; done; cat $REMOTE/VERSION; sh $REMOTE/bin/dashctl doctor" || true
if "${SSH[@]}" "sh $REMOTE/bin/dashctl status | grep -q 'dashboard: running'"; then
  "${SSH[@]}" "sh $REMOTE/bin/dashctl reload"
else
  echo "done. Start with:  ssh $KINDLE sh $REMOTE/bin/dashctl start   (or KUAL / Library)"
fi
