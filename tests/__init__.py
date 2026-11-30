# SPDX-License-Identifier: Unlicense
"""Host tests of the overpressure package (python -m unittest from the repository root)."""

# Tools fetched into this checkout (overpressure tools) must not stand in for the tests'
# fakes: every test sees an empty tools cache.
import atexit as _atexit
import os as _os
import shutil as _shutil
import sys as _sys
import tempfile as _tempfile
from pathlib import Path as _Path

from overpressure import tools as _tools

_tools.CACHE = _Path(_tempfile.mkdtemp(prefix="overpressure-tools-"))
_atexit.register(_shutil.rmtree, _tools.CACHE, ignore_errors=True)

# Nothing a test runs downloads: a look's fetch of the host tools fails as an offline computer's would.
from overpressure import look as _look  # noqa: E402  # after the tools cache is set


def _no_download(tool: _tools.Tool) -> object:
    msg = f"the tests download nothing ({tool.name})"
    raise OSError(msg)


_look.DEFAULT_FETCH = _no_download

# Nor does any ask Windows which of the headset's devices lack a driver: the tests' computer lists none.
from overpressure import usbaccess as _usbaccess  # noqa: E402  # beside what it stands in for

_usbaccess.LISTING = lambda _argv, _timeout: ""
# Nor has it any driver package installed: Windows' INF folder is an empty one.
_usbaccess.INF_DIR = _Path(_tempfile.mkdtemp(prefix="overpressure-inf-"))
_atexit.register(_shutil.rmtree, _usbaccess.INF_DIR, ignore_errors=True)

# Nor does any keep this computer awake: a command the tests run through the command line holds nothing.
import contextlib as _contextlib  # noqa: E402  # beside what it stands in for

from overpressure import awake as _awake  # noqa: E402  # after the tools cache is set

_awake.HOLD = lambda: _contextlib.nullcontext(enter_result=True)

# The tests read no terminal: stdin is the null device, for this process and every child a test starts. On
# Windows a child that inherits a pipe another thread has a read pending on waits for good (overpressure#41).
_null = _os.open(_os.devnull, _os.O_RDONLY)
_os.dup2(_null, 0)
_os.close(_null)
_sys.stdin = open(0, encoding="utf-8", closefd=False)  # noqa: SIM115  # the null device, for the whole run
