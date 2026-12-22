"""The database's copy in R2 (sync.py), against an in-memory bucket that keeps R2's conditional-write rules.

Each "device" is its own data folder with its own sync-device.json, as two computers would be."""
import json
import sqlite3
import subprocess
import sys
import uuid
from contextlib import closing
from pathlib import Path

import pytest
import yaml

from internwatch import cli, sync
from internwatch.config import Config, Secrets, Settings
from internwatch.db import DB
from internwatch.sync import LATEST, LOCK, SNAPSHOTS, Conflict, Diverged, Locked, Sync, SyncError

from conftest import REPO


class Bucket:
    """R2 as sync.R2 sees it: If-None-Match: * refuses an existing object, If-Match a changed one."""

    def __init__(self, honors_conditions: bool = True):
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.metadata: dict[str, dict] = {}
        self.honors = honors_conditions
        self.fail_uploads = False
        self.bucket = "internwatch-db"

    def get_json(self, key):
        if key not in self.objects:
            return None, None
        data, etag = self.objects[key]
        return json.loads(data), etag

    def put_json(self, key, data, *, if_match=None, if_absent=False):
        cur = self.objects.get(key)
        if self.honors and ((if_absent and cur) or (if_match and (cur is None or cur[1] != if_match))):
            raise Conflict(key)
        etag = f'"{uuid.uuid4().hex}"'
        self.objects[key] = (json.dumps(data).encode(), etag)
        return etag

    def delete(self, key):
        self.objects.pop(key, None)

    def upload(self, path, key, sha256):
        if self.fail_uploads:
            raise SyncError("can't reach R2: offline")
        self.objects[key] = (Path(path).read_bytes(), "x")
        self.metadata[key] = {"sha256": sha256}

    def head(self, key):
        return {"size": len(self.objects[key][0]), "sha256": self.metadata.get(key, {}).get("sha256")}

    def download(self, key, path):
        Path(path).write_bytes(self.objects[key][0])

    def keys(self, prefix):
        return sorted(k for k in self.objects if k.startswith(prefix))


@pytest.fixture
def bucket():
    return Bucket()


@pytest.fixture
def device(tmp_path, rules, bucket):
    """device("mac") → a Sync for a device whose data folder is tmp_path/mac."""
    def _make(name: str, keep: int = 14, remote=None) -> Sync:
        root = tmp_path / name
        raw = yaml.safe_load((REPO / "config" / "settings.yaml").read_text(encoding="utf-8"))
        raw["paths"] = {k: str(root / "data" / Path(v).name) for k, v in raw["paths"].items()}
        cfg = Config(Settings(raw, root), [], rules, Secrets(), root)
        ident = root / "data" / "sync-device.json"
        if not ident.exists():  # named after the device, not this computer
            ident.parent.mkdir(parents=True)
            ident.write_text(json.dumps({"id": uuid.uuid4().hex, "name": name}), encoding="utf-8")
        return Sync(cfg, remote or bucket, keep=keep)
    return _make


def write(s: Sync, key: str, value: str) -> None:
    db = DB(s.db)
    db.set(key, value)
    db.close()


def read(s: Sync, key: str) -> str | None:
    db = DB(s.db)
    try:
        return db.get(key)
    finally:
        db.close()


def latest(bucket) -> dict:
    return bucket.get_json(LATEST)[0]


def mac_with_history(device) -> Sync:
    """The Mac: the only database there is, uploaded once with push --first."""
    mac = device("mac")
    write(mac, "emailed", "role-1")
    mac.folders["lists"].mkdir(parents=True)
    (mac.folders["lists"] / "simplify.txt").write_text("a list\n", encoding="utf-8")
    mac.push_first()
    return mac


def dead_pid() -> tuple[int, float]:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    import psutil
    created = psutil.Process(proc.pid).create_time()
    proc.kill()
    proc.wait()
    return proc.pid, created


# Keys --------------------------------------------------------------------------------------------------------------

def test_no_keys_means_no_sync_and_commands_run_as_before(monkeypatch, make_cfg):
    for k in sync.ENV:
        monkeypatch.delenv(k, raising=False)
    cfg = make_cfg([])
    assert Sync.from_config(cfg) is None
    monkeypatch.setenv("R2_ACCOUNT_ID", "<YOUR ACCOUNT ID>")  # the template's placeholders count as unset
    assert Sync.from_config(cfg) is None
    ran = []
    with sync.session(cfg, "write", "run"):
        ran.append(1)
    assert ran == [1]


def test_some_keys_but_not_all_is_an_error(monkeypatch, make_cfg):
    for k in sync.ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("R2_ACCOUNT_ID", "abc")
    with pytest.raises(SyncError, match="R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY"):
        Sync.from_config(make_cfg([]))


def test_each_command_says_how_it_uses_the_database():
    p = cli.build_parser()
    modes = {cmd: p.parse_args(args).sync for cmd, args in {
        "run": ["run"], "refilter": ["refilter", "--notify"], "dismiss": ["dismiss", "1"], "reseed": ["reseed", "x"],
        "report": ["report"], "digest": ["digest"], "alert-test": ["alert-test"],
        "status": ["status"], "alerts": ["alerts"], "liveness": ["liveness"],
        "check": ["check", "x"], "test-filters": ["test-filters", "x"], "coverage": ["coverage"],
        "sync": ["sync", "status"], "daemon": ["daemon"]}.items()}
    assert {c for c, m in modes.items() if m == "write"} == {"run", "refilter", "dismiss", "reseed", "report",
                                                            "digest", "alert-test"}
    assert {c for c, m in modes.items() if m == "read"} == {"status", "alerts", "liveness"}
    # daemon syncs around each of its runs itself; sync manages the bucket itself


# The first upload --------------------------------------------------------------------------------------------------

def test_push_first_uploads_the_database_and_the_lists(device, bucket):
    mac = mac_with_history(device)
    meta = latest(bucket)
    assert meta["generation"] == 1 and meta["parent"] is None and meta["device"] == mac.device["id"]
    assert bucket.keys(SNAPSHOTS) == [meta["key"]] and LOCK not in bucket.objects
    assert mac._local() == (True, meta["key"], False)


def test_push_first_refuses_when_the_bucket_has_a_database(device, bucket):
    mac_with_history(device)
    other = device("other")
    write(other, "emailed", "something else")
    with pytest.raises(SyncError, match="already has a database"):
        other.push_first()
    assert latest(bucket)["generation"] == 1


def test_push_first_refuses_a_bucket_that_ignores_conditional_writes(device):
    loose = Bucket(honors_conditions=False)
    mac = device("mac", remote=loose)
    write(mac, "emailed", "role-1")
    with pytest.raises(SyncError, match="lock can't work"):
        mac.push_first()
    assert LATEST not in loose.objects


def test_a_changing_command_refuses_to_start_before_the_first_upload(device):
    mac = device("mac")
    write(mac, "emailed", "role-1")
    with pytest.raises(SyncError, match="push --first"):
        with mac.changing("run"):
            pass


# Two devices ---------------------------------------------------------------------------------------------------------

def test_a_new_device_downloads_works_and_uploads(device, bucket):
    mac = mac_with_history(device)
    win = device("win")
    with win.changing("run"):
        assert read(win, "emailed") == "role-1"                                      # the Mac's history
        assert (win.folders["lists"] / "simplify.txt").read_text(encoding="utf-8") == "a list\n"
        write(win, "emailed", "role-1,role-2")
    meta = latest(bucket)
    assert meta["generation"] == 2 and meta["device"] == win.device["id"] and LOCK not in bucket.objects
    assert win._local() == (True, meta["key"], False)
    mac.refresh()                                                                    # status/alerts on the Mac
    assert read(mac, "emailed") == "role-1,role-2" and mac._local()[1] == meta["key"]


def test_the_device_with_the_newest_copy_downloads_nothing(device, bucket, monkeypatch):
    mac = mac_with_history(device)
    monkeypatch.setattr(bucket, "download", lambda *a: pytest.fail("downloaded a copy it already had"))
    with mac.changing("run"):
        write(mac, "emailed", "role-1,role-2")
    mac.refresh()
    assert latest(bucket)["generation"] == 2


def test_a_download_replaces_the_old_wal_and_the_kept_folders(device):
    mac = mac_with_history(device)
    win = device("win")
    with win.changing("run"):
        pass
    with mac.changing("run"):
        write(mac, "emailed", "mac again")
        mac.folders["robots"].mkdir(parents=True)
        (mac.folders["robots"] / "fresh.json").write_text("{}", encoding="utf-8")
    # a WAL file a killed process left on win, with writes the database file doesn't have yet
    c = sqlite3.connect(win.db)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA wal_autocheckpoint=0")
    c.execute("INSERT INTO kv(key,value) VALUES('killed','1')")
    c.commit()
    left = Path(f"{win.db}-wal").read_bytes()
    c.close()
    Path(f"{win.db}-wal").write_bytes(left)
    stale = win.folders["robots"] / "stale.json"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text("{}", encoding="utf-8")
    win.refresh()
    assert read(win, "emailed") == "mac again"
    assert not stale.exists() and (win.folders["robots"] / "fresh.json").exists()  # the snapshot's cache
    with closing(sqlite3.connect(win.db)) as c:
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_a_download_that_doesnt_match_its_checksum_replaces_nothing(device, bucket):
    mac = mac_with_history(device)
    win = device("win")
    with win.changing("run"):
        pass
    with mac.changing("run"):
        write(mac, "emailed", "newer")
    key = latest(bucket)["key"]
    bucket.objects[key] = (bucket.objects[key][0][:-10] + b"0123456789", "x")
    with pytest.raises(SyncError, match="checksum"):
        win.refresh()
    assert read(win, "emailed") == "role-1"


# The lock --------------------------------------------------------------------------------------------------------

def test_another_devices_lock_stops_a_changing_command(device, bucket):
    mac_with_history(device)
    win, mac = device("win"), device("mac")
    with win.changing("run"):
        with pytest.raises(Locked, match="win has held the lock .* for `run`"):
            with mac.changing("dismiss"):
                pytest.fail("ran while another device held the lock")
    assert latest(bucket)["device"] == win.device["id"]


def test_a_second_changing_command_on_the_same_device_is_stopped(device):
    mac = mac_with_history(device)
    again = device("mac")
    with mac.changing("run"):
        with pytest.raises(Locked, match="another InternWatch command on this device"):
            with again.changing("dismiss"):
                pass


def test_a_lock_this_device_left_is_taken_over(device, bucket):
    mac = mac_with_history(device)
    pid, created = dead_pid()
    bucket.put_json(LOCK, {"device": mac.device["id"], "name": "mac", "pid": pid, "created": created,
                           "command": "run", "since": "2026-12-22T09:00:00Z", "token": "killed"})
    with mac.changing("run"):
        write(mac, "emailed", "after the kill")
    assert latest(bucket)["generation"] == 2 and LOCK not in bucket.objects


def test_a_lock_whose_process_still_runs_on_this_device_is_kept(device, bucket):
    mac = mac_with_history(device)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        import psutil
        bucket.put_json(LOCK, {"device": mac.device["id"], "name": "mac", "pid": proc.pid,
                               "created": psutil.Process(proc.pid).create_time(), "command": "run",
                               "since": "2026-12-22T09:00:00Z", "token": "alive"})
        with pytest.raises(Locked):
            with mac.changing("dismiss"):
                pass
    finally:
        proc.kill()
        proc.wait()


def test_unlock_force_removes_any_lock(device, bucket, capsys):
    mac_with_history(device)
    bucket.put_json(LOCK, {"device": "gone", "name": "old-laptop", "command": "run", "since": "then", "token": "t"})
    device("mac").unlock()
    assert LOCK not in bucket.objects and "old-laptop" in capsys.readouterr().out


# When things go wrong --------------------------------------------------------------------------------------------------

def test_a_crashed_command_still_uploads_what_it_wrote(device, bucket):
    mac = mac_with_history(device)
    with pytest.raises(RuntimeError, match="boom"):
        with mac.changing("run"):
            write(mac, "emailed", "role-1,role-2")
            raise RuntimeError("boom")
    assert latest(bucket)["generation"] == 2 and LOCK not in bucket.objects
    win = device("win")
    win.refresh()
    assert read(win, "emailed") == "role-1,role-2"


def test_a_failed_upload_keeps_the_lock_until_this_device_uploads(device, bucket):
    mac = mac_with_history(device)
    bucket.fail_uploads = True
    with pytest.raises(SyncError, match="stays locked to this device"):
        with mac.changing("run"):
            write(mac, "emailed", "role-1,role-2")
    assert latest(bucket)["generation"] == 1 and mac._local()[2]              # changes wait here
    with pytest.raises(Locked):                                               # nobody starts from the older copy
        with device("win").changing("run"):
            pass
    bucket.fail_uploads = False
    mac.push()
    assert latest(bucket)["generation"] == 2 and LOCK not in bucket.objects and not mac._local()[2]
    win = device("win")
    win.refresh()
    assert read(win, "emailed") == "role-1,role-2"


def test_a_read_never_replaces_changes_waiting_to_upload(device, bucket):
    mac = mac_with_history(device)
    win = device("win")
    with win.changing("run"):
        pass
    bucket.fail_uploads = True
    with pytest.raises(SyncError):
        with mac.changing("run"):
            write(mac, "emailed", "only on the mac")
    bucket.fail_uploads = False
    del bucket.objects[LOCK]                                                  # forced, say
    with win.changing("run"):
        write(win, "emailed", "the win's")
    mac.refresh()
    assert read(mac, "emailed") == "only on the mac"


def test_an_older_copy_can_never_replace_a_newer_one(device, bucket):
    mac = mac_with_history(device)
    win = device("win")
    with pytest.raises(Diverged, match="Nothing was overwritten"):
        with mac.changing("run"):
            write(mac, "emailed", "the mac's")
            del bucket.objects[LOCK]                                          # someone forced the lock away...
            with win.changing("run"):                                         # ...and the Windows run went ahead
                write(win, "emailed", "the win's")
    assert latest(bucket)["device"] == win.device["id"] and latest(bucket)["generation"] == 2
    assert len(bucket.keys(SNAPSHOTS)) == 2                                   # the refused snapshot was removed
    assert read(mac, "emailed") == "the mac's" and mac._local()[2]
    with pytest.raises(Diverged, match="pull --discard-local"):
        with mac.changing("run"):
            pass
    mac.pull_discarding_local()
    assert read(mac, "emailed") == "the win's" and not mac._local()[2]
    kept = list(mac.db.parent.glob("internwatch.db.discarded-*"))
    assert len(kept) == 1
    with closing(sqlite3.connect(kept[0])) as c:
        assert c.execute("SELECT value FROM kv WHERE key='emailed'").fetchone()[0] == "the mac's"


def test_an_upload_this_device_didnt_get_to_record_is_its_own(device, bucket):
    mac = mac_with_history(device)
    first = mac._local()[1]
    with mac.changing("run"):
        write(mac, "emailed", "role-1,role-2")
    mac._set_local(base=first, pending="1")                                   # a power cut before the note
    with mac.changing("run"):
        pass
    meta = latest(bucket)
    assert meta["generation"] == 3 and read(mac, "emailed") == "role-1,role-2"


def test_a_database_never_uploaded_is_never_replaced_silently(device):
    mac_with_history(device)
    old = device("old")
    write(old, "emailed", "a history the bucket doesn't have")
    with pytest.raises(SyncError, match="never uploaded"):
        with old.changing("run"):
            pass
    old.refresh()
    assert read(old, "emailed") == "a history the bucket doesn't have"


def test_old_snapshots_are_pruned(device, bucket):
    mac_with_history(device)
    mac = device("mac", keep=3)
    for i in range(5):
        with mac.changing("run"):
            write(mac, "n", str(i))
    keys = bucket.keys(SNAPSHOTS)
    assert len(keys) == 3 and keys[-1] == latest(bucket)["key"] and latest(bucket)["generation"] == 6


def test_main_reports_a_sync_problem_and_exits_1(monkeypatch, capsys, make_cfg):
    cfg = make_cfg([])
    monkeypatch.setattr(cli.configmod, "load", lambda: cfg)

    @__import__("contextlib").contextmanager
    def refused(cfg, mode, command):
        raise Locked("win has held the lock since 9:02 for `run`")
        yield
    monkeypatch.setattr(sync, "session", refused)
    assert cli.main(["dismiss", "1"]) == 1
    assert "sync: win has held the lock" in capsys.readouterr().err


def test_the_device_file_is_never_uploaded(device, bucket, tmp_path):
    import tarfile
    mac_with_history(device)
    path = tmp_path / "snap.tar.gz"
    path.write_bytes(bucket.objects[latest(bucket)["key"]][0])
    with tarfile.open(path) as tar:
        names = tar.getnames()
    assert "internwatch.db" in names and "lists/simplify.txt" in names
    assert not any("sync-device" in n or n.endswith((".lock", "-wal", "-shm")) for n in names)
    assert (tmp_path / "mac" / "data" / "sync-device.json").exists()


@pytest.mark.parametrize("args, called", [
    (["sync", "status"], "status"), (["sync", "check"], "check"), (["sync", "push"], "push"),
    (["sync", "push", "--first"], "push_first"), (["sync", "pull", "--discard-local"], "pull_discarding_local"),
    (["sync", "pull", "--snapshot", "3"], "pull_snapshot"), (["sync", "unlock", "--force"], "unlock")])
def test_every_sync_subcommand_reaches_its_action(monkeypatch, make_cfg, args, called):
    """Through main and the real parser, as typed (`sync check` once failed: only push has --first)."""
    cfg = make_cfg([])
    monkeypatch.setattr(cli.configmod, "load", lambda: cfg)
    seen = []

    class Fake:
        def __getattr__(self, name):
            return lambda *a: seen.append(name)
    monkeypatch.setattr(sync.Sync, "from_config", classmethod(lambda cls, cfg: Fake()))
    assert cli.main(args) == 0
    assert seen == [called]


# Going back to an older snapshot -------------------------------------------------------------------------------------

def three_generations(device) -> Sync:
    mac = mac_with_history(device)                                            # generation 1: role-1
    for emailed in ("role-1,role-2", "role-1,role-2,role-3"):                 # generations 2 and 3
        with mac.changing("run"):
            write(mac, "emailed", emailed)
    return mac


def test_pull_snapshot_makes_an_older_one_the_newest_for_every_device(device, bucket, capsys):
    mac = three_generations(device)
    third = latest(bucket)["key"]
    mac.pull_snapshot(1)
    meta = latest(bucket)
    assert meta["generation"] == 4 and meta["parent"] == third and LOCK not in bucket.objects
    assert read(mac, "emailed") == "role-1" and mac._local() == (True, meta["key"], False)
    assert "generation 4 is now the newest, a copy of generation 1" in capsys.readouterr().out
    kept = list(mac.db.parent.glob("internwatch.db.before-snapshot-*"))
    assert len(kept) == 1
    with closing(sqlite3.connect(kept[0])) as c:
        assert c.execute("SELECT value FROM kv WHERE key='emailed'").fetchone()[0] == "role-1,role-2,role-3"
    win = device("win")
    with win.changing("run"):                                                 # the other device takes it, and
        assert read(win, "emailed") == "role-1"                               # its next command doesn't undo it
    with mac.changing("run"):
        assert read(mac, "emailed") == "role-1"


def test_pull_snapshot_of_a_generation_the_bucket_doesnt_keep_changes_nothing(device, bucket):
    mac = three_generations(device)
    before = latest(bucket)
    with pytest.raises(SyncError, match="no snapshot of generation 9"):
        mac.pull_snapshot(9)
    assert latest(bucket) == before and read(mac, "emailed") == "role-1,role-2,role-3"
    assert LOCK not in bucket.objects and not list(mac.db.parent.glob("internwatch.db.before-snapshot-*"))


def test_pull_snapshot_of_the_newest_uploads_nothing(device, bucket):
    mac = three_generations(device)
    mac.pull_snapshot(3)
    assert latest(bucket)["generation"] == 3 and len(bucket.keys(SNAPSHOTS)) == 3 and LOCK not in bucket.objects


@pytest.mark.parametrize("with_checksum", [True, False])
def test_a_damaged_older_snapshot_replaces_nothing(device, bucket, with_checksum):
    mac = three_generations(device)
    first = bucket.keys(SNAPSHOTS)[0]
    data = bucket.objects[first][0]
    bucket.objects[first] = (data[:len(data) // 2] + bytes(len(data) - len(data) // 2), "x")
    if not with_checksum:                                                     # uploaded before snapshots carried it
        del bucket.metadata[first]
    with pytest.raises(SyncError, match="checksum" if with_checksum else "damaged"):
        mac.pull_snapshot(1)
    assert read(mac, "emailed") == "role-1,role-2,role-3" and latest(bucket)["generation"] == 3
    assert LOCK not in bucket.objects


def test_pull_snapshot_whose_upload_fails_keeps_the_lock_until_push(device, bucket):
    mac = three_generations(device)
    bucket.fail_uploads = True
    with pytest.raises(SyncError, match="stays locked to this device"):
        mac.pull_snapshot(1)
    assert read(mac, "emailed") == "role-1" and mac._local()[2] and LOCK in bucket.objects
    bucket.fail_uploads = False
    mac.push()
    assert latest(bucket)["generation"] == 4 and LOCK not in bucket.objects
    win = device("win")
    win.refresh()
    assert read(win, "emailed") == "role-1"


def test_status_lists_the_snapshots_to_go_back_to(device, capsys):
    mac = three_generations(device)
    capsys.readouterr()
    mac.status()
    out = capsys.readouterr().out
    assert "3 snapshots kept (the newest 14)" in out
    lines = [line.strip() for line in out.splitlines() if line.strip().startswith("generation ")]
    assert [line.split(",")[0] for line in lines] == ["generation 3", "generation 2", "generation 1"]
    assert lines[0].endswith("(the newest)") and " UTC" in lines[0]


def test_seven_snapshots_are_kept_by_default(make_cfg, monkeypatch):
    for k, v in zip(sync.ENV, ("acct", "key", "secret")):
        monkeypatch.setenv(k, v)
    assert Sync.from_config(make_cfg([])).keep == 7
