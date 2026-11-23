"""
Shared test bootstrap.

MoviePilot reads its configuration directory the moment ``app.core.config`` is
imported, and opens its SQLite database the moment ``app.db`` is imported. Every
test therefore needs the environment prepared before the first ``import app``.
pytest imports this file before it collects any test module, which is the only
hook that runs early enough.

What this file does, in order:

1. Points CONFIG_DIR at a fresh temporary directory, so no test touches the
   developer's real ``config/`` directory or ``user.db``.
2. Provides a stand-in for ``app.helper.sites``. That module is closed source,
   is downloaded by the application at startup, and is not in the repository.
   Several application modules import it at module level, so without a
   stand-in ``import app.monitor`` fails with ModuleNotFoundError.
3. Blocks outbound network connections for the whole session. Any remote
   service a test forgets to mock fails loudly instead of reaching the internet.
4. Registers the AppMap SQLAlchemy listener when recording, so SQL statements
   appear in the recordings (the Python agent does not do this for bare
   SQLAlchemy on its own).
5. Creates the database tables.
"""
import os
import socket
import sys
import tempfile
import types

import pytest

# 1. Configuration directory ---------------------------------------------------
_CONFIG_DIR = tempfile.mkdtemp(prefix="moviepilot-test-")
os.environ.setdefault("CONFIG_DIR", _CONFIG_DIR)
# No resource pack downloads, no plugin market, no reload watcher.
os.environ.setdefault("AUTO_UPDATE_RESOURCE", "false")
os.environ.setdefault("PLUGIN_AUTO_RELOAD", "false")
os.environ.setdefault("MOVIEPILOT_AUTO_UPDATE", "false")
os.environ.setdefault("DOH_ENABLE", "false")
os.environ.setdefault("API_TOKEN", "test-token-not-a-secret-0123456789")

# 2. Stand-in for the closed source sites helper --------------------------------
try:
    import app.helper.sites  # noqa: F401
except ImportError:
    _sites = types.ModuleType("app.helper.sites")

    class SitesHelper:
        """Reports no sites and no authentication. Enough for the modules that
        import it at load time."""
        auth_level = 0
        auth_version = ""
        indexer_version = ""

        def get_indexers(self):
            return []

        def get_indexer(self, *_args, **_kwargs):
            return None

        def get_authsites(self):
            return []

        def check(self, *_args, **_kwargs):
            return False, ""

        def check_user(self, *_args, **_kwargs):
            return False, "sites helper is not available in tests"

    class SiteSpider:
        def __init__(self, *_args, **_kwargs):
            pass

        def get_torrents(self, *_args, **_kwargs):
            return []

    _sites.SitesHelper = SitesHelper
    _sites.SiteSpider = SiteSpider
    sys.modules["app.helper.sites"] = _sites


# 3. No outbound network in tests -----------------------------------------------
_real_connect = socket.socket.connect


def _guarded_connect(self, address):
    host = address[0] if isinstance(address, tuple) else address
    if host in ("127.0.0.1", "localhost", "::1"):
        return _real_connect(self, address)
    raise RuntimeError(f"outbound network blocked in tests: {address!r}")


socket.socket.connect = _guarded_connect

# 4. SQL capture while recording ------------------------------------------------
if os.environ.get("APPMAP") == "true":
    import appmap.sqlalchemy  # noqa: F401

# 5. Database tables --------------------------------------------------------------
# create_all only knows the models that have been imported. The application has
# imported every model module by the time it calls init_db (some through
# app.db.models, some through the operator modules), so import them all here.
import importlib  # noqa: E402
import pkgutil  # noqa: E402

import app.db.models  # noqa: E402

for _module in pkgutil.iter_modules(app.db.models.__path__):
    importlib.import_module(f"app.db.models.{_module.name}")

from app.db.init import init_db  # noqa: E402

init_db()


@pytest.fixture(scope="session", autouse=True)
def warm_up_singletons():
    """
    Construct the application's singletons once, before the first test.

    The first processing chain to be built loads every module under app.modules
    and the plugin manager. Without this fixture that work lands inside whichever
    test happens to run first, so a test's recording would depend on run order.
    """
    from app.chain.storage import StorageChain
    from app.chain.transfer import TransferChain
    StorageChain()
    TransferChain()


@pytest.fixture(scope="session")
def config_dir():
    """The temporary configuration directory the session runs against."""
    from pathlib import Path
    return Path(os.environ["CONFIG_DIR"])


# Fixtures shared by the monitor and transfer tests -----------------------------

@pytest.fixture
def media_dirs(tmp_path):
    """
    One download directory and one library directory on the local disk,
    registered as the application's only directory configuration.

    monitor_type is "downloader" so that Monitor.init() does not start a
    watchdog observer on the download directory (it skips directories that are
    not of type "monitor"), while DirectoryHelper.get_dir() still matches the
    directory as a transfer target.
    """
    from app.db.systemconfig_oper import SystemConfigOper
    from app.schemas.types import SystemConfigKey

    download = tmp_path / "downloads"
    library = tmp_path / "library"
    download.mkdir()
    library.mkdir()
    SystemConfigOper().set(SystemConfigKey.Directories, [{
        "name": "test",
        "priority": 0,
        "storage": "local",
        "download_path": str(download),
        "monitor_type": "downloader",
        "monitor_mode": "compatibility",
        "transfer_type": "copy",
        "overwrite_mode": "never",
        "library_path": str(library),
        "library_storage": "local",
        "renaming": True,
        "scraping": False,
        "notify": False,
        "library_type_folder": False,
        "library_category_folder": False,
    }])
    yield download, library
    SystemConfigOper().set(SystemConfigKey.Directories, [])


@pytest.fixture
def transfer_boundary(monkeypatch):
    """
    Observe, and optionally fail, the hand-off from the monitor to the transfer
    chain, and stop the hand-off to the background transfer queue.

    TransferChain.do_transfer runs for real (its filters and its database
    lookups are part of what the tests record). Its last step puts a task on a
    queue that a background thread drains, and that thread is where media
    recognition calls the remote metadata services. The tests replace the queue
    hand-off with a collector so nothing runs in the background and nothing
    reaches the network.

    Returns an object with:
      handled   the paths handed to do_transfer, in order
      queued    the tasks that would have gone to the background queue
      fail_on   file names whose handling fails: the transfer history lookup
                inside do_transfer raises for them, the way a database error
                would, so the failure surfaces from inside the transfer chain
    """
    from pathlib import Path

    from app.chain.transfer import TransferChain
    from app.db.transferhistory_oper import TransferHistoryOper

    class Boundary:
        handled = []
        queued = []
        fail_on = set()

    real_do_transfer = TransferChain.do_transfer
    real_get_by_src = TransferHistoryOper.get_by_src

    def observed_do_transfer(self, fileitem, *args, **kwargs):
        Boundary.handled.append(fileitem.path)
        return real_do_transfer(self, fileitem, *args, **kwargs)

    def failing_history_lookup(self, src, storage=None):
        if Path(src).name in Boundary.fail_on:
            raise RuntimeError(f"simulated database failure while handling {Path(src).name}")
        return real_get_by_src(self, src, storage=storage)

    def collect_instead_of_queue(self, task):
        Boundary.queued.append(task)

    monkeypatch.setattr(TransferChain, "do_transfer", observed_do_transfer)
    monkeypatch.setattr(TransferHistoryOper, "get_by_src", failing_history_lookup)
    monkeypatch.setattr(TransferChain, "put_to_queue", collect_instead_of_queue)
    return Boundary
