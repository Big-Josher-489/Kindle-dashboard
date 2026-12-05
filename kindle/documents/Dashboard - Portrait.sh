#!/bin/sh
# Name: Dashboard - Portrait
# Author: kindle-dashboard
# Icon: data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAGAAAABgCAAAAADH8yjkAAACIElEQVR42u2aP2gTYRjGf18M1uYUTLVgU0VDEMVFwUknsQjdFHQQLE6CShAUdxEs1MWhmyCOSsFN3ToEdRAXwSwFO1R0UeqfSmtFW/s4JKmXmi/N3SUU5f2mh/vue3+573nf9+7IOdHZkcIAq4x0kznXehi/k05tCN8M4QO46JuhKB7EiO9Z03GTG2+RW8W5CAtScTIjyrkp7+9RdIedtQoDGMAA7Qc86XMbgdenezMHbv9pTQs392zYXvy8Qvq7VIMBwNLIOgikiU109cKl5dmTkEuzb6Ze+oL5AS/Ydo1AOsXgrMacm5ReHbohPaCrpKmdXK2TMQDPj74vEUg5nknaz32pSGpRxzgn6Q49C2EZAzD7SyWC2qE8j6Xx7JCWAh5JmoZySMYBSCHAPbbMVdQHKEtSNw9D0g9oLU1fnmc0qMh52AyQ5VtIJqyDicG5K2eqOgNfAWbIhGQywOTA9NlbAOXDw2zN8Bb4NM+ukIxTB8seTO3g+KKkahYNcEHSXbI/wzKBye/yHPleOT6eHZLG6H6qN3ku18kEgIOQKxQKheu12RPQn2bvl3oZH9Bf3ctibfbH8O71fRc/rpA+QMNHxxgPXt41dsMxgAGav4i38rYp86DTHsi2yArNCs0KzQCdKzSZB1ZoBrA7mhWaefDfFJrMg3+60NRSI/07GyL+Weqixm88o8TBm+/nWmWR2nUBa/dVQkREnO8qrFVUx29Rz6JvHyyEHgAAAABJRU5ErkJggg==
# DontUseFBInk
#
# Starts the LAN e-ink dashboard (/mnt/us/kindle-dashboard) in portrait layout. Tap the screen to exit.
# The dashboard detaches itself, takes over the screen while it runs, and restores the UI on exit.
# The usual upright layout.
/bin/sh /mnt/us/kindle-dashboard/bin/dashctl start portrait >> /tmp/kindle-dashboard-scriptlet.log 2>&1
exit 0
