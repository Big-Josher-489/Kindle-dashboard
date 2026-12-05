"""Packaging of the e-reader client (kindle/ directory) for over-the-LAN updates."""

from __future__ import annotations

import io
import tarfile

from .config import PROJECT_ROOT

CLIENT_DIR = PROJECT_ROOT / "kindle"
# What `dashctl update` replaces. etc/client.conf (the device's settings) and etc/device.conf
# (detected by `dashctl doctor`) are never shipped; the stock config travels as client.conf.default.
INCLUDE = ("bin", "share", "VERSION")


def version() -> str:
    return (CLIENT_DIR / "VERSION").read_text(encoding="utf-8")


def tarball() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in INCLUDE:
            p = CLIENT_DIR / name
            if p.exists():
                tar.add(p, arcname=name, filter=_norm)
        tar.add(CLIENT_DIR / "etc" / "client.conf", arcname="etc/client.conf.default", filter=_norm)
    return buf.getvalue()


def _norm(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
    if "__pycache__" in ti.name:
        return None
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = "root"
    ti.mtime = 0
    if ti.isfile():
        ti.mode = 0o755 if ti.name.startswith("bin/") else 0o644
    return ti


# ---------------------------------------------------------------------------- USB packages
PLATFORMS = ("kindle", "kobo")
_INSTALL_ROOT = {"kindle": "kindle-dashboard", "kobo": ".adds/kindle-dashboard"}

INSTALL_TXT = {
    "kindle": """Kindle dashboard - USB install
==============================
Needs: a jailbroken Kindle with KUAL (or KMC Library scriptlets) and FBInk installed.

1. Connect the Kindle by USB and copy EVERYTHING in this zip to the Kindle drive's top level
   (it creates kindle-dashboard/, extensions/kindle-dashboard/ and two files in documents/).
2. Eject. Open KUAL > Dashboard > "Check this device (doctor)". Fix anything it lists.
3. KUAL > Dashboard > "Start dashboard (portrait)" or "(landscape)", or the Library items
   "Dashboard - Portrait" / "Dashboard - Landscape". For landscape, turn the Kindle to the left
   (counter-clockwise); if it shows upside down, set landscape_turn = "right" on the server.
   Tap the screen to exit (models without touch: press a page-turn button).

Server: {server_url}
Change it later in kindle-dashboard/etc/client.conf (USB) if the server's address changes.
""",
    "kobo": """Kobo dashboard - USB install (EXPERIMENTAL, untested)
======================================================
Needs: NickelMenu, and an FBInk binary (KFMon/KOReader ship one; otherwise copy one to
.adds/kindle-dashboard/bin/fbink).

1. Connect the Kobo by USB and copy the .adds folder from this zip to the Kobo drive's top level.
2. Eject. Main menu > "Dashboard - Doctor"; then "Dashboard - Portrait" or "Dashboard - Landscape".
   Tap to exit.
Please report whether it works (see the project's README).

Server: {server_url}
""",
}


def package_zip(platform: str, server_url: str) -> bytes:
    """Zip for copying onto the device over USB, with SERVER_URL filled in."""
    import re
    import zipfile

    if platform not in PLATFORMS:
        raise ValueError(f"platform must be one of {PLATFORMS}")
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-\[\]:]+/dashboard\.png", server_url):
        raise ValueError("server_url must look like http://<host>:<port>/dashboard.png")
    root = _INSTALL_ROOT[platform]
    conf = (CLIENT_DIR / "etc" / "client.conf").read_text(encoding="utf-8")
    conf = re.sub(r'^SERVER_URL=.*$', f'SERVER_URL="{server_url}"', conf, count=1, flags=re.M)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        def add_tree(src, dest):
            for p in sorted(src.rglob("*")):
                if p.is_file() and "__pycache__" not in p.parts:
                    z.write(p, f"{dest}/{p.relative_to(src).as_posix()}")
        add_tree(CLIENT_DIR / "bin", f"{root}/bin")
        add_tree(CLIENT_DIR / "share", f"{root}/share")
        z.write(CLIENT_DIR / "VERSION", f"{root}/VERSION")
        z.writestr(f"{root}/etc/client.conf", conf)
        z.writestr(f"{root}/etc/client.conf.default", (CLIENT_DIR / "etc" / "client.conf").read_text(encoding="utf-8"))
        if platform == "kindle":
            add_tree(CLIENT_DIR / "extensions", "extensions")
            add_tree(CLIENT_DIR / "documents", "documents")
        else:
            add_tree(CLIENT_DIR / "kobo" / "nm", ".adds/nm")
        z.writestr("INSTALL.txt", INSTALL_TXT[platform].format(server_url=server_url))
    return buf.getvalue()


def lan_ip() -> str | None:
    """This machine's LAN address (no packet is sent)."""
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))   # TEST-NET-1: routing lookup only
        ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None
    finally:
        s.close()
