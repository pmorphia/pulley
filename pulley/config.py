"""User configuration, directories, and registry credentials.

The registry is chosen, most specific first, by a ``--registry`` option, the project's
``[registry] default`` in pulley.toml, the ``PULLEY_REGISTRY`` environment variable, the
user configuration (``pulley registry <name>``), and finally ``wednesware.org``.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import stat
from pathlib import Path

DEFAULT_REGISTRY = "wednesware.org"
DEFAULT_AUTHOR = "polymorphia"  # the author of an address that names none
LOCAL_MODULES = ".flywheel-modules"
MANIFEST = "pulley.toml"
LOCKFILE = "pulley.lock"

try:  # optional, as in Hydrogen
    import keyring  # type: ignore
except ImportError:  # pragma: no cover - depends on the environment
    keyring = None


class PulleyError(Exception):
    """An error reported to the user without a traceback."""


def config_dir() -> Path:
    if os.environ.get("PULLEY_CONFIG_DIR"):
        return Path(os.environ["PULLEY_CONFIG_DIR"])
    if platform.system() == "Windows":
        return Path(os.environ.get("APPDATA", Path.home())) / "pulley"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "pulley"


def cache_dir() -> Path:
    if os.environ.get("PULLEY_CACHE_DIR"):
        return Path(os.environ["PULLEY_CACHE_DIR"])
    if platform.system() == "Windows":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "pulley" / "cache"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "pulley"


def _config_file() -> Path:
    return config_dir() / "config.json"


def load_config() -> dict:
    try:
        return json.loads(_config_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(data: dict) -> None:
    path = _config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def default_registry(project_registry: str | None = None) -> str:
    return (
        project_registry
        or os.environ.get("PULLEY_REGISTRY")
        or load_config().get("registry")
        or DEFAULT_REGISTRY
    )


def find_flywheel() -> Path | None:
    """The flywheel executable: $PULLEY_FLYWHEEL, the configured path, or flywheel on PATH."""
    candidate = os.environ.get("PULLEY_FLYWHEEL") or load_config().get("flywheel")
    if candidate:
        path = Path(candidate).expanduser()
        return path if path.exists() else None
    found = shutil.which("flywheel")
    return Path(found).resolve() if found else None


def flywheel_root() -> Path:
    """The Flywheel installation: the directory that holds ``bin/flywheel``.

    This mirrors the compiler: ``$FLYWHEEL_HOME`` when set, otherwise the directory above
    ``bin/flywheel`` (or the executable's own directory when it is not in a ``bin`` directory).
    """
    if os.environ.get("FLYWHEEL_HOME"):
        return Path(os.environ["FLYWHEEL_HOME"])
    flywheel = find_flywheel()
    if not flywheel:
        raise PulleyError(
            "cannot find the Flywheel installation: put flywheel on PATH, set FLYWHEEL_HOME, "
            "or run `pulley config flywheel /path/to/flywheel`"
        )
    directory = flywheel.resolve().parent
    return directory.parent if directory.name == "bin" else directory


def data_dir() -> Path:
    """Where Pulley keeps what it installs for this user."""
    if os.environ.get("PULLEY_DATA_DIR"):
        return Path(os.environ["PULLEY_DATA_DIR"])
    if platform.system() == "Windows":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "pulley"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "pulley"


def user_bin_dir() -> Path:
    """Where commands installed for this user go."""
    configured = os.environ.get("PULLEY_BIN_DIR") or load_config().get("bin_dir")
    if configured:
        return Path(configured).expanduser()
    if platform.system() == "Windows":
        return data_dir() / "bin"
    return Path(os.environ.get("XDG_BIN_HOME", Path.home() / ".local" / "bin"))


def find_project(start: Path | None = None) -> Path | None:
    """The nearest directory at or above `start` that has a pulley.toml."""
    directory = (start or Path.cwd()).resolve()
    for candidate in (directory, *directory.parents):
        if (candidate / MANIFEST).is_file():
            return candidate
    return None


# Credentials -------------------------------------------------------------------------------

def _credentials_file() -> Path:
    return config_dir() / "credentials.json"


def _read_credentials() -> dict:
    try:
        return json.loads(_credentials_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_credentials(data: dict) -> None:
    path = _credentials_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Create the file owner-only from the start, so the passwords are never readable by others.
    temporary = path.with_name(path.name + ".tmp")
    if temporary.exists():
        temporary.unlink()
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(json.dumps(data, indent=2) + "\n")
    os.replace(temporary, path)


# Each registry's entry names the account logged in ("username") and the accounts remembered on
# this device ("remembered"), which log in again without a password. A password lives in the
# system keyring (one per registry and user) when it can, otherwise in the entry it belongs to.

_KEYRING_SERVICE = "pulley-distrobase"


def _save_secret(registry: str, username: str, password: str, holder: dict) -> str:
    """Stores a password for an account; returns where it went."""
    if keyring is not None:
        try:
            keyring.set_password(_KEYRING_SERVICE, f"{registry}:{username}", password)
            holder.pop("password", None)
            return "the system keyring"
        except Exception:
            pass
    holder["password"] = password
    return str(_credentials_file())


def _load_secret(registry: str, username: str, holder: dict) -> str | None:
    if holder.get("password"):
        return holder["password"]
    if keyring is not None:
        try:
            return keyring.get_password(_KEYRING_SERVICE, f"{registry}:{username}")
        except Exception:
            return None
    return None


def _drop_secret(registry: str, username: str, entry: dict) -> None:
    """Deletes an account's keyring password once neither the login nor the memory needs it."""
    if keyring is None or entry.get("username") == username or username in entry.get("remembered", {}):
        return
    try:
        keyring.delete_password(_KEYRING_SERVICE, f"{registry}:{username}")
    except Exception:
        pass


def _store_entry(data: dict, registry: str, entry: dict) -> None:
    if entry.get("username") or entry.get("remembered"):
        data[registry] = entry
    else:
        data.pop(registry, None)


def store_credentials(registry: str, username: str, password: str, remember: bool | None = None) -> str:
    """Logs in to a registry; returns where the password is.

    ``remember`` True remembers the account on this device, False forgets it, and None leaves it
    as it was (refreshing the password of an account remembered already).
    """
    data = _read_credentials()
    entry = data.get(registry, {})
    previous = entry.get("username")
    entry["username"] = username
    where = _save_secret(registry, username, password, entry)
    remembered = entry.setdefault("remembered", {})
    if remember is False:
        remembered.pop(username, None)
    elif remember or username in remembered:
        remembered[username] = {"password": password} if "password" in entry else {}
    if not remembered:
        del entry["remembered"]
    data[registry] = entry
    _write_credentials(data)
    if previous and previous != username:
        _drop_secret(registry, previous, entry)
    return where


def remembered_accounts(registry: str) -> list[str]:
    return sorted(_read_credentials().get(registry, {}).get("remembered", {}))


def all_remembered_accounts() -> list[tuple[str, str, bool]]:
    """Every account remembered on this device: (registry, user, whether it is logged in)."""
    return sorted((registry, username, entry.get("username") == username)
                  for registry, entry in _read_credentials().items()
                  for username in entry.get("remembered", {}))


def remembered_password(registry: str, username: str) -> str | None:
    """The password of an account remembered on this device, if it is."""
    holder = _read_credentials().get(registry, {}).get("remembered", {}).get(username)
    return None if holder is None else _load_secret(registry, username, holder)


def credentials(registry: str) -> tuple[str | None, str | None]:
    """Credentials for a registry: environment variables, then stored ones."""
    user = os.environ.get("PULLEY_AUTH_USER") or os.environ.get("DISTROBASE_AUTH_USER")
    password = os.environ.get("PULLEY_AUTH_PASSWORD") or os.environ.get("DISTROBASE_AUTH_PASSWORD")
    if user and password:
        return user, password
    entry = _read_credentials().get(registry, {})
    if not entry.get("username"):
        return None, None
    return entry["username"], _load_secret(registry, entry["username"], entry)


def forget_credentials(registry: str) -> bool:
    """Logs out of a registry; remembered accounts stay remembered."""
    data = _read_credentials()
    entry = data.get(registry, {})
    username = entry.pop("username", None)
    if username is None:
        return False
    entry.pop("password", None)
    _store_entry(data, registry, entry)
    _write_credentials(data)
    _drop_secret(registry, username, entry)
    return True


def _forget(data: dict, registry: str, username: str) -> None:
    """Removes a remembered account, and logs it out if it is the one logged in."""
    entry = data.get(registry, {})
    entry.get("remembered", {}).pop(username, None)
    if not entry.get("remembered"):
        entry.pop("remembered", None)
    if entry.get("username") == username:
        del entry["username"]
        entry.pop("password", None)
    _store_entry(data, registry, entry)
    _drop_secret(registry, username, entry)


def forget_account(registry: str, username: str) -> bool:
    data = _read_credentials()
    if username not in data.get(registry, {}).get("remembered", {}):
        return False
    _forget(data, registry, username)
    _write_credentials(data)
    return True


def forget_all_accounts() -> list[tuple[str, str]]:
    """Forgets every remembered account on every registry; returns the (registry, user) pairs."""
    data = _read_credentials()
    forgotten = [(registry, username) for registry, entry in data.items()
                 for username in entry.get("remembered", {})]
    for registry, username in forgotten:
        _forget(data, registry, username)
    if forgotten:
        _write_credentials(data)
    return forgotten
