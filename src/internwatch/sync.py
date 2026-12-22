"""Keep the database in a Cloudflare R2 bucket, so InternWatch can run on more than one device.

The bucket holds the master copy. A command that changes the database (run, refilter, dismiss, ...) claims the
bucket's lock, downloads the newest copy unless this device already has it, works on the local file exactly as
before, then uploads a snapshot (also when the command crashed: what it wrote is real) and releases the lock. A
command that only reads (status, alerts, liveness) downloads the newest copy when this device's is older. With no R2
keys in .env none of this runs and nothing changes.

In the bucket
  lock.json      who is running a command that changes the database (device, process, command, since, token)
  latest.json    the newest snapshot: key, generation, parent, device, uploaded, sha256, size
  snapshots/<generation>-<UTC time>-<random>.tar.gz   the database plus data/lists and data/robots; the newest `keep` stay

On this device
  kv sync:base     the snapshot this copy is (it travels inside the database, so it always describes this file)
  kv sync:pending  "1" while it has changes the bucket doesn't have yet (a changing command's start until its upload)
  data/sync-device.json   this device's id and name (never uploaded)
  data/internwatch.sync.lock   one changing command at a time on this device

What keeps it safe
- latest.json only moves if it is still what this command read at its start (If-Match on its ETag), so a copy built
  on an older snapshot can never replace a newer one.
- lock.json is only ever created where none exists (If-None-Match: *). A lock this device left (its process is gone,
  or it is this very process) is taken over; another device's lock stops the command until it is released, or
  removed with `internwatch sync unlock --force`.
- When an upload fails the lock stays, so no other device starts from the older copy; this device's next command
  (or `internwatch sync push`) uploads it.
- A copy with changes not yet uploaded is never replaced by a download, except by `sync pull --discard-local` or
  `--snapshot`, which keep it as a file next to the database.
- `sync pull --snapshot <generation>` goes back by uploading a copy of that snapshot as the newest generation, so
  every device takes it (just replacing this device's copy would be undone by its next command's download).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import shutil
import socket
import sqlite3
import sys
import tarfile
import tempfile
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

import psutil
from filelock import FileLock, Timeout

from .config import PLACEHOLDER_RE, Config
from .db import iso
from .moves import kept_lists

log = logging.getLogger(__name__)

ENV = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
LOCK, LATEST, SNAPSHOTS, CHECKS = "lock.json", "latest.json", "snapshots/", "check/"
DB_NAME = "internwatch.db"  # the database's name inside a snapshot, whatever paths.db calls it here
COMPRESS = 6                # 384 MB → 85 MB in 4.5 s (Dec 22); level 1 is 102 MB in 1.5 s, slower once uploaded


class SyncError(Exception):
    """Syncing can't go on safely. The message says why and what to do."""


class Locked(SyncError):
    """Another device, or another command on this one, is changing the database."""


class Diverged(SyncError):
    """This device's copy and the bucket's have both changed since they were the same."""


class Conflict(Exception):
    """The bucket refused a conditional write: the object exists, or changed since it was read."""


# The bucket -----------------------------------------------------------------------------------------------------

class R2:
    """The bucket, through R2's S3-compatible API. Every failure but Conflict comes out as a SyncError that says
    what to check."""

    def __init__(self, account: str, key_id: str, secret: str, bucket: str):
        import boto3
        from boto3.s3.transfer import TransferConfig
        from botocore.config import Config as BotoConfig
        self.bucket = bucket
        self.s3 = boto3.client(
            "s3", endpoint_url=f"https://{account}.r2.cloudflarestorage.com", region_name="auto",
            aws_access_key_id=key_id, aws_secret_access_key=secret,
            config=BotoConfig(signature_version="s3v4", connect_timeout=20, read_timeout=120,
                              retries={"max_attempts": 5, "mode": "standard"},
                              # R2 doesn't take every checksum newer boto3 sends unasked; snapshots carry a sha256
                              request_checksum_calculation="when_required",
                              response_checksum_validation="when_required"))
        self.transfer = TransferConfig(multipart_threshold=64 << 20, multipart_chunksize=16 << 20, max_concurrency=4)

    @contextmanager
    def _errors(self):
        from botocore.exceptions import BotoCoreError, ClientError, EndpointConnectionError
        try:
            yield
        except ClientError as e:
            if e.response.get("ResponseMetadata", {}).get("HTTPStatusCode") in (409, 412):
                raise Conflict(str(e)) from e
            code = e.response.get("Error", {}).get("Code", "")
            if code in ("InvalidAccessKeyId", "SignatureDoesNotMatch", "AccessDenied", "Unauthorized", "403"):
                raise SyncError(f"R2 refused the key ({code}): check R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY in "
                                f".env, and that the token may read and write the bucket {self.bucket}") from e
            if code == "NoSuchBucket":
                raise SyncError(f"R2 has no bucket named {self.bucket} (config/settings.yaml sync.bucket)") from e
            raise SyncError(f"R2 answered {code or 'an error'}: {e}") from e
        except EndpointConnectionError as e:
            raise SyncError("can't reach R2: offline, or R2_ACCOUNT_ID in .env is wrong") from e
        except BotoCoreError as e:
            raise SyncError(f"talking to R2 failed: {e}") from e

    def get_json(self, key: str) -> tuple[dict | None, str | None]:
        """The object as JSON and its ETag; (None, None) when there is none."""
        from botocore.exceptions import ClientError
        with self._errors():
            try:
                r = self.s3.get_object(Bucket=self.bucket, Key=key)
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
                    return None, None
                raise
            return json.loads(r["Body"].read()), r["ETag"]

    def put_json(self, key: str, data: dict, *, if_match: str | None = None, if_absent: bool = False) -> str:
        cond = {"IfMatch": if_match} if if_match else {"IfNoneMatch": "*"} if if_absent else {}
        with self._errors():
            r = self.s3.put_object(Bucket=self.bucket, Key=key, Body=json.dumps(data, indent=1).encode(),
                                   ContentType="application/json", **cond)
        return r["ETag"]

    def delete(self, key: str) -> None:
        with self._errors():
            self.s3.delete_object(Bucket=self.bucket, Key=key)

    def upload(self, path: Path, key: str, sha256: str) -> None:
        with self._errors():  # the checksum travels with the object, for `sync pull --snapshot`
            self.s3.upload_file(str(path), self.bucket, key, Config=self.transfer,
                                ExtraArgs={"Metadata": {"sha256": sha256}})

    def head(self, key: str) -> dict:
        """{"size": bytes, "sha256": the checksum it was uploaded with, or None}."""
        with self._errors():
            r = self.s3.head_object(Bucket=self.bucket, Key=key)
        return {"size": r["ContentLength"], "sha256": r.get("Metadata", {}).get("sha256")}

    def download(self, key: str, path: Path) -> None:
        with self._errors():
            self.s3.download_file(self.bucket, key, str(path), Config=self.transfer)

    def keys(self, prefix: str) -> list[str]:
        with self._errors():
            pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
            return sorted(o["Key"] for page in pages for o in page.get("Contents", []))


# Syncing --------------------------------------------------------------------------------------------------------

class Sync:
    def __init__(self, cfg: Config, remote, *, keep: int = 7):
        self.db = cfg.settings.path("db")
        self.folders = {"lists": kept_lists(cfg), "robots": cfg.settings.path("robots_cache")}
        self.remote, self.keep = remote, max(1, keep)
        self.device = _device(self.db.parent / "sync-device.json")
        self._token: str | None = None    # this command's lock
        self._latest: dict | None = None  # the bucket's latest.json as this command started from it
        self._etag: str | None = None

    @classmethod
    def from_config(cls, cfg: Config) -> Sync | None:
        """None when .env has no R2 keys: the database then stays on this device only, as before."""
        vals = {k: os.environ.get(k, "").strip() for k in ENV}
        vals = {k: "" if PLACEHOLDER_RE.match(v) else v for k, v in vals.items()}
        if not any(vals.values()):
            return None
        if missing := [k for k, v in vals.items() if not v]:
            raise SyncError(f".env is missing {', '.join(missing)}: set all three R2 lines, or none of them to "
                            f"keep the database on this device only")
        bucket = str(cfg.settings.get("sync", "bucket", default="internwatch-db"))
        return cls(cfg, R2(*vals.values(), bucket), keep=int(cfg.settings.get("sync", "keep", default=7)))

    # the two kinds of command ---------------------------------------------------------------------------------
    @contextmanager
    def changing(self, command: str):
        """Around a command that changes the database: lock, newest copy, the command, upload, unlock."""
        with self._device_lock():
            self._claim(command)
            try:
                self._prepare()
            except BaseException:
                self._release_quietly()
                raise
            try:
                yield
            except BaseException as e:
                if isinstance(e, KeyboardInterrupt):
                    _say("Uploading the database before stopping (Ctrl+C again skips it; the next command uploads it)")
                self._finish(quiet=True)
                raise
            self._finish(quiet=False)

    def refresh(self) -> None:
        """Before a command that only reads: the newest copy, when this device's is older and has nothing waiting."""
        latest, _ = self.remote.get_json(LATEST)
        if latest is None:
            return
        exists, base, pending = self._local()
        if base == latest["key"]:
            return
        if pending:
            _say("This device has changes the bucket doesn't have yet, so this shows its own copy. "
                 "`internwatch sync push` uploads them.")
            return
        if exists and base is None:
            _say("This device's database was never uploaded, so this shows it, not the bucket's. "
                 "`internwatch sync status` explains.")
            return
        try:
            with self._device_lock():
                self._restore(latest)
        except Locked:
            pass  # a changing command runs here: this device's copy is the newest there is

    # sync subcommands -----------------------------------------------------------------------------------------
    def push_first(self) -> None:
        """Make this device's database the bucket's first one."""
        with self._device_lock():
            latest, _ = self.remote.get_json(LATEST)
            if latest:
                raise SyncError(f"the bucket already has a database ({_describe(latest)}): nothing was uploaded. "
                                f"Plain `internwatch sync push` uploads this device's changes, if it has any.")
            if not self.db.exists():
                raise SyncError(f"there is no database at {self.db} to upload")
            self.check(quiet=True)
            self._claim("sync push --first")
            try:
                self._latest, self._etag = None, None
                self._publish()
            finally:
                self._release()
        print(f"uploaded: {_describe(self._latest)}")

    def push(self) -> None:
        """Upload the changes a failed upload left on this device, and clear the lock it kept."""
        _, _, pending = self._local()
        if pending:
            with self.changing("sync push"):
                pass
            print(f"uploaded: {_describe(self._latest)}")
            return
        with self._device_lock():
            self._claim("sync push")
            self._release()
        print("nothing to upload: the bucket has every change this device made")

    def pull_discarding_local(self) -> None:
        """Replace this device's copy with the bucket's, keeping the old one as a file next to it."""
        with self._device_lock():
            self._claim("sync pull --discard-local")
            try:
                latest, _ = self.remote.get_json(LATEST)
                if latest is None:
                    raise SyncError("the bucket has no database yet: nothing to pull")
                kept = self._restore(latest, set_aside="discarded")
            finally:
                self._release()
        print(f"this device now has {_describe(latest)}" + (f"; its old copy is {kept}" if kept else ""))

    def pull_snapshot(self, generation: int) -> None:
        """Go back to an older snapshot. Its contents are uploaded as the newest generation, so every device takes
        it; this device's copy (with any changes not uploaded) is kept as a file next to the database."""
        with self._device_lock():
            self._claim(f"sync pull --snapshot {generation}")
            try:
                latest, etag = self.remote.get_json(LATEST)
                if latest is None:
                    raise SyncError("the bucket has no database yet: nothing to pull")
                found = [k for k in self.remote.keys(SNAPSHOTS) if _generation(k) == generation]
                if len(found) != 1:
                    raise SyncError(f"the bucket has no snapshot of generation {generation}: `internwatch sync "
                                    f"status` lists the ones it keeps" if not found else
                                    f"the bucket has {len(found)} snapshots of generation {generation} "
                                    f"({', '.join(found)}): remove the wrong one in the Cloudflare dashboard")
                key = found[0]
                kept = self._restore({"key": key, **self.remote.head(key)}, set_aside="before-snapshot")
            except BaseException:
                self._release_quietly()
                raise
            if key == latest["key"]:  # the newest already: nothing to go back to
                self._release()
                print(f"this device now has {_describe(latest)}" + (f"; its old copy is {kept}" if kept else ""))
                return
            self._latest, self._etag = latest, etag
            # the copy goes on top of the newest: it is the newest plus one change not uploaded yet (going back), so
            # if the upload fails `sync push` uploads it like any other change
            self._set_local(base=latest["key"], pending="1")
            self._finish(quiet=False)  # an upload that fails keeps the lock: `sync push` finishes it
        print(f"generation {self._latest['generation']} is now the newest, a copy of generation {generation}; every "
              f"device takes it with its next command" + (f". This device's old copy is {kept}" if kept else ""))

    def unlock(self) -> None:
        held, _ = self.remote.get_json(LOCK)
        if not held:
            print("the bucket isn't locked")
            return
        self.remote.delete(LOCK)
        print(f"removed the lock {held.get('name')} took {held.get('since')} for `{held.get('command')}`. If that "
              f"command still runs, its upload will be refused rather than overwrite anything.")

    def check(self, quiet: bool = False) -> None:
        """The key works and the bucket refuses the two writes the lock and latest.json rely on being refused."""
        key = f"{CHECKS}{uuid.uuid4().hex}.json"
        self.remote.put_json(key, {"check": iso()}, if_absent=True)
        try:
            for name, kw in (("a second create of the same file", {"if_absent": True}),
                             ("a change based on an outdated read", {"if_match": '"0000"'})):
                try:
                    self.remote.put_json(key, {"check": "again"}, **kw)
                except Conflict:
                    continue
                raise SyncError(f"the bucket accepted {name}, so its lock can't work: nothing was uploaded")
        finally:
            self.remote.delete(key)
        if not quiet:
            print(f"OK: the key reads and writes the bucket {getattr(self.remote, 'bucket', '')}, and its "
                  f"conditional writes work")

    def status(self) -> None:
        exists, base, pending = self._local()
        latest, _ = self.remote.get_json(LATEST)
        held, _ = self.remote.get_json(LOCK)
        print(f"this device: {self.device['name']} ({self.device['id'][:8]})")
        if not exists:
            print("  no database here yet: the next command downloads the bucket's")
        elif base is None:
            print("  its database was never uploaded" + (": `internwatch sync push --first` uploads it" if not latest
                  else ". The bucket has another one: `internwatch sync pull --discard-local` switches to it, "
                       "keeping this one as a file"))
        else:
            same = latest and base == latest["key"]
            print(f"  has {base.removeprefix(SNAPSHOTS)}" + (" (the newest)" if same else "")
                  + (", plus changes not uploaded yet: `internwatch sync push` uploads them" if pending else ""))
        print(f"bucket: {_describe(latest) if latest else 'no database yet'}")
        if latest:
            keys = self.remote.keys(SNAPSHOTS)
            print(f"  {len(keys)} snapshots kept (the newest {self.keep}); `internwatch sync pull --snapshot "
                  f"<generation>` goes back to one:")
            for k in reversed(keys):
                print(f"    generation {_generation(k)}, uploaded {_uploaded(k)}"
                      + ("  (the newest)" if k == latest["key"] else ""))
        print(f"lock: {_held(held) if held else 'free'}")

    # steps ----------------------------------------------------------------------------------------------------
    @contextmanager
    def _device_lock(self):
        lock = FileLock(self.db.with_suffix(".sync.lock"))
        try:
            lock.acquire(timeout=0)
        except Timeout:
            raise Locked("another InternWatch command on this device is changing the database") from None
        try:
            for leftover in self.db.parent.glob(".sync-*"):  # the work folder of a command that was killed
                shutil.rmtree(leftover, ignore_errors=True)
            yield
        finally:
            lock.release()

    def _claim(self, command: str) -> None:
        me = {"device": self.device["id"], "name": self.device["name"], "pid": os.getpid(),
              "created": psutil.Process().create_time(), "command": command, "since": iso(),
              "token": uuid.uuid4().hex}
        for _ in range(3):
            try:
                self.remote.put_json(LOCK, me, if_absent=True)
                break
            except Conflict:
                held, etag = self.remote.get_json(LOCK)
                if held is None:
                    continue  # released in between
                if not self._left_here(held):
                    raise Locked(f"{_held(held)}. If that command was killed or that device is gone, "
                                 f"`internwatch sync unlock --force` removes the lock") from None
                try:
                    self.remote.put_json(LOCK, me, if_match=etag)
                    log.warning("sync: took over the lock this device left (%s)", _held(held))
                    break
                except Conflict:
                    continue
        else:
            raise SyncError("couldn't claim the bucket's lock (it kept changing): try again")
        self._token = me["token"]

    def _left_here(self, held: dict) -> bool:
        """A lock this device left: its process is gone, or it is this very process (daemon mode's earlier loop).
        A second command on this device can't hold it meanwhile: _device_lock allows one."""
        if held.get("device") != self.device["id"]:
            return False
        if held.get("pid") == os.getpid():
            return True
        try:
            return psutil.Process(held["pid"]).create_time() != held.get("created")
        except psutil.NoSuchProcess:
            return True
        except (psutil.Error, KeyError, TypeError):
            return False  # unsure: never taken from a command that may still run

    def _release(self) -> None:
        if self._token is None:
            return
        held, _ = self.remote.get_json(LOCK)
        if held and held.get("token") == self._token:  # removed with --force meanwhile, maybe someone else's now
            self.remote.delete(LOCK)
        self._token = None

    def _release_quietly(self) -> None:
        """Release, where failing to must not hide what came before (this device's next command clears the lock)."""
        try:
            self._release()
        except Exception:  # noqa: BLE001
            log.exception("sync: releasing the lock failed")

    def _prepare(self) -> None:
        latest, etag = self.remote.get_json(LATEST)
        if latest is None:
            raise SyncError("the bucket has no database yet: run `internwatch sync push --first` on the device "
                            "that has it")
        exists, base, pending = self._local()
        # The bucket's latest is this device's own upload of this very file, which it didn't get to record (a power
        # cut between the upload and the note): the next snapshot goes on top of it.
        own = exists and latest.get("parent") == base and latest.get("device") == self.device["id"]
        if base != latest["key"] and not own:
            if exists and base is None:
                raise SyncError("this device has a database that was never uploaded, and the bucket has another one. "
                                "`internwatch sync pull --discard-local` switches to the bucket's and keeps this one "
                                "as a file")
            if pending:
                raise Diverged(
                    f"this device has changes that were never uploaded, but the bucket moved on since ({_describe(latest)}"
                    "). `internwatch sync pull --discard-local` takes the bucket's copy and keeps this one as a file "
                    "(at worst some roles are emailed again)")
            self._restore(latest)
        self._set_local(pending="1")
        self._latest, self._etag = latest, etag

    def _finish(self, quiet: bool) -> None:
        try:
            self._publish()
        except Diverged:
            self._release_quietly()
            if not quiet:
                raise
            log.exception("sync: upload refused")
            return
        except BaseException as e:
            msg = (f"uploading the database failed ({type(e).__name__}: {e}). The bucket stays locked to this device "
                   f"so no other device starts from the older copy: `internwatch sync push` uploads it")
            if not quiet:
                raise SyncError(msg) from e
            log.error("sync: %s", msg)
            _say(msg)
            return
        self._release_quietly()  # the upload is done: a lock left by a failure here is cleared by the next command

    def _publish(self) -> None:
        gen = (self._latest or {}).get("generation", 0) + 1
        # unique even when two devices upload the same generation in the same second (only one becomes latest)
        key = f"{SNAPSHOTS}{gen:06d}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:8]}.tar.gz"
        with tempfile.TemporaryDirectory(dir=self.db.parent, prefix=".sync-", ignore_cleanup_errors=True) as work:
            archive = self._pack(Path(work), key)
            size, sha = archive.stat().st_size, _sha256(archive)
            _say(f"Uploading the database ({size / 1e6:.0f} MB)...")
            t = time.monotonic()
            self.remote.upload(archive, key, sha)
            meta = {"key": key, "generation": gen, "parent": (self._latest or {}).get("key"),
                    "device": self.device["id"], "name": self.device["name"], "uploaded": iso(),
                    "sha256": sha, "size": size}
            try:
                cond = {"if_match": self._etag} if self._etag else {"if_absent": True}
                self._etag = self.remote.put_json(LATEST, meta, **cond)
            except Conflict:
                self.remote.delete(key)
                raise Diverged("another device uploaded a newer database while this command ran (was the lock "
                               "removed with --force?). Nothing was overwritten, and this device's changes are kept "
                               "here: `internwatch sync status` shows both") from None
        log.info("sync: uploaded %s (%.0f MB) in %.0fs", key, size / 1e6, time.monotonic() - t)
        self._set_local(base=key, pending="0")
        self._latest = meta
        self._prune()

    def _pack(self, work: Path, key: str) -> Path:
        """A snapshot: a consistent copy of the database (SQLite's backup, so whatever sits in the WAL file is in
        it) that names itself as `key`, with the kept lists and the robots.txt cache."""
        copy = work / DB_NAME
        with closing(sqlite3.connect(self.db, timeout=60)) as src, closing(sqlite3.connect(copy)) as dst:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")  # one self-contained file
            dst.executemany("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            [("sync:base", key), ("sync:pending", "0")])
            dst.commit()
        archive = work / "snapshot.tar.gz"
        with tarfile.open(archive, "w:gz", compresslevel=COMPRESS) as tar:
            tar.add(copy, DB_NAME)
            for name, folder in self.folders.items():
                if folder.is_dir():
                    tar.add(folder, name)
        return archive

    def _restore(self, snap: dict, set_aside: str | None = None) -> Path | None:
        """Replace this device's database (and kept lists and robots cache) with the snapshot `snap` names (its
        key, size, sha256). Nothing here changes until the download is whole and checked. set_aside: keep this
        device's database as <db>.<set_aside>-<time> instead of dropping it; returns that file."""
        kept = None
        with tempfile.TemporaryDirectory(dir=self.db.parent, prefix=".sync-", ignore_cleanup_errors=True) as work:
            work = Path(work)
            archive = work / "snapshot.tar.gz"
            _say(f"Downloading generation {_generation(snap['key'])} ({(snap.get('size') or 0) / 1e6:.0f} MB)...")
            self.remote.download(snap["key"], archive)
            if snap.get("sha256"):
                if _sha256(archive) != snap["sha256"]:
                    raise SyncError("the download doesn't match the bucket's checksum: nothing was replaced, try again")
            else:  # uploaded before snapshots carried their checksum (Dec 22): gzip's own check, over all of it
                try:
                    with gzip.open(archive) as g:
                        while g.read(1 << 20):
                            pass
                except (OSError, EOFError) as e:
                    raise SyncError(f"the snapshot {snap['key']} is damaged ({e}): nothing was replaced") from e
            out = work / "x"
            with tarfile.open(archive) as tar:
                tar.extractall(out, filter="data")
            if not (out / DB_NAME).is_file():
                raise SyncError(f"the snapshot {snap['key']} holds no database: nothing was replaced")
            if self.db.exists():
                _checkpoint(self.db)
                if set_aside:
                    kept = self.db.with_name(f"{self.db.name}.{set_aside}-{time.strftime('%Y%m%d-%H%M%S')}")
                    os.replace(self.db, kept)
            for suffix in ("-wal", "-shm"):  # an old WAL file must never meet the new database
                Path(f"{self.db}{suffix}").unlink(missing_ok=True)
            os.replace(out / DB_NAME, self.db)
            for name, folder in self.folders.items():
                if (out / name).is_dir():
                    shutil.rmtree(folder, ignore_errors=True)
                    shutil.move(out / name, folder)
        log.info("sync: downloaded %s", snap["key"])
        return kept

    def _prune(self) -> None:
        try:
            keys = self.remote.keys(SNAPSHOTS)
            for k in keys[:-self.keep]:
                if k != self._latest["key"]:
                    self.remote.delete(k)
        except SyncError:  # the snapshot is up; old ones go next time
            log.exception("sync: removing old snapshots failed")

    def _local(self) -> tuple[bool, str | None, bool]:
        """(a database exists here, the snapshot it is, it has changes not uploaded)."""
        if not self.db.exists():
            return False, None, False
        with closing(sqlite3.connect(self.db, timeout=60)) as c:
            try:
                kv = dict(c.execute("SELECT key, value FROM kv WHERE key IN ('sync:base', 'sync:pending')"))
            except sqlite3.OperationalError:  # no kv table: not an InternWatch database yet
                kv = {}
        return True, kv.get("sync:base"), kv.get("sync:pending") == "1"

    def _set_local(self, **values: str) -> None:
        with closing(sqlite3.connect(self.db, timeout=60)) as c:
            c.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            c.executemany("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          [(f"sync:{k}", v) for k, v in values.items()])
            c.commit()


@contextmanager
def session(cfg: Config, mode: str | None, command: str):
    """Around one CLI command. mode: "write" (it changes the database), "read" (it only reads it), None (it
    doesn't touch it). Does nothing when .env has no R2 keys."""
    s = Sync.from_config(cfg) if mode else None
    if s is None:
        yield
    elif mode == "read":
        s.refresh()
        yield
    else:
        with s.changing(command):
            yield


# helpers --------------------------------------------------------------------------------------------------------

def _device(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(d, dict) and d.get("id") and d.get("name"):
            return d
    except (OSError, ValueError):
        pass
    d = {"id": uuid.uuid4().hex, "name": socket.gethostname().split(".")[0] or "this device"}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(d) + "\n", encoding="utf-8")
    return d


def _checkpoint(db: Path) -> None:
    """Fold the WAL file into the database file, so the file alone holds everything."""
    with closing(sqlite3.connect(db, timeout=60)) as c:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _generation(key: str) -> int | None:
    """A snapshot's generation, from its key (snapshots/<generation>-<time>-<random>.tar.gz)."""
    try:
        return int(key.removeprefix(SNAPSHOTS).split("-")[0])
    except ValueError:
        return None


def _uploaded(key: str) -> str:
    """When a snapshot was uploaded, from its key: "2026-12-22 23:10 UTC"."""
    t = key.removeprefix(SNAPSHOTS).split("-")[1] if key.count("-") >= 2 else ""
    return f"{t[:4]}-{t[4:6]}-{t[6:8]} {t[9:11]}:{t[11:13]} UTC" if len(t) == 16 else "at an unknown time"


def _describe(latest: dict | None) -> str:
    if not latest:
        return "nothing"
    return (f"generation {latest['generation']}, uploaded by {latest.get('name')} at {latest.get('uploaded')}, "
            f"{latest.get('size', 0) / 1e6:.0f} MB")


def _held(held: dict) -> str:
    return f"{held.get('name')} has held the lock since {held.get('since')} for `{held.get('command')}`"


def _say(msg: str) -> None:
    """Progress a person at the terminal should see; the log gets it either way."""
    log.info("sync: %s", msg)
    if sys.stderr.isatty():
        print(msg, file=sys.stderr, flush=True)
