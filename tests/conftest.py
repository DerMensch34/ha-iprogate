"""Test setup.

The integration package itself is normally imported by Home Assistant.  The
pure transport tests do not need Home Assistant, so expose the component as a
package without executing ``custom_components/iprogate/__init__.py``.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_PKG = types.ModuleType("iprogate")
_PKG.__path__ = [str(_ROOT / "custom_components" / "iprogate")]
sys.modules.setdefault("iprogate", _PKG)

try:
    import pytest_socket
except ImportError:
    pass
else:
    # pytest-homeassistant-custom-component unconditionally re-disables
    # sockets in its pytest_runtest_setup hook.  The Proactor event loop on
    # Windows needs an AF_INET socketpair, so neutralize that hook for this
    # fake-only suite.  No test opens a real network connection.
    pytest_socket.enable_socket()
    pytest_socket.disable_socket = lambda *args, **kwargs: None  # type: ignore[assignment]
