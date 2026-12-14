"""Controlled manifest write-back: preserve concurrent new files and retain original objects as inspectable backups."""
import os
from pathlib import Path
import stat
import tempfile

from machinepilot.config import ConfigError
from machinepilot.plugins.clean import directory, identity, _rename_no_replace, _fsync
from machinepilot.plugins.smart_organizer.engine import _mkdir


def replace_checked(root, name, text, expected, *, run_id):
    root=Path(root)
    if Path(name).name!=name or name in {'','.', '..'}:
        raise ConfigError('Write-back accepts only explicit filenames within the resource root')
    backup_dir=Path('.machinepilot-updates')/run_id
    _mkdir(root,backup_dir)
    fd,temporary=tempfile.mkstemp(dir=root,prefix='.machinepilot-candidate-')
    temporary=Path(temporary)
    try:
        with os.fdopen(fd,'w') as stream:
            stream.write(text);stream.flush();os.fsync(stream.fileno())
        with directory(root) as root_fd,directory(root/backup_dir) as backup_fd:
            if expected is not None:
                info=os.stat(name,dir_fd=root_fd,follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or identity(info)!=expected['identity']:
                    raise ConfigError('Source file changed before write-back')
                _rename_no_replace(name,name,root_fd,backup_fd)
                moved=os.stat(name,dir_fd=backup_fd,follow_symlinks=False)
                if identity(moved)!=expected['identity']:
                    try:_rename_no_replace(name,name,backup_fd,root_fd)
                    except OSError:pass
                    raise ConfigError('Source changed during the move; original object remains in recovery storage, without overwriting concurrent work')
                os.chmod(temporary,stat.S_IMODE(info.st_mode))
            try:
                _rename_no_replace(temporary.name,name,root_fd,root_fd)
            except OSError:
                if expected is not None:
                    try:_rename_no_replace(name,name,backup_fd,root_fd)
                    except OSError:pass
                raise
            _fsync(root_fd,backup_fd)
        return str(root/backup_dir/name) if expected is not None else None
    finally:
        temporary.unlink(missing_ok=True)
