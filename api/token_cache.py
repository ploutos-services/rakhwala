"""The file that keeps a rotating token: read whole, and written so that a process that dies on the way leaves the token that was there."""
import json
import os


def read(path: str, vendor: str, error: type[Exception]) -> dict:
    """What the file holds, {} where there is none; `error` where it is not to be read."""
    try:
        with open(path) as fh:
            return json.load(fh)
    except FileNotFoundError:   # no cache yet
        return {}
    except (ValueError, OSError) as e:
        raise error(f"the {vendor} token cache at {path} is unreadable: {e}") from e


def write(path: str, value: dict) -> None:
    """Written to a temporary file in the same folder and renamed; an OSError where it is not."""
    tmp = f"{path}.new"
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    # 0600 AT CREATION, not after the rename: between replace and chmod
    # the live token sat at the umask's mercy — and the manifest promises the cache is
    # written 0600 through a rename. os.open carries the mode into creation itself.
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
        json.dump(value, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
