import os
import shutil
import stat
from pathlib import Path


def remove_tree(path: Path):
    def retry_readonly(function, target, exception_info):
        error = exception_info[1]
        if (
            not isinstance(error, PermissionError)
            or function not in (os.unlink, os.rmdir)
            or Path(target).is_symlink()
        ):
            raise error

        mode = os.stat(target, follow_symlinks=False).st_mode
        os.chmod(target, mode | stat.S_IWUSR)
        function(target)

    shutil.rmtree(path, onerror=retry_readonly)
