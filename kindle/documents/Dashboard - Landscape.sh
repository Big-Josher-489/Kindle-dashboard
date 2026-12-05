#!/bin/sh
# Name: Dashboard - Landscape
# Author: kindle-dashboard
# Icon: data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAGAAAABgCAAAAADH8yjkAAAB+0lEQVR42u2Yu0sjURTGvzu+iYUgOruiRhsfjeBrd/0HFMRCrQW7YC8ICiKYQrC1slRrFSxEbEXB3WJtozaCIKhghAgSwc9ikjsDok4ycwMm51Yf4eb85rzmDEcRZo8FAQhAAAIQgAAKACh3pQrTrh6UiibMexAZgDIRHbo5MGLfsWo8yYraAYb+9KDXA8JIFVlZmn/7SvkmqCLr5HyyWGIvuzzr8IsYFtPASU2oH0B6oblmcD/7215vdfsqvSKPWNL533WPZdlkDCNzP8tOyPQteWi1zP/BskeQJEA/J2NdA7bqD2ybTxV95CmmydHy/+xXCT5Hq5OuCAD4d0XbZmrrmLzFJBlrvLzBb5Kz2NbCA/g8KC5Al+kAACAyBWADQ8D6Oo7QBaAT5w1ZEU4V/V1sm3HSjjoAdUhpEUqjnY+V7dQCL8mGCB4BPCKiRS6N9pEH18PJ7V4A401nHUgASKBDiyBlStK2yftutUmSjDVess+64HNb1YMrAlSRA0j/Qnc8Hl9z7hxY0YUhLHlEYMCd41Y0c2m3p7J15dUrcgYo5j6T/d3NWJWJJhPtu+VABQh5kXw68gsApdFKsg8or4q8+0D5LDGZaN9lHrCU+8BdSIU8DNS7hZQK3772wNBSECxckmnMgYJtfkNHvN9dy8evAAQgAAEIwOR5A9L4y3GehGmPAAAAAElFTkSuQmCC
# DontUseFBInk
#
# Starts the LAN e-ink dashboard (/mnt/us/kindle-dashboard) in landscape layout. Tap the screen to exit.
# The dashboard detaches itself, takes over the screen while it runs, and restores the UI on exit.
# Hold the Kindle turned to the left (counter-clockwise); the direction is landscape_turn in the server config.toml.
/bin/sh /mnt/us/kindle-dashboard/bin/dashctl start landscape >> /tmp/kindle-dashboard-scriptlet.log 2>&1
exit 0
