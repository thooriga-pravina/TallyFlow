"""Project-wide pytest configuration.

By default the test suite must never touch a real Tally Prime:

* connections to Tally's XML ports (9000/9001/9002/9080) are refused, and
* starting or killing tally.exe is blocked,

so a developer with their real books open can run ``pytest`` safely.

Tests that need a live Tally (they post, edit and delete real vouchers in the
``Demo`` / ``Demo_new`` companies) are marked ``live_tally`` and skipped unless
you opt in - only do this against a test company:

    pytest --live-tally            (or set TALLYFLOW_LIVE_TALLY=1)
"""

from __future__ import annotations

import os as _os

# The licensed-TallyPrime check is off in tests (test_licence.py switches it on itself).
_os.environ["TALLYFLOW_ALLOW_EDU"] = "1"

import atexit
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent

# Isolate all app data (system DB, audit trail, snapshots, voucher logs) in a
# throw-away folder so tests never write into the developer's real .state/.
# This must run before any src/backend module is imported, because they
# resolve their data paths at import time.
if not os.environ.get("TALLYFLOW_DATA_DIR"):
    _TEST_DATA_DIR = tempfile.mkdtemp(prefix="tallyflow_test_data_")
    os.environ["TALLYFLOW_DATA_DIR"] = _TEST_DATA_DIR
    atexit.register(shutil.rmtree, _TEST_DATA_DIR, ignore_errors=True)
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

TALLY_PORTS = {9000, 9001, 9002, 9080}

# Test modules that drive a live Tally Prime end to end.
LIVE_TALLY_MODULES = {
    "tests/test_tally_service.py",
    "tests/test_interactive_ui_pipeline.py",
    "tests/test_bill_lookup_redirect.py",
    "tests/test_pay_form_auto_reset.py",
    "tests/test_company_excel_and_form_reset.py",
    "backend/tests/test_tally_integration.py",
    "backend/tests/test_concurrency_and_parity.py",
}

# Standalone QA scripts (not unit tests): need Playwright + a live Tally.
collect_ignore = ["tests/benchmark_caching_speed.py"]


def _live_enabled(config) -> bool:
    return bool(config.getoption("--live-tally")) or os.environ.get("TALLYFLOW_LIVE_TALLY") == "1"


def pytest_addoption(parser):
    parser.addoption("--live-tally", action="store_true", default=False,
                     help="Run tests that post real vouchers to a running Tally Prime (test company only!).")


def pytest_configure(config):
    config.addinivalue_line("markers", "live_tally: needs a running Tally Prime; writes real vouchers.")
    if not _live_enabled(config):
        collect_ignore.append("tests/test_playwright_qa.py")


def pytest_collection_modifyitems(config, items):
    if _live_enabled(config):
        return
    skip = pytest.mark.skip(reason="needs live Tally Prime (run with --live-tally against a test company)")
    for item in items:
        rel = Path(str(item.fspath)).resolve().relative_to(ROOT_DIR).as_posix()
        if rel in LIVE_TALLY_MODULES or item.get_closest_marker("live_tally"):
            item.add_marker(pytest.mark.live_tally)
            item.add_marker(skip)


class _BlockedTallyPopen(subprocess.Popen):
    """Refuses to start or kill Tally from tests (wraps the real Popen)."""

    def __init__(self, args, *a, **kw):
        text = " ".join(map(str, args)) if isinstance(args, (list, tuple)) else str(args)
        if "tally" in text.lower():
            raise RuntimeError(f"Test tried to start/stop Tally Prime ({text!r}); blocked. "
                               "Mock it, or run with --live-tally.")
        super().__init__(args, *a, **kw)


@pytest.fixture(autouse=True)
def _no_real_tally(request, monkeypatch):
    """Block real Tally access unless --live-tally is given."""
    if _live_enabled(request.config):
        yield
        return

    real_connect = socket.socket.connect
    real_create_connection = socket.create_connection

    def _target_port(address):
        return address[1] if isinstance(address, tuple) and len(address) >= 2 else None

    def guarded_connect(self, address):
        if _target_port(address) in TALLY_PORTS:
            raise ConnectionRefusedError(f"Blocked connection to Tally port {address} during tests")
        return real_connect(self, address)

    def guarded_create_connection(address, *a, **kw):
        if _target_port(address) in TALLY_PORTS:
            raise ConnectionRefusedError(f"Blocked connection to Tally port {address} during tests")
        return real_create_connection(address, *a, **kw)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "create_connection", guarded_create_connection)
    monkeypatch.setattr(subprocess, "Popen", _BlockedTallyPopen)

    # Never rewrite the real Tally config: only allow an explicit (temp) ini_path.
    import src.tally_rpa as tally_rpa
    real_sync = tally_rpa.sync_tally_ini_companies

    def guarded_sync(ini_path=None):
        if ini_path is None:
            raise RuntimeError("Test tried to edit the real tally.ini; blocked. Pass a temp ini_path or mock it.")
        return real_sync(ini_path)

    monkeypatch.setattr(tally_rpa, "sync_tally_ini_companies", guarded_sync)
    yield
