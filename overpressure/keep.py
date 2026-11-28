# SPDX-License-Identifier: Unlicense
"""A secret the owner asked overpressure to keep for later (the Wi-Fi password), protected for this user.

On Windows it is encrypted with the user's own key (DPAPI's CryptProtectData): only this user on this computer
can read it back, and a copied settings file is of no use elsewhere. On Linux and macOS the value is only encoded,
and the owner's settings file that holds it is made readable by its owner alone (0600, protect_file). Either way it
never goes into a log, the records, a command line or an event: the app's server hands it to the install engine on
its standard input only.
"""

from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

#: How a kept value says what protects it.
DPAPI, ENCODED = "dpapi:", "b64:"
#: CryptProtectData's flag: never show a prompt.
UI_FORBIDDEN = 0x1


class _Blob(ctypes.Structure):
    _fields_ = (("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char)))


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    """Return @p data protected (or unprotected) with this Windows user's key."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        msg = "DPAPI exists on Windows only"
        raise OSError(msg)
    source = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    result = _Blob()
    call = windll.crypt32.CryptProtectData if protect else windll.crypt32.CryptUnprotectData
    if not call(ctypes.byref(source), None, None, None, None, UI_FORBIDDEN, ctypes.byref(result)):
        msg = f"Windows could not {'protect' if protect else 'read'} the kept secret"
        raise OSError(msg)
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        windll.kernel32.LocalFree(result.data)


def seal(text: str, platform: str = sys.platform) -> str:
    """Return @p text as it is kept: encrypted for this user on Windows, encoded elsewhere; "" stays ""."""
    if not text:
        return ""
    raw = text.encode("utf-8")
    if platform == "win32":
        return DPAPI + base64.b64encode(_dpapi(raw, protect=True)).decode("ascii")
    return ENCODED + base64.b64encode(raw).decode("ascii")


def unseal(value: str) -> str:
    """Return the text seal() kept as @p value; "" for nothing kept. A value it cannot read raises ValueError."""
    if not value:
        return ""
    try:
        if value.startswith(DPAPI):
            return _dpapi(base64.b64decode(value[len(DPAPI) :]), protect=False).decode("utf-8")
        if value.startswith(ENCODED):
            return base64.b64decode(value[len(ENCODED) :]).decode("utf-8")
    except (OSError, ValueError) as exc:
        msg = f"the kept secret cannot be read here: {exc}"
        raise ValueError(msg) from exc
    msg = "the kept secret is of an unknown kind"
    raise ValueError(msg)


def protect_file(path: Path, platform: str = sys.platform) -> None:
    """Make @p path readable and writable by its owner alone, where the system has such modes (not Windows)."""
    if platform != "win32" and path.exists():
        path.chmod(0o600)
