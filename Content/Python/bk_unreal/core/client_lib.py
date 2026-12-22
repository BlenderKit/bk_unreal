"""Blendkit-Client process integration for Unreal.

Mirrors the architecture used by the Blender add-on / Maya plugin: the plugin
never talks to blendkit.com directly for search / thumbnail / download work.
Instead it spawns a local Go process (``blendkit-client``) and talks to it over
loopback HTTP.

The client:
  * fetches search results from the Blendkit API,
  * downloads all thumbnails (rate-limited),
  * writes them into a caller-supplied ``tempdir``,
  * reports task progress through a polling ``/report`` endpoint.

This module owns:
  * launching / probing the client process,
  * port discovery,
  * the ``/blender/asset_search`` POST,
  * the ``/report`` poll,
    * a task-id → callback registry used by ``ui_native.asset_bar_native`` to deliver search
    results and thumbnail paths back to the GUI thread.
"""

from __future__ import annotations

import atexit
import concurrent.futures
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any

from . import global_vars, search
from . import prefs as _prefs_mod

log = logging.getLogger(__name__)

# ── Versions / constants ─────────────────────────────────────────────────────

DEFAULT_CLIENT_VERSION = global_vars.CLIENT_VERSION

_client_version_cache: str | None = None

# Same ordering as the Blender add-on; these are also the redirect_uri ports
# whitelisted by the OAuth app, so we cannot pick arbitrary ones.
CLIENT_PORTS: tuple[str, ...] = (
    "62485",
    "65425",
    "55428",
    "49452",
    "35452",
    "25152",
    "5152",
    "1234",
)


def get_addon_version() -> str:
    """Return the API-compatible numeric plugin version from _version."""
    from .. import _version

    return _version.get_api_version()


ADDON_VERSION = get_addon_version()
"""Numeric plugin version reported to the Go client, sourced from _version.py."""

SOFTWARE_NAME = "Unreal"

OAUTH_CLIENT_ID = "IdFRwa3SGA8eMpzhRVFMg5Ts8sPK93xBjif93x0F"

ACTIVE_POLL_SECONDS = 0.5
IDLE_POLL_SECONDS = 2.0
IDLE_AFTER_POLLS = 20
"""The report poller slows to IDLE_POLL_SECONDS after this many empty polls."""
PROXY_CHOICES = ("SYSTEM", "ENVIRONMENT", "NONE", "CUSTOM")

POLL_CONNECT_TIMEOUT = 0.20
POLL_READ_TIMEOUT = 0.50
REQUEST_TIMEOUT = 5.0
BLOCKING_DOWNLOAD_TIMEOUT = 60.0 * 60.0

# ── Module state ─────────────────────────────────────────────────────────────

# Reentrant: auth helpers reached from inside a locked section may call back
# into ensure_running().
_state_lock = threading.RLock()
_process: subprocess.Popen | None = None
_active_port: str = CLIENT_PORTS[0]
_app_id: int = os.getpid()
_port_index: int = 0
_use_inplace_client: bool = False

# Set once a client answered on ``_active_port``; lets ensure_running() skip the
# (slow) full port sweep. Cleared by the poller after repeated failures.
_client_ready: bool = False
_warm_up_started: bool = False

# task-id → callback registry, drained by the report poller.
_task_callbacks: dict[str, Callable[[dict[str, Any]], None]] = {}
_callbacks_lock = threading.Lock()

# Global thumbnail sink: (asset_base_id, image_path). Thumbnails arrive as their
# own tasks, so they are not keyed by the requesting search's task id.
_thumbnail_callback: Callable[[str, str], None] | None = None

# asset_base_id → best downloaded thumbnail path seen so far. Lets a tile that
# was created after the client already reported (and dropped) its
# thumbnail_download task still pick the image up. "full" thumbs win over "small".
_thumbnail_paths: dict[str, str] = {}
_thumbnail_paths_lock = threading.Lock()

_poller_thread: threading.Thread | None = None
_poller_stop = threading.Event()
_failed_reports: int = 0
_RESPAWN_AFTER_FAILURES: int = 10


class _PrxcRegistry:
    """Map ``assetBaseId`` -> callback for ``.prxc`` proxor-download notifications.

    Mirrors ``_thumbnail_paths``: if the client already finished the download
    before the caller registered (the client drops finished tasks after one
    ``/report`` poll), the cached path is delivered immediately on ``register()``.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cbs: dict[str, Callable[[str], None]] = {}
        self._cached: dict[str, str] = {}

    def register(self, asset_base_id: str, cb: Callable[[str], None]) -> None:
        if not asset_base_id:
            return
        with self._lock:
            path = self._cached.get(asset_base_id)
            if not (path and os.path.exists(path)):
                self._cbs[asset_base_id] = cb
                return
        try:
            cb(path)
        except Exception as exc:
            log.error("Proxor callback raised on replay for %s: %s", asset_base_id, exc)

    def unregister(self, asset_base_id: str) -> None:
        with self._lock:
            self._cbs.pop(asset_base_id, None)

    def deliver(self, asset_base_id: str, path: str) -> Callable[[str], None] | None:
        with self._lock:
            self._cached[asset_base_id] = path
            return self._cbs.pop(asset_base_id, None)

    def clear(self) -> None:
        with self._lock:
            self._cbs.clear()
            self._cached.clear()


prxc_registry = _PrxcRegistry()


# ── Path helpers ─────────────────────────────────────────────────────────────


def _addon_root() -> str:
    """Return the plugin root (the folder that holds ``Blendkit.uplugin``).

    This file lives at ``<root>/Content/Python/bk_unreal/core/client_lib.py``,
    so the root is four directories up.
    """
    here = os.path.abspath(__file__)
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(here)))))


def _binary_name() -> str:
    """Match ``decide_client_binary_name`` from the Blender add-on."""
    os_name = platform.system().lower()
    if os_name == "darwin":
        os_name = "macos"

    arch = platform.machine().lower()
    if arch == "amd64":
        arch = "x86_64"
    elif arch == "aarch64":
        arch = "arm64"

    name = f"bk_client-{os_name}-{arch}"
    if os_name == "windows":
        name += ".exe"
    return name


def _has_client_binary(root: str) -> bool:
    """True when *root* holds a ``vX.Y.Z/`` folder with a binary for this platform."""
    binary = _binary_name()
    try:
        entries = os.listdir(root)
    except OSError:
        return False
    return any(
        _parse_version(entry) is not None and os.path.isfile(os.path.join(root, entry, binary)) for entry in entries
    )


def _client_binaries_root() -> str:
    """Directory that holds the ``vX.Y.Z/`` client-binary folders.

    Packaged plugin: ``<root>/client``. Source checkout: the ``bk_client``
    submodule at ``<root>/bk_client/client``. ``BK_UNREAL_CLIENT_DIR`` overrides
    both. A candidate is only accepted if it actually contains a binary for this
    platform, so a stale/empty ``client/`` (``dev.py client`` wipes it before
    rebuilding) does not shadow the submodule copy.

    Returns:
        The chosen directory; the packaged path when nothing usable was found.
    """
    override = os.environ.get("BK_UNREAL_CLIENT_DIR", "").strip()
    if override:
        return os.path.abspath(override)

    root = _addon_root()
    packaged = os.path.join(root, "client")
    submodule = os.path.join(root, "bk_client", "client")
    for candidate in (packaged, submodule):
        if _has_client_binary(candidate):
            return candidate
    return packaged


def _parse_version(name: str) -> tuple[int, ...] | None:
    if not name.startswith("v"):
        return None
    try:
        return tuple(int(part) for part in name[1:].split("."))
    except ValueError:
        return None


def _detect_client_version() -> str:
    """Return the exact bundled client version, e.g. ``v1.11.3``."""
    global _client_version_cache
    if _client_version_cache is not None:
        return _client_version_cache

    binaries_root = _client_binaries_root()

    try:
        with open(os.path.join(binaries_root, "RESOLVED_VERSION"), encoding="utf-8") as fh:
            resolved = fh.read().strip()
        if resolved:
            _client_version_cache = resolved if resolved.startswith("v") else f"v{resolved}"
            return _client_version_cache
    except OSError:
        pass

    binary = _binary_name()
    best: tuple[tuple[int, ...], str] | None = None
    try:
        for entry in os.listdir(binaries_root):
            parsed = _parse_version(entry)
            if parsed is None:
                continue
            if not os.path.isfile(os.path.join(binaries_root, entry, binary)):
                continue
            if best is None or parsed > best[0]:
                best = (parsed, entry)
    except OSError:
        best = None

    if best is not None:
        _client_version_cache = best[1]
        return _client_version_cache

    try:
        with open(os.path.join(binaries_root, "VERSION"), encoding="utf-8") as fh:
            detected = f"v{fh.read().strip()}"
    except OSError:
        detected = DEFAULT_CLIENT_VERSION
    # Not cached: this is a guess, and a rebuild may land the real folder later.
    return detected


def _api_version() -> str:
    """Client HTTP API version prefix, e.g. ``v1.11`` (major.minor)."""
    parts = global_vars.CLIENT_VERSION.split(".")
    if len(parts) >= 3:
        return ".".join(parts[:2])
    return global_vars.CLIENT_VERSION


def _inplace_binary_path() -> str:
    return os.path.join(_client_binaries_root(), _detect_client_version(), _binary_name())


def _installed_binary_dir() -> str:
    return os.path.join(_prefs_mod.prefs.global_dir_resolved(), "client", "bin", _detect_client_version())


def _installed_binary_path() -> str:
    return os.path.join(_installed_binary_dir(), _binary_name())


def _src_is_newer(src: str, dst: str) -> bool:
    """Return ``True`` when the in-plugin binary is newer than the installed copy."""
    try:
        return os.path.getmtime(src) > os.path.getmtime(dst)
    except OSError:
        return False


def _ensure_client_binary_installed() -> str:
    """Resolve the binary to launch, copying to the user's global dir if needed."""
    global _use_inplace_client

    src = _inplace_binary_path()
    dst = _installed_binary_path()

    if not _use_inplace_client and os.path.isfile(dst) and not _src_is_newer(src, dst):
        return dst

    if not os.path.isfile(src):
        raise FileNotFoundError(f"Blendkit client binary not found at {src}. Run `python dev.py build` to build it.")

    if _use_inplace_client:
        return src

    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        if sys.platform != "win32":
            os.chmod(dst, 0o755)  # noqa: S103
        log.info("Installed Blendkit client to %s", dst)
        return dst
    except OSError as exc:
        log.warning("Could not install client to %s (%s); using in-plugin copy.", dst, exc)
        _use_inplace_client = True
        return src


def _log_path() -> str:
    log_dir = os.path.join(_prefs_mod.prefs.global_dir_resolved(), "client")
    os.makedirs(log_dir, exist_ok=True)
    return os.path.join(log_dir, "default.log")


# ── URL / HTTP helpers ───────────────────────────────────────────────────────


def get_base_url(port: str | None = None) -> str:
    return f"http://127.0.0.1:{port or _active_port}/{_api_version()}"


def get_app_id() -> int:
    return _app_id


TOKEN_HEADER = "Blendkit-Client-Token"  # noqa: S105


def token_paths(port: str | int | None) -> list[str]:
    """Files in which the Client on *port* may store its token, in the order to try.

    Mirrors ``tokenFilePaths`` in bk_client/client/access_token.go.
    """
    if sys.platform == "win32":
        data_dir = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        temp_dir = os.environ.get("TEMP")
    else:
        data_dir = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
        temp_dir = os.environ.get("TMPDIR" if sys.platform == "darwin" else "XDG_RUNTIME_DIR")
    return [os.path.join(d, "blendkit_client", "tokens", str(port)) for d in (data_dir, temp_dir) if d]


def token_headers(port: str | int | None) -> dict[str, str]:
    """Header with which the Client on *port* accepts requests.

    The token changes when the Client restarts, so it is read for each request.
    """
    for path in token_paths(port):
        try:
            with open(path, encoding="utf-8") as file:
                return {TOKEN_HEADER: file.read()}
        except OSError:
            continue
    return {}


def _http_request(
    method: str,
    url: str,
    body: dict | None = None,
    *,
    connect_timeout: float = REQUEST_TIMEOUT,
    read_timeout: float = REQUEST_TIMEOUT,
    allow_non_json: bool = False,
) -> Any:
    """Minimal JSON-in / JSON-out HTTP call. Returns parsed JSON or None."""
    data = None
    headers = {"Accept": "application/json", **token_headers(urllib.parse.urlsplit(url).port)}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    if method == "POST" and not url.endswith("/report"):
        _activity.set()
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=max(connect_timeout, read_timeout)) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        detail = raw.decode("utf-8", errors="replace").strip()
        suffix = f": {detail}" if detail else ""
        raise urllib.error.HTTPError(exc.url, exc.code, f"{exc.reason}{suffix}", exc.headers, None) from exc
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        if allow_non_json:
            return raw.decode("utf-8", errors="replace")
        raise RuntimeError(f"Non-JSON response from {url}: {raw[:500]!r}") from exc


# Set by requests that produce report tasks so the poller polls at full speed.
_activity = threading.Event()


def poll_interval(idle_polls: int) -> float:
    """Seconds to wait before the next ``/report`` poll after *idle_polls* empty polls."""
    return IDLE_POLL_SECONDS if idle_polls >= IDLE_AFTER_POLLS else ACTIVE_POLL_SECONDS


def _effective_api_key() -> str:
    """Return the OAuth access token if logged in, else the manual prefs override."""
    try:
        from . import auth
    except ImportError:
        return _prefs_mod.prefs.api_key
    return auth.get_api_key() or _prefs_mod.prefs.api_key


def _unreal_software_info() -> tuple[str, str]:
    """Return (engine_version, project_name) if running inside Unreal."""
    try:
        import unreal  # type: ignore[import-not-found]

        version = str(
            unreal.SystemLibrary.get_engine_version() if hasattr(unreal.SystemLibrary, "get_engine_version") else ""
        )
        project = str(
            unreal.SystemLibrary.get_project_name() if hasattr(unreal.SystemLibrary, "get_project_name") else ""
        )
        return version, project
    except Exception:
        return "", ""


def _minimal_report_data(api_key: str = "", *, use_auth: bool = True) -> dict[str, Any]:
    """Build the tiny payload every ``/report`` poll carries.

    Args:
        api_key: Explicit key to send; resolved from auth when empty.
        use_auth: When ``False``, never touch :mod:`bk_unreal.core.auth`. Liveness
            probes must set this - auth can call back into :func:`ensure_running`.

    Returns:
        The report request body.
    """
    if not api_key and use_auth:
        api_key = _effective_api_key()
    version, project = _unreal_software_info()
    data: dict[str, Any] = {
        "app_id": _app_id,
        "api_key": api_key,
        "addon_version": get_addon_version(),
        "platform_version": platform.platform(),
        "software": SOFTWARE_NAME,
    }
    if version:
        data["software_version"] = version
    if project:
        data["project_name"] = project
    return data


def _prefs_block() -> dict[str, Any]:
    """The ``PREFS`` block the Go client embeds in every search/download task."""
    version, project = _unreal_software_info()
    return {
        "api_key": _effective_api_key(),
        "api_key_refresh": "",
        "api_key_timeout": 0,
        "scene_id": "",
        "app_id": _app_id,
        "software": SOFTWARE_NAME,
        "software_version": version,
        "project_name": project,
        "unpack_files": False,
        "create_asset_library": False,
        "resolution": _prefs_mod.prefs.resolution,
        "project_subdir": "",
        "global_dir": "",
        "binary_path": "",
        "addon_dir": "",
        "addon_module_name": "bk_unreal",
    }


# ── Process launch ───────────────────────────────────────────────────────────


def _ping(port: str) -> bool:
    try:
        _http_request(
            "POST",
            f"http://127.0.0.1:{port}/{_api_version()}/report",
            body=_minimal_report_data(use_auth=False),
            connect_timeout=POLL_CONNECT_TIMEOUT,
            read_timeout=POLL_READ_TIMEOUT,
        )
        return True
    except Exception:
        return False


def _find_running_client() -> str | None:
    """Probe every known port in parallel and return the first that answers.

    Sequential probing costs up to ``len(CLIENT_PORTS) * POLL_READ_TIMEOUT``
    (~4 s) before concluding no client is up, which is far too long to sit on
    the caller's thread. Probing concurrently caps that at one timeout.

    Returns:
        The lowest-priority-index port that answered, or ``None``.
    """
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(CLIENT_PORTS)) as pool:
        answered = list(pool.map(_ping, CLIENT_PORTS))
    for port, ok in zip(CLIENT_PORTS, answered):
        if ok:
            return port
    return None


def _client_process_alive() -> bool:
    proc = _process
    return proc is not None and proc.poll() is None


def launch_arguments(binary: str, port: str, p: Any) -> list[str]:
    """Return the Client command line, with the same options the Blender add-on passes.

    Args:
        binary: Path of the Client executable.
        port: Port the Client listens on.
        p: Preferences object (``prefs.prefs``).

    Returns:
        The argument list for :class:`subprocess.Popen`.
    """
    proxy = str(getattr(p, "proxy_which", "") or "SYSTEM").upper()
    if proxy not in PROXY_CHOICES:
        proxy = "SYSTEM"
    args = [binary, "--port", port, "--server", global_vars.SERVER]
    try:
        global_dir = p.global_dir_resolved()
    except Exception:
        global_dir = ""
    if global_dir:
        args += ["--global_dir", global_dir]
    return [
        *args,
        "--proxy_which",
        proxy,
        "--proxy_address",
        str(getattr(p, "proxy_address", "") or "") if proxy == "CUSTOM" else "",
        "--trusted_ca_certs",
        str(getattr(p, "trusted_ca_certs", "") or ""),
        "--ssl_context",
        "ENABLED" if getattr(p, "ssl_verification", True) else "DISABLED",
        "--software",
        SOFTWARE_NAME,
        "--version",
        get_addon_version(),
        "--pid",
        str(os.getpid()),
    ]


def _spawn(port: str) -> subprocess.Popen:
    binary = _ensure_client_binary_installed()

    creation_flags = 0
    if sys.platform == "win32":
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    args = launch_arguments(binary, port, _prefs_mod.prefs)

    log_file = open(_log_path(), "ab")  # noqa: SIM115
    log.info("Spawning Blendkit client on port %s: %s", port, binary)
    return subprocess.Popen(
        args,
        stdout=log_file,
        stderr=log_file,
        creationflags=creation_flags,
        cwd=os.path.dirname(binary),
    )


def ensure_running() -> str | None:
    """Ensure a client is reachable; return the active port or ``None``.

    First reuse any running client, then reuse our own live subprocess, then
    spawn a new one, rotating through :data:`CLIENT_PORTS` on repeated failures.
    """
    global _process, _active_port, _port_index, _client_ready

    # Fast path: a client already answered, is still pingable, and the poller has not seen it die.
    if _client_ready and _ping(_active_port):
        return _active_port

    with _state_lock:
        if _client_ready and _ping(_active_port):
            return _active_port

        _client_ready = False

        running = _find_running_client()
        if running is not None:
            _active_port = running
            _client_ready = True
            _start_poller()
            return running

        if _client_process_alive() and _ping(_active_port):
            _client_ready = True
            _start_poller()
            return _active_port

        if _process is not None and not _client_process_alive():
            _process = None

        for _ in range(len(CLIENT_PORTS)):
            port = CLIENT_PORTS[_port_index % len(CLIENT_PORTS)]
            _port_index += 1
            try:
                _process = _spawn(port)
            except FileNotFoundError as exc:
                log.error("%s", exc)
                return None
            except OSError as exc:
                log.warning("Spawn on port %s failed: %s", port, exc)
                continue

            # Give it a moment to bind, then confirm.
            for _attempt in range(20):
                if _ping(port):
                    _active_port = port
                    _client_ready = True
                    _start_poller()
                    return port
                if not _client_process_alive():
                    break
                time.sleep(0.1)
            log.warning("Client did not answer on port %s; trying next.", port)

        return None


# ── Report poller ────────────────────────────────────────────────────────────


def register_task_callback(task_id: str, callback: Callable[[dict[str, Any]], None]) -> None:
    with _callbacks_lock:
        _task_callbacks[task_id] = callback


LoginCallback = Callable[[dict[str, Any], str, str], None]
"""(result_dict, status, message) - status is 'finished' or 'error'."""

ProfileCallback = Callable[[dict[str, Any], str, str], None]
"""(result_dict, status, message) - status is 'finished' or 'error'."""

_login_lock = threading.Lock()
_login_cb: LoginCallback | None = None
_profile_lock = threading.Lock()
_profile_cb: ProfileCallback | None = None


def set_login_callback(cb: LoginCallback | None) -> None:
    """Register the callback invoked when a ``login`` task is reported.

    Only one callback is active at a time - used by :mod:`bk_unreal.core.auth`.
    """
    global _login_cb
    with _login_lock:
        _login_cb = cb


def set_profile_callback(cb: ProfileCallback | None) -> None:
    """Register the callback invoked when a ``profiles/get_user_profile`` task
    is reported. Only one callback is active at a time.
    """
    global _profile_cb
    with _profile_lock:
        _profile_cb = cb


def register_thumbnail_callback(callback: Callable[[str, str], None] | None) -> None:
    """Register a global ``(asset_base_id, image_path)`` thumbnail sink.

    Thumbnails arrive as their own ``thumbnail_download`` tasks (with a task id
    distinct from the search that requested them), so they are routed here
    rather than through the per-task callback registry.
    """
    global _thumbnail_callback
    _thumbnail_callback = callback


def get_thumbnail_path(asset_base_id: str) -> str:
    """Return the best downloaded thumbnail path seen for *asset_base_id*, or ''.

    Covers the race where the client reported (and then dropped) a finished
    ``thumbnail_download`` task before the asset's tile existed to receive it.
    """
    with _thumbnail_paths_lock:
        return _thumbnail_paths.get(asset_base_id, "")


def clear_thumbnail_cache() -> None:
    """Forget cached thumbnail paths (call when starting a fresh search)."""
    with _thumbnail_paths_lock:
        _thumbnail_paths.clear()


def _apply_settings_snapshot(snapshot: dict[str, Any]) -> None:
    """Mirror shared Client settings without publishing them back."""
    shared = snapshot.get("shared") or {}
    if not isinstance(shared, dict):
        log.warning("Ignoring malformed shared Client settings")
        return
    if "server" in shared:
        server = shared["server"]
        if not isinstance(server, str):
            log.warning("Ignoring non-text server address from Client settings")
        elif server.strip().rstrip("/") != global_vars.SERVER:
            try:
                global_vars.set_server(server)
            except ValueError as exc:
                log.warning("Ignoring invalid Client server setting: %s", exc)
            else:
                log.info("Adopting server from Client: %s", global_vars.SERVER)
    if "usage_data_opt_out" in shared:
        opt_out = shared["usage_data_opt_out"]
        if not isinstance(opt_out, bool):
            log.warning("Ignoring non-boolean usage-data setting from Client")
        elif _prefs_mod.prefs.send_usage_data != (not opt_out):
            _prefs_mod.prefs.send_usage_data = not opt_out
            _prefs_mod.prefs.save()


TaskListener = Callable[[dict[str, Any]], None]
_task_listeners: dict[str, list[TaskListener]] = {}


def add_task_listener(task_type: str, cb: TaskListener) -> None:
    """Call *cb(task)* for every reported task of *task_type* (report-poll thread)."""
    listeners = _task_listeners.setdefault(task_type, [])
    if cb not in listeners:
        listeners.append(cb)


def remove_task_listener(task_type: str, cb: TaskListener) -> None:
    listeners = _task_listeners.get(task_type) or []
    if cb in listeners:
        listeners.remove(cb)


def _drain_report(report: list[dict[str, Any]]) -> None:
    with _callbacks_lock:
        callbacks = dict(_task_callbacks)
    for task in report:
        task_type = task.get("task_type", "")
        for listener in list(_task_listeners.get(task_type, ())):
            try:
                listener(task)
            except Exception as exc:
                log.error("Task listener for %s failed: %s", task_type, exc)

        if task_type == "settings":
            if task.get("status") == "finished":
                snapshot = task.get("result")
                if isinstance(snapshot, dict):
                    _apply_settings_snapshot(snapshot)
                else:
                    log.warning("Ignoring malformed Client settings snapshot")
            continue

        if task_type == "thumbnail_download":
            if task.get("status") != "finished":
                continue
            data = task.get("data") or {}
            base_id = str(data.get("assetBaseId") or "")
            path = str(data.get("image_path") or "")
            if not base_id or not path:
                continue
            is_full = data.get("thumbnail_type") == "full"
            with _thumbnail_paths_lock:
                # "full" thumbs (the larger Middle image) win; otherwise keep
                # the first path so we never blank an already-shown image.
                if is_full or base_id not in _thumbnail_paths:
                    _thumbnail_paths[base_id] = path
            cb = _thumbnail_callback
            if cb is not None:
                try:
                    cb(base_id, path)
                except Exception as exc:
                    log.error("Thumbnail callback failed for %s: %s", base_id, exc)
            continue

        if task_type == "prxc_download":
            if task.get("status") != "finished":
                continue
            data = task.get("data") or {}
            base_id = str(data.get("assetBaseId") or "")
            path = str(data.get("file_path") or "")
            if not (base_id and path):
                continue
            cb_prxc = prxc_registry.deliver(base_id, path)
            if cb_prxc is None:
                continue
            try:
                cb_prxc(path)
            except Exception as exc:
                log.error("Proxor callback raised for %s: %s", base_id, exc)
            continue

        if task_type == "login":
            with _login_lock:
                cb_login = _login_cb
            if cb_login is None:
                continue
            try:
                cb_login(task.get("result") or {}, task.get("status", ""), task.get("message", ""))
            except Exception as exc:
                log.error("Login callback raised: %s", exc)
            continue

        if task_type == "profiles/get_user_profile":
            if task.get("status") not in ("finished", "error"):
                continue
            with _profile_lock:
                cb_profile = _profile_cb
            if cb_profile is None:
                continue
            try:
                cb_profile(task.get("result") or {}, task.get("status", ""), task.get("message", ""))
            except Exception as exc:
                log.error("Profile callback raised: %s", exc)
            continue

        task_id = task.get("task_id", "")
        cb_task = callbacks.get(task_id)
        if cb_task is None:
            continue
        try:
            cb_task(task)
        except Exception as exc:
            log.error("Task callback for %s failed: %s", task_id, exc)
        if task.get("status") in ("finished", "error"):
            with _callbacks_lock:
                _task_callbacks.pop(task_id, None)


def _try_respawn() -> None:
    """Restart the client after repeated /report failures.

    Mirrors Blender's and bk_maya's ``handle_failed_reports`` recovery path.
    """
    global _process, _client_ready
    log.warning(
        "Client unresponsive after %d polls; attempting respawn.",
        _RESPAWN_AFTER_FAILURES,
    )
    _client_ready = False
    with _state_lock:
        if _process is not None:
            try:
                _process.terminate()
            except Exception:
                pass
            _process = None
    try:
        ensure_running()
    except Exception as exc:
        log.error("Respawn failed: %s", exc)


def _poll_loop() -> None:
    global _client_ready, _failed_reports

    idle_polls = 0
    while not _poller_stop.is_set():
        report = None
        try:
            report = _http_request(
                "POST",
                f"{get_base_url()}/report",
                body=_minimal_report_data(),
                connect_timeout=POLL_CONNECT_TIMEOUT,
                read_timeout=REQUEST_TIMEOUT,
            )
            _failed_reports = 0
            _client_ready = True
            if isinstance(report, list):
                _drain_report(report)
        except Exception as exc:
            _failed_reports += 1
            log.debug("Report poll failed (%d): %s", _failed_reports, exc)
            if _failed_reports >= 3:
                _client_ready = False
            if _failed_reports >= _RESPAWN_AFTER_FAILURES:
                _failed_reports = 0
                _try_respawn()
        # Poll slower while idle; any request or reported task speeds it up.
        busy = bool(report) or _activity.is_set()
        _activity.clear()
        idle_polls = 0 if busy else idle_polls + 1
        _poller_stop.wait(poll_interval(idle_polls))


def _start_poller() -> None:
    global _poller_thread
    if _poller_thread is not None and _poller_thread.is_alive():
        return
    _poller_stop.clear()
    _poller_thread = threading.Thread(target=_poll_loop, name="bk_unreal-report-poll", daemon=True)
    _poller_thread.start()


def warm_up(force: bool = False) -> None:
    """Locate/launch the client on a background thread (call at plugin start or tab open).

    Doing this eagerly means opening the asset bar or searching does not pay
    the port-discovery and process-spawn latency on user interaction.
    """
    global _warm_up_started
    with _state_lock:
        if _warm_up_started and not force and _client_ready and _ping(_active_port):
            return
        _warm_up_started = True

    def _worker() -> None:
        try:
            ensure_running()
        except Exception as exc:
            log.debug("Client warm-up failed: %s", exc)

    threading.Thread(target=_worker, name="bk_unreal-client-warmup", daemon=True).start()


# ── Search ───────────────────────────────────────────────────────────────────


def asset_search(query: dict[str, Any], tempdir: str, callback: Callable[[dict[str, Any]], None]) -> str | None:
    """POST a search to the client and route results to *callback*.

    Returns the client-assigned task id, or ``None`` if no client is available.
    """
    port = ensure_running()
    if port is None:
        log.error("No Blendkit client available for search.")
        return None

    asset_type = str(query.get("asset_type", "model"))
    page_size = int(query.get("page_size", 24))
    urlquery = search.build_search_url(query, next_url=str(query.get("next", "") or ""))

    body = {
        "PREFS": _prefs_block(),
        "addon_version": get_addon_version(),
        "platform_version": platform.platform(),
        "api_key": _effective_api_key(),
        "app_id": _app_id,
        "asset_type": asset_type,
        "blender_version": "0.0.0",  # client just echoes this back
        "get_next": False,
        "next": "",
        "page_size": page_size,
        "scene_uuid": str(uuid.uuid4()),
        "tempdir": tempdir,
        "urlquery": urlquery,
        "is_validator": False,
        "history_id": "",
    }
    log.info("asset_search: type=%s query=%r → port %s", asset_type, query.get("query", ""), port)
    try:
        resp = _http_request("POST", f"{get_base_url()}/blender/asset_search", body=body)
    except Exception as exc:
        log.error("asset_search POST failed: %s", exc)
        return None

    if not isinstance(resp, dict) or "task_id" not in resp:
        log.error("Unexpected /asset_search response: %r", resp)
        return None

    task_id = str(resp["task_id"])
    log.info("asset_search accepted, task_id=%s", task_id)
    register_task_callback(task_id, callback)
    _start_poller()
    return task_id


def asset_search_async(
    query: dict[str, Any],
    tempdir: str,
    callback: Callable[[dict[str, Any]], None],
    *,
    on_failed: Callable[[], None] | None = None,
) -> None:
    """Run :func:`asset_search` on a worker thread so the caller never blocks.

    Launching/discovering the client and the POST itself are network calls that
    must never run on the Unreal editor thread.

    Args:
        query: Search parameters, as built by :func:`bk_unreal.core.search.build_query`.
        tempdir: Directory the client writes thumbnails into.
        callback: Invoked on the report-poll thread for each task update.
        on_failed: Invoked on the worker thread when no task could be started.
    """

    def _worker() -> None:
        try:
            task_id = asset_search(query, tempdir, callback)
        except Exception as exc:
            log.error("asset_search failed: %s", exc)
            task_id = None
        if task_id is None and on_failed is not None:
            try:
                on_failed()
            except Exception:
                log.exception("asset_search failure callback raised")

    threading.Thread(target=_worker, name="bk_unreal-asset-search", daemon=True).start()


def asset_prxc_download(
    *,
    asset_base_id: str,
    download_url: str,
    file_path: str,
    scene_uuid: str = "",
) -> str:
    """Schedule a ``.prxc`` proxor download. Returns the task_id immediately.

    Completion arrives on ``/report`` as a ``prxc_download`` task whose
    ``data`` carries ``assetBaseId`` + ``file_path`` (drained in
    :func:`_drain_report` and routed through :data:`prxc_registry`).
    """
    port = ensure_running()
    if port is None:
        raise RuntimeError("No Blendkit client available for proxor download.")

    body = {
        "PREFS": _prefs_block(),
        "addon_version": get_addon_version(),
        "platform_version": platform.platform(),
        "api_key": _effective_api_key(),
        "app_id": _app_id,
        "assetBaseId": asset_base_id,
        "download_url": download_url,
        "file_path": file_path,
        "scene_uuid": scene_uuid or str(uuid.uuid4()),
    }
    resp = _http_request("POST", f"{get_base_url()}/blender/asset_prxc_download", body=body)
    if not isinstance(resp, dict) or "task_id" not in resp:
        raise RuntimeError(f"Unexpected /asset_prxc_download response: {resp!r}")
    _start_poller()
    return str(resp["task_id"])


def get_download_url(asset_data: dict[str, Any], resolution: str, *, api_key: str = "") -> dict[str, Any]:
    """Resolve a signed download URL for a Blendkit asset file.

    The client wrapper returns a dict with keys ``can_download``,
    ``download_url`` and ``filename``. This is the direct URL needed before the
    actual file is pulled into the asset cache.
    """
    port = ensure_running()
    if port is None:
        raise RuntimeError("No Blendkit client available for asset download.")

    asset_files = list(asset_data.get("files") or [])
    normalized_files = []
    for asset_file in asset_files:
        if not isinstance(asset_file, dict):
            continue
        file_type = asset_file.get("fileType") or asset_file.get("file_type") or ""
        download_url = asset_file.get("downloadUrl") or asset_file.get("download_url") or ""
        if not file_type or not download_url:
            continue
        normalized = dict(asset_file)
        normalized["fileType"] = str(file_type)
        normalized["downloadUrl"] = str(download_url)
        normalized_files.append(normalized)
    if not normalized_files:
        raise RuntimeError(
            f"Asset {asset_data.get('name') or asset_data.get('assetBaseId') or asset_data.get('id') or '?'} "
            "has no downloadable files in its search result."
        )
    resolution = str(resolution or _prefs_mod.prefs.resolution)
    resolution = {
        "512": "resolution_0_5K",
        "1024": "resolution_1K",
        "2048": "resolution_2K",
        "4096": "resolution_4K",
        "8192": "resolution_8K",
    }.get(resolution, resolution)
    effective_api_key = api_key or _effective_api_key()
    scene_uuid = str(asset_data.get("sceneUuid") or asset_data.get("scene_uuid") or uuid.uuid4())
    prefs_block = _prefs_block()
    prefs_block["api_key"] = effective_api_key
    prefs_block["scene_id"] = scene_uuid
    prefs_block["resolution"] = str(resolution or _prefs_mod.prefs.resolution)
    body = {
        "addon_version": get_addon_version(),
        "platform_version": platform.platform(),
        "app_id": _app_id,
        "resolution": str(resolution or _prefs_mod.prefs.resolution),
        "asset_data": {
            "name": str(asset_data.get("name") or ""),
            "id": str(asset_data.get("id") or asset_data.get("assetBaseId") or ""),
            "files": normalized_files,
            "resolution": str(resolution or _prefs_mod.prefs.resolution),
            "assetType": str(asset_data.get("assetType") or "model"),
        },
        "PREFS": prefs_block,
    }
    resp = _http_request("POST", f"{get_base_url()}/wrappers/get_download_url", body=body)
    if not isinstance(resp, dict):
        raise TypeError(f"Unexpected /wrappers/get_download_url response: {resp!r}")
    return resp


def blocking_file_download(file_url: str, file_path: str, *, api_key: str = "") -> bool:
    """Download *file_url* to *file_path* via the client's blocking wrapper."""
    port = ensure_running()
    if port is None:
        raise RuntimeError("No Blendkit client available for blocking download.")

    body = {
        "app_id": _app_id,
        "api_key": api_key or _effective_api_key(),
        "url": file_url,
        "filepath": file_path,
    }
    resp = _http_request(
        "POST",
        f"{get_base_url()}/wrappers/blocking_file_download",
        body=body,
        read_timeout=BLOCKING_DOWNLOAD_TIMEOUT,
        allow_non_json=True,
    )
    return resp is not None


def run_blender_script(
    *,
    script_id: str,
    blender_exe_path: str,
    blend_path: str = "",
    output_path: str = "",
    **params: Any,
) -> dict[str, Any]:
    """Launch the bundled Blender recipe via the client.

    Returns the JSON response from the client, typically including a task_id.
    """
    port = ensure_running()
    if port is None:
        raise RuntimeError("No Blendkit client available for Blender script execution.")

    recipe_params = dict(params)
    if blend_path:
        recipe_params.setdefault("blend_path", blend_path)

    body: dict[str, Any] = {
        "script_id": script_id,
        "blender_exe_path": blender_exe_path,
        "blend_path": blend_path,
        "output_path": output_path,
        "app_id": _app_id,
        "addon_version": get_addon_version(),
        "platform_version": platform.platform(),
        "software": SOFTWARE_NAME,
        "params": recipe_params,
    }
    resp = _http_request("POST", f"{get_base_url()}/run_blender_script", body=body)
    if not isinstance(resp, dict):
        raise TypeError(f"Unexpected /run_blender_script response: {resp!r}")
    return resp


# ── OAuth ─────────────────────────────────────────────────────────────────────


def send_oauth_verification_data(code_verifier: str, state: str) -> None:
    """Hand the PKCE verifier + state to the client so it can complete the
    redirect-callback exchange when the browser hits ``/consumer/exchange/``.
    """
    body = _minimal_report_data()
    body["code_verifier"] = code_verifier
    body["state"] = state
    _http_request("POST", f"{get_base_url()}/oauth2/verification_data", body=body)


def refresh_token(refresh_token_str: str, old_api_key: str = "") -> None:
    """Ask the client to refresh *refresh_token_str*. The new tokens come back
    as a ``login`` task on ``/report``.
    """
    body = _minimal_report_data(api_key=old_api_key)
    body["refresh_token"] = refresh_token_str
    _http_request("POST", f"{get_base_url()}/refresh_token", body=body)


def oauth2_logout(refresh_token_str: str, api_key: str = "") -> None:
    """Revoke tokens on the server via the client."""
    body = _minimal_report_data(api_key=api_key)
    body["refresh_token"] = refresh_token_str
    _http_request("POST", f"{get_base_url()}/oauth2/logout", body=body)


def get_user_profile(api_key: str = "") -> None:
    """Ask the client to fetch the logged-in user's profile.

    The result arrives on ``/report`` as a ``profiles/get_user_profile`` task.
    """
    body = _minimal_report_data(api_key=api_key)
    _http_request("POST", f"{get_base_url()}/profiles/get_user_profile", body=body)


def post(path: str, body: dict[str, Any] | None = None, api_key: str = "") -> None:
    """Send a request whose result, if any, arrives later as a ``/report`` task.

    Args:
        path: Client endpoint, e.g. ``/ratings/send_rating``.
        body: Fields added to the standard report data.
        api_key: Access token; resolved from auth when empty.
    """
    payload = _minimal_report_data(api_key=api_key)
    payload.update(body or {})
    _http_request("POST", f"{get_base_url()}{path}", body=payload)
    _start_poller()


def send_rating(asset_id: str, rating_type: str, rating_value: float, api_key: str = "") -> None:
    """Rate an asset version (``bookmarks`` 1/0 bookmarks it); ``ratings/send_rating`` task."""
    post(
        "/ratings/send_rating",
        {"asset_id": asset_id, "rating_type": rating_type, "rating_value": float(rating_value)},
        api_key,
    )


def get_bookmarks(api_key: str = "") -> None:
    """Fetch the account's bookmarks (``ratings/get_bookmarks`` task with search results)."""
    post("/ratings/get_bookmarks", {}, api_key)


def report_usages(report: dict[str, Any], api_key: str = "") -> None:
    """Forward a level usage report to the server, in the Blender add-on's format."""
    post("/report_usages", {"report": report}, api_key)


def unsubscribe() -> None:
    """Tell the Client this editor is going away (best effort).

    A Client shared with Blender or another editor keeps running; it only
    drops this app's tasks and stops broadcasting to it.
    """
    if not _client_ready:
        return
    try:
        _http_request(
            "POST",
            f"{get_base_url()}/addons/unsubscribe",
            body=_minimal_report_data(use_auth=False),
            connect_timeout=POLL_CONNECT_TIMEOUT,
            read_timeout=1.0,
        )
    except Exception as exc:
        log.debug("Client unsubscribe failed: %s", exc)


# ── Shutdown ─────────────────────────────────────────────────────────────────


def shutdown() -> None:
    """Leave the Client, stop the poller and terminate a client we spawned."""
    global _client_ready

    unsubscribe()
    _poller_stop.set()
    _client_ready = False
    with _state_lock:
        if _client_process_alive() and _process is not None:
            try:
                _process.terminate()
            except OSError:
                pass


atexit.register(shutdown)
