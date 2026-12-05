---
name: Device report
about: Tell us whether the dashboard works on your e-reader (works or not; both help)
title: "Device report: <MODEL>, firmware <VERSION>"
labels: device-report
---

**Device and firmware** (e.g. Kindle Paperwhite 3, 5.16.2.1.1 / Kobo Clara HD, 4.38):

**Jailbreak / tools** (e.g. WinterBreak + KUAL + MRPI, KMC; or NickelMenu + KFMon):

**`dashctl doctor` output** (KUAL → Dashboard → Check this device; or over SSH):
Remove anything you consider private first. The output contains no serial number or IP addresses except the server's.
```
paste here
```

**What happened?** Tick what you tried:
- [ ] Start: the dashboard appears
- [ ] The image fills the screen correctly (no offset, cut-off or stretched parts)
- [ ] Partial updates look clean; full refreshes every ~30 minutes clear ghosting
- [ ] Tap (or button) exits, and the normal UI comes back. How long did it take?
- [ ] The power button / sleep cover pauses it, and waking redraws
- [ ] `dashctl stop` / KUAL → Stop restores the UI
- [ ] Start on boot (if you tried it)

**Log** (`dashctl logs 80`, if something went wrong):
```
paste here
```

**Photo of the screen** (optional, very helpful):
