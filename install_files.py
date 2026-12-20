import os
from pathlib import Path
import tempfile


def _atomic(path, value, mode=None):
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "staged"
        with staged.open("wb") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            staged.chmod(mode)
        os.replace(staged, path)
