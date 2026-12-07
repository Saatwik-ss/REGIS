"""Durable boot selection. Only the host-side controller owns the store."""

from contextlib import closing, contextmanager
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import tempfile


class UpdateError(RuntimeError):
    pass


class InvalidImage(UpdateError):
    pass


def _signature_size(key):
    modulus = subprocess.run(
        ["openssl", "rsa", "-pubin", "-noout", "-modulus"],
        input=key, capture_output=True, check=True,
    ).stdout
    bits = int(modulus.removeprefix(b"Modulus="), 16).bit_length()
    if bits < 2048:
        raise UpdateError("Use an RSA public key of at least 2048 bits")
    return (bits + 7) // 8


def _sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _copy_disk(source, target):
    # Keep unused regions of large raw disks sparse on Linux.
    with open(source, "rb") as src, open(target, "xb") as dst:
        blank = bytes(1024 * 1024)
        while block := src.read(len(blank)):
            if block == blank:
                dst.seek(len(block), os.SEEK_CUR)
            else:
                dst.write(block)
        dst.truncate()
        dst.flush()
        os.fsync(dst.fileno())


class Store:
    def __init__(self, directory):
        self.path = Path(directory).resolve()
        self.database = self.path / "boot.sqlite"

    def init(self, public_key):
        key = subprocess.run(
            ["openssl", "pkey", "-pubin", "-pubout", "-in", str(public_key)],
            capture_output=True, check=True,
        ).stdout
        _signature_size(key)
        # Exclusive creation prevents accidental replacement of the trust anchor.
        self.path.mkdir(mode=0o700)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TABLE trust (public_key BLOB NOT NULL)")
            db.execute("INSERT INTO trust VALUES (?)", (key,))
            db.execute("CREATE TABLE images (id TEXT PRIMARY KEY, signature BLOB NOT NULL)")
            db.execute("""
                CREATE TABLE boot (
                    active TEXT, previous TEXT, confirmed INTEGER NOT NULL,
                    attempts INTEGER NOT NULL, token TEXT, notice TEXT,
                    home TEXT
                )
            """)
            db.execute("INSERT INTO boot (confirmed, attempts) VALUES (0, 0)")
        _sync_directory(self.path)
        _sync_directory(self.path.parent)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.database.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=EXTRA")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def status(self):
        with self._transaction() as db:
            row = dict(db.execute("SELECT * FROM boot").fetchone())
            del row["token"]
            return row

    def disk(self, image_id):
        if len(image_id) != 64 or any(c not in "0123456789abcdef" for c in image_id):
            raise UpdateError("Invalid image identifier")
        return self.path / (image_id + ".img")

    def _verify(self, db, disk, signature):
        if not disk.is_file() or disk.is_symlink() or disk.stat().st_size == 0:
            raise InvalidImage("Image missing or empty")
        key = db.execute("SELECT public_key FROM trust").fetchone()[0]
        with tempfile.TemporaryDirectory(dir=self.path) as work:
            pub = Path(work) / "key.pem"
            sig = Path(work) / "signature"
            pub.write_bytes(key)
            sig.write_bytes(signature)
            result = subprocess.run(
                ["openssl", "dgst", "-sha256", "-verify", str(pub),
                 "-signature", str(sig), str(disk)],
                capture_output=True,
            )
            if result.returncode:
                raise InvalidImage("Image signature verification failed")

    def _verify_stored(self, db, image_id):
        signature = db.execute("SELECT signature FROM images WHERE id=?", (image_id,)).fetchone()
        if signature is None or hashlib.sha256(signature[0]).hexdigest() != image_id:
            raise InvalidImage("Image signature record is missing or damaged")
        self._verify(db, self.disk(image_id), signature[0])

    def stage(self, source, signature_file):
        with self._transaction() as db:
            key = db.execute("SELECT public_key FROM trust").fetchone()[0]
            size = _signature_size(key)
            with open(signature_file, "rb") as file:
                signature = file.read(size + 1)
            # openssl dgst ignores bytes following the RSA signature.
            if len(signature) != size:
                raise InvalidImage("Incorrect detached signature length")
            image_id = hashlib.sha256(signature).hexdigest()
            state = db.execute("SELECT * FROM boot").fetchone()
            if state["active"] == image_id:
                raise UpdateError("This image is already selected")
            if state["attempts"] or (state["active"] and not state["confirmed"]):
                raise UpdateError("Finish the current trial or roll back before staging another")
            if state["active"]:
                self._verify_stored(db, state["active"])
            # A crash can leave an unreferenced file, never a partly written active image.
            with tempfile.TemporaryDirectory(dir=self.path) as work:
                incoming = Path(work) / "disk"
                _copy_disk(source, incoming)
                self._verify(db, incoming, signature)
                os.replace(incoming, self.disk(image_id))
                _sync_directory(self.path)
            db.execute("INSERT OR IGNORE INTO images VALUES (?, ?)", (image_id, signature))
            db.execute("""
                UPDATE boot SET previous=active, active=?, confirmed=0,
                    attempts=0, token=NULL, notice=NULL
            """, (image_id,))
        return image_id

    def start(self, home, *, previous=False):
        """Consume one attempt *before* handing control to the guest."""
        home = Path(home).resolve(strict=True)
        if not home.is_file() or home.is_relative_to(self.path) or home.stat().st_nlink != 1:
            raise UpdateError("Home must be a separate disk file outside the boot store")
        with self._transaction() as db:
            state = db.execute("SELECT * FROM boot").fetchone()
            if state["home"] and str(home) != state["home"]:
                raise UpdateError("The persistent home disk differs from the original boot")
            active = state["active"]
            if active is None:
                raise UpdateError("Stage a signed image before booting")

            reason = None
            if previous:
                reason = "You selected manual rollback."
            elif state["attempts"] >= 2 and state["previous"]:
                reason = "The updated system failed to start twice."
            else:
                try:
                    self._verify_stored(db, active)
                except InvalidImage:
                    if not state["previous"]:
                        raise
                    reason = "The selected image failed signature verification."
            if reason:
                active = state["previous"]
                if not active:
                    raise UpdateError("No previous working image is available")
                self._verify_stored(db, active)
                db.execute("""
                    UPDATE boot SET active=previous, previous=NULL, attempts=0,
                        confirmed=1, notice=?
                """, (reason + " REGIS started the previous verified version.",))
            token = secrets.token_hex(16)
            db.execute(
                "UPDATE boot SET attempts=attempts+1, token=?, home=?",
                (token, str(home)),
            )
            return token, self.disk(active)

    def ready(self, token):
        """Confirm only the boot session that reported both required components."""
        with self._transaction() as db:
            state = db.execute("SELECT token, notice FROM boot").fetchone()
            if not token or token != state["token"]:
                raise UpdateError("Stale boot confirmation")
            db.execute("UPDATE boot SET confirmed=1, attempts=0, token=NULL, notice=NULL")
            return state["notice"]

    def cancel(self, token):
        """Withdraw an unused boot attempt when sign-in or VM launch is cancelled."""
        with self._transaction() as db:
            db.execute("UPDATE boot SET attempts=attempts-1, token=NULL WHERE token=?", (token,))
