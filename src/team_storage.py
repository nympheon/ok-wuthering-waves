"""Shared transaction boundary for the team loader, version library and backups."""
import os
import tempfile
from contextlib import ExitStack, contextmanager
from functools import wraps
from pathlib import Path
from threading import RLock


team_version_lock = RLock()


def team_operation(function):
    @wraps(function)
    def locked(*args, **kwargs):
        with team_version_lock:
            return function(*args, **kwargs)
    return locked


class TeamChanged(ValueError):
    """A disk edit after the editor or archive snapshot was taken."""


def file_stamp(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_mtime_ns, stat.st_size


@contextmanager
def replace_team_files(writes, *, remove=(), expected=None, folder=None):
    """Stage all bytes beside the destination, then publish under the readers' lock.

    One directory per transaction. Verification inside the context may reject
    the committed files, in which case roll back only the paths already changed.
    Local notes, unrelated members and subdirectories are never removed.
    """
    paths = [*writes, *remove]
    parent = folder or paths[0].parent
    if any(not path.is_relative_to(parent) for path in paths):
        raise ValueError("A team transaction must use a single folder")
    with team_version_lock:
        parent.mkdir(parents=True, exist_ok=True)
        with ExitStack() as cleanup:
            def stage(path, data):
                with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.okww-tmp', delete=False) as dst:
                    tmp = Path(dst.name)
                    cleanup.callback(tmp.unlink, missing_ok=True)
                    dst.write(data)
                return tmp

            undo = {}
            staged = {}
            stamps = {}
            for path in paths:
                stamps[path] = file_stamp(path)
                if expected is not None and stamps[path] != expected.get(path):
                    raise TeamChanged(f"{path.name} changed since backup")
                if stamps[path] is not None:
                    undo[path] = stage(path, path.read_bytes())
                if path in writes:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    staged[path] = stage(path, writes[path])
            applied = []
            try:
                for path in paths:
                    if file_stamp(path) != stamps[path]:
                        raise TeamChanged(f"{path.name} changed during save")
                    if path in staged:
                        os.replace(staged[path], path)
                    else:
                        path.unlink()
                    applied.append(path)
                yield
            except BaseException:
                for path in reversed(applied):
                    if path in undo:
                        os.replace(undo[path], path)
                    else:
                        path.unlink(missing_ok=True)
                raise
