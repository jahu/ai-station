"""One fixed administrator-installed Lite SDK and two sets of offline weights."""

import hashlib
import json
import os
import stat
from pathlib import Path

MANIFEST = "e94e26569791fb7f95c788755e2de8f84dc9f0922ed3a35eb28b94b38d4b6d6d"


def resolve(location, *, verify):
    root = Path(location)
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError("Configure a direct FlashHead installation")
    python = root / "env/bin/python"
    if (
        python.parent.resolve(strict=True) != python.parent
        or not python.is_file()
        or not os.access(python, os.X_OK)
    ):
        raise ValueError("Prepare the dedicated FlashHead interpreter")
    data = (Path(__file__).with_name("recipes") / "flashhead-lite-v1.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != MANIFEST:
        raise ValueError("FlashHead recipe changed")
    files = json.loads(data)
    expected = {root / name for name in files}
    dirs = {parent for file in expected for parent in file.parents if parent.is_relative_to(root)}
    for directory in sorted(dirs):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("Unsafe FlashHead directory")
        if directory != root and any(p not in expected and p not in dirs for p in directory.iterdir()):
            raise ValueError("Unexpected FlashHead file")
    obs = {
        "manifest": MANIFEST,
        "root": str(root),
        "python": [str(python.resolve()), python.stat().st_mtime_ns],
    }
    for name, (size, digest) in files.items():
        path = root / name
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o222
            or info.st_nlink != 1
            or info.st_size != size
        ):
            raise ValueError("Invalid FlashHead file")
        obs[name] = [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, size]
        if verify:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                if (
                    not os.path.samestat(info, os.fstat(f.fileno()))
                    or hashlib.file_digest(f, "sha256").hexdigest() != digest
                ):
                    raise ValueError("FlashHead verification failed")
    return root, obs
