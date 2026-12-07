"""Create verified offline snapshots without replacing any existing disk."""
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory

from .store import _sync_directory


def digest(file):
    file.seek(0)
    return hashlib.file_digest(file, "sha256").hexdigest()


def snapshot(source, destination):
    import fcntl
    destination.mkdir(mode=0o700, exist_ok=True)
    if destination.is_symlink() or destination.stat().st_mode & 0o077:
        raise ValueError("The backup directory must be private.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    final = destination / (stamp + "-" + secrets.token_hex(6))
    # Conflict with QEMU's byte-range locks even on direct CLI boots.
    with source.open("r+b") as src, TemporaryDirectory(dir=destination) as tmp:
        fcntl.lockf(src, fcntl.LOCK_EX | fcntl.LOCK_NB)
        folder = Path(tmp) / "snapshot"
        folder.mkdir(mode=0o700)
        image = folder / "home.img"
        subprocess.run(["cp", "--sparse=always", "--", source, image], check=True)
        image.chmod(0o600)
        expected = digest(src)
        with image.open("rb") as copy:
            os.fsync(copy.fileno())
            if digest(copy) != expected:
                raise ValueError("Home disk verification failed")
        with (folder / "SHA256SUMS").open("x") as manifest:
            manifest.write(expected + "  home.img\n")
            manifest.flush()
            os.fsync(manifest.fileno())
        _sync_directory(folder)
        folder.rename(final)
        _sync_directory(destination)
    return final


def export(folder, destination):
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = destination / (folder.name + ".tar")
    if target.exists():
        raise FileExistsError(target)
    with TemporaryDirectory(dir=destination) as tmp:
        archive = Path(tmp).resolve() / "backup.tar"
        with archive.open("xb") as out:
            subprocess.run(["tar", "--sparse", "-cf", "-", "home.img", "SHA256SUMS"],
                           cwd=folder, stdout=out, check=True)
            out.flush()
            os.fsync(out.fileno())
        subprocess.run(["tar", "--compare", "-f", archive], cwd=folder, check=True)
        archive.rename(target)
    return target


if __name__ == "__main__":
    print("Copying and verifying the home disk. This can take several minutes.", flush=True)
    try:
        folder = snapshot(Path(sys.argv[1]), Path(sys.argv[2]))
        print("Verified backup", folder, flush=True)
        if len(sys.argv) == 4:
            print("Verified archive", export(folder, Path(sys.argv[3])))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Backup failed. {error}")
