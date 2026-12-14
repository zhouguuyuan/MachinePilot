"""Handle only ordinary temporary files; quarantine neither reclaims space nor proves business tasks finished."""
import contextlib
import ctypes
import errno
import fnmatch
import os
import stat
import time
from pathlib import Path

from ..config import PROTECTED_PARTS, ConfigError, native_path, validate_policy

TRASH_NAME = ".machinepilot-trash"
SECRET_SUFFIXES = {".key", ".pem", ".p12", ".pfx", ".gpg", ".sqlite", ".sqlite3", ".db"}
SECRET_NAMES = {"credentials.json", "instance.json", "id_rsa", "id_ed25519"}


def identity(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def protected(relative):
    path = Path(relative)
    return (bool((PROTECTED_PARTS | {TRASH_NAME}).intersection(path.parts))
            or any(part.startswith((".env", ".machinepilot-")) for part in path.parts)
            or path.name in SECRET_NAMES or path.suffix.lower() in SECRET_SUFFIXES
            or any(path.name.endswith(ext + tail) for ext in (".db", ".sqlite", ".sqlite3")
                   for tail in ("-wal", "-shm", "-journal")))


def matches(relative, patterns):
    return any(fnmatch.fnmatchcase(relative, pattern) or (pattern.startswith("**/") and fnmatch.fnmatchcase(relative, pattern[3:]))
               for pattern in patterns)


@contextlib.contextmanager
def directory(path):
    """Use openat from the root one level at a time; reject symlinks in every ancestor."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ConfigError("Requires an absolute path without parent traversal")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


def _rename_no_replace(source, target, source_fd, target_fd):
    # The initial Linux implementation requires renameat2; block without native no-replace semantics, never use racy exists+rename.
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise RuntimeError("System lacks renameat2; no-overwrite semantics cannot be guaranteed, so files are preserved")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(source_fd, os.fsencode(source), target_fd, os.fsencode(target), 1) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _fsync(source_fd, target_fd):
    os.fsync(source_fd)
    os.fsync(target_fd)


def _check_root(resource):
    root = native_path(resource["path"], "clean")
    validate_policy("clean", resource["policy"])
    if root.stat().st_uid != os.getuid():
        raise ConfigError("Only temporary directories owned by the current user can be cleaned")
    return root


def plan(resource):
    root = _check_root(resource)
    policy = resource["policy"]
    selected = []
    examined = 0
    selected_bytes = 0
    skipped = 0
    deadline = time.monotonic() + policy["scan_seconds"]
    cutoff = time.time() - policy["retention_days"] * 86400
    device = root.stat().st_dev
    def failed(error):
        raise error
    try:
        with directory(root) as root_fd:
            # fwalk directory descriptors prevent out-of-scope scans caused by ancestor symlink replacement.
            for base, dirs, files, fd in os.fwalk(".", topdown=True, follow_symlinks=False, dir_fd=root_fd, onerror=failed):
                prefix = Path(base)
                for name in list(dirs):
                    relative = str(prefix / name)
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if protected(relative) or matches(relative, policy["exclude"]) or stat.S_ISLNK(info.st_mode) or info.st_dev != device:
                        dirs.remove(name)
                        skipped += 1
                examined += len(dirs)
                for name in files:
                    examined += 1
                    if examined > policy["max_files"] or time.monotonic() > deadline:
                        return {"status": "incomplete", "reason": "Scan exceeds file-count or time budgets; do not execute a partial plan", "candidates": [], "examined": examined}
                    relative = str(prefix / name)
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if (protected(relative) or not matches(relative, policy["include"])
                            or matches(relative, policy["exclude"]) or not stat.S_ISREG(info.st_mode)
                            or info.st_dev != device or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mtime > cutoff):
                        skipped += 1
                        continue
                    selected_bytes += info.st_size
                    if selected_bytes > policy["max_bytes"]:
                        return {"status": "incomplete", "reason": "Candidate bytes exceed the budget; do not execute a partial plan", "candidates": [], "examined": examined}
                    selected.append({"relative_path": relative, "identity": identity(info), "bytes": info.st_size})
                if examined > policy["max_files"] or time.monotonic() > deadline:
                    return {"status": "incomplete", "reason": "Scan exceeds the budget; do not execute a partial plan", "candidates": [], "examined": examined}
    except OSError as error:
        return {"status": "blocked", "reason": f"Scan failed; preserve the entire item: {error}", "candidates": []}
    return {"status": "ready", "candidates": selected, "candidate_bytes": selected_bytes,
            "examined": examined, "skipped": skipped, "space_reclaimed_bytes": 0,
            "note": "Quarantine only ordinary temporary files without inferring task completion; same-filesystem quarantine does not reclaim space"}


def _trash_directory(root, run_id):
    with directory(root) as root_fd:
        try:
            os.mkdir(TRASH_NAME, mode=0o700, dir_fd=root_fd)
        except FileExistsError:
            pass
        trash_fd = os.open(TRASH_NAME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
        try:
            info = os.fstat(trash_fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700 or info.st_dev != os.fstat(root_fd).st_dev:
                raise ConfigError("Trash directory must belong to the current user, have mode 0700, and share the source filesystem")
            os.mkdir(run_id, mode=0o700, dir_fd=trash_fd)
        finally:
            os.close(trash_fd)
    return root / TRASH_NAME / run_id


def apply(resource, store, run_id, preview=None):
    if not resource["enabled"] or not resource["authorization"]["trash"]:
        raise ConfigError("Trash is disabled or unauthorized; explicitly authorize the resource first")
    root = _check_root(resource)
    preview = plan(resource) if preview is None else preview
    if preview["status"] != "ready":
        return preview
    if not preview["candidates"]:
        return {**preview, "status": "success", "moved": 0}
    destination = _trash_directory(root, run_id)
    errors = []
    moved = 0
    for index, candidate in enumerate(preview["candidates"]):
        relative = Path(candidate["relative_path"])
        if relative.is_absolute() or ".." in relative.parts or protected(str(relative)):
            raise ConfigError("Candidate path is outside the authorized scope")
        target = destination / str(index)
        item_id = store.trash_add(run_id, resource["id"], root, str(relative), target, candidate["identity"])
        try:
            with directory(root / relative.parent) as source_fd, directory(destination) as target_fd:
                before = os.stat(relative.name, dir_fd=source_fd, follow_symlinks=False)
                if identity(before) != candidate["identity"] or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                    raise ConfigError("Candidate changed after planning; preserved")
                if before.st_dev != os.fstat(target_fd).st_dev:
                    raise ConfigError("Source and trash are on different filesystems; copy-then-delete refused")
                _rename_no_replace(relative.name, target.name, source_fd, target_fd)
                _fsync(source_fd, target_fd)
                after = os.stat(target.name, dir_fd=target_fd, follow_symlinks=False)
                if identity(after) != candidate["identity"]:
                    # On concurrent replacement, try to return the object unchanged; if its original location is occupied, preserve the quarantined object and mark the outcome unknown.
                    try:
                        _rename_no_replace(target.name, relative.name, target_fd, source_fd)
                        _fsync(source_fd, target_fd)
                    except OSError:
                        pass
                    raise ConfigError("Object changed during the move; data was not deleted. Inspect the trash record")
                store.trash_update(item_id, "quarantined")
                moved += 1
        except (OSError, ValueError, RuntimeError) as error:
            # Pending does not mean no operation occurred before failure; preserve for reconciliation without automatic replay.
            store.trash_update(item_id, "pending", str(error))
            errors.append({"path": str(relative), "error": str(error)})
    return {"status": "partial" if errors else "success", "moved": moved, "errors": errors,
            "run_id": run_id, "space_reclaimed_bytes": 0, "recovery": "restore", "trash_path": str(destination)}


def restore(store, source_run_id):
    rows = store.trash_list(source_run_id)
    if not rows:
        raise ConfigError("No trash record exists for this run")
    restored = 0
    errors = []
    for row in rows:
        if row["status"] == "restored":
            continue
        root = Path(row["root"])
        relative = Path(row["relative_path"])
        target = Path(row["destination"])
        if (relative.is_absolute() or ".." in relative.parts or protected(str(relative))
                or target.parent != root / TRASH_NAME / source_run_id or not target.name.isdecimal()):
            raise ConfigError("Trash record contains out-of-scope paths; restore refused")
        try:
            with directory(target.parent) as trash_fd, directory(root / relative.parent) as original_fd:
                try:
                    quarantined = os.stat(target.name, dir_fd=trash_fd, follow_symlinks=False)
                except FileNotFoundError:
                    original = os.stat(relative.name, dir_fd=original_fd, follow_symlinks=False)
                    if identity(original) == row["identity"]:
                        store.trash_update(row["id"], "restored")
                        continue
                    raise ConfigError("Trash object is missing and the original does not match; manual reconciliation required")
                if identity(quarantined) != row["identity"] or not stat.S_ISREG(quarantined.st_mode):
                    raise ConfigError("Trash object changed; preserve its current state")
                store.trash_update(row["id"], "restoring")
                _rename_no_replace(target.name, relative.name, trash_fd, original_fd)
                _fsync(trash_fd, original_fd)
                restored_info = os.stat(relative.name, dir_fd=original_fd, follow_symlinks=False)
                if identity(restored_info) != row["identity"]:
                    raise ConfigError("Object changed during restore; preserve data pending reconciliation")
                store.trash_update(row["id"], "restored")
                restored += 1
        except (OSError, ValueError, RuntimeError) as error:
            errors.append({"path": str(relative), "error": str(error), "errno": getattr(error, "errno", None)})
            store.trash_update(row["id"], "pending", str(error))
    return {"status": "partial" if errors else "success", "restored": restored, "errors": errors, "source_run_id": source_run_id}
