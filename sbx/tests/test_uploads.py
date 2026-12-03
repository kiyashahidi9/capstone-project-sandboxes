import os
import sqlite3
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import pytest

import downloads
import host_manager
import uploads
from api import db, recovery
from api.models import SandboxState, UploadStatus


ID = "sbx_" + "c" * 32
BUCKET = "test-bucket"
FAKE_CHUNK_BYTES = 4              # the fake reads this much at a time, so a test can stop it mid-file
FILE_BYTES = 64
WAIT_SECONDS = 5                  # longest a test waits for the upload thread before failing
FILE_NAMES = ["vmstate", "mem", "rootfs.ext4"]
RESUME_COLUMNS = (
    ("upload_snapshot_id", "TEXT"),
    ("upload_object", "TEXT"),
    ("upload_session_url", "TEXT"),
    ("download_snapshot_id", "TEXT"),
    ("download_object", "TEXT"),
    ("download_offset", "INTEGER"),
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class FakeBlob:
    """Stands in for a Cloud Storage object, reading a stream in small chunks like the real library."""

    def __init__(self, bucket, name):
        """Remembers which fake bucket the object goes into."""
        self.bucket = bucket
        self.name = name

    def upload_from_file(self, stream, size, retry):
        """Reads the whole stream chunk by chunk, failing or waiting first if the test asked for that."""
        self.bucket.attempts.append(self.name)
        self.bucket.fail_if_asked(self.name)
        start: int = stream.tell()
        self.bucket.attempt_starts.append((self.name, start))
        data = b""
        while chunk := stream.read(FAKE_CHUNK_BYTES):
            data += chunk
            self.bucket.reads += 1
            self.bucket.note_chunk(self.name, start + len(data) - len(chunk), chunk)
            self.bucket.wait_at_gate(self.name)
            self.bucket.raise_if_past_fail_after(self.name)
        assert len(data) == size - start
        self.bucket.objects[self.name] = self.bucket.buffers[self.name]

    def confirmed_bytes(self) -> int:
        """Gives the byte count Cloud Storage has actually kept for this upload."""
        self.bucket.confirm_calls.append(self.name)
        return self.bucket.committed.get(self.name, 0)

    def session_url(self) -> str:
        """Gives the address a later attempt uses to ask about this same upload."""
        return f"https://upload.example/{self.name}"

    def begin_upload_attempt(self) -> None:
        """Counts one try of this file, and fails it before any chunk if the test asked for that."""
        self.bucket.attempts.append(self.name)
        self.bucket.fail_if_asked(self.name)

    def finish_upload(self) -> None:
        """Publishes the bytes Cloud Storage has kept, once the file is fully committed."""
        if self.name in self.bucket.buffers:
            self.bucket.objects[self.name] = self.bucket.buffers[self.name]

    def upload_chunk(self, offset: int, data: bytes) -> None:
        """Accepts one chunk of a resumable upload, which may commit fewer bytes than were sent."""
        self.bucket.attempt_starts.append((self.name, offset))
        self.bucket.fail_if_asked(self.name)
        self.bucket.note_chunk(self.name, offset, data)
        hold: int = self.bucket.take_hold_back(self.name)
        self.bucket.committed[self.name] = offset + len(data) - hold
        self.bucket.reads += 1
        self.bucket.wait_at_gate(self.name)
        self.bucket.raise_if_past_fail_after(self.name)

    def exists(self) -> bool:
        """Reports whether this object is already stored, including an empty complete marker."""
        return self.name in self.bucket.objects

    def reload(self) -> None:
        """Loads the stored size, which is what Cloud Storage reports for an existing object."""
        data = self.bucket.objects.get(self.name)
        self.size = None if data is None else len(data)
        self.crc32c = None if data is None else downloads.crc32c_base64(data)
        if data is not None and self.bucket.bad_crc:
            self.crc32c = "deadbeef"

    def download_range(self, start: int, end: int) -> bytes:
        """Gives the bytes from start through end, inclusive, and records that range."""
        self.bucket.fail_if_asked(self.name)
        self.bucket.ranges.append((self.name, start, end))
        return self.bucket.objects[self.name][start:end + 1]

    def download_to_file(self, file_obj, start: int = 0, end: int | None = None, checksum=None) -> None:
        """Writes one byte range into a file object, the call downloads.py makes."""
        if end is None:
            end = len(self.bucket.objects[self.name]) - 1
        file_obj.write(self.download_range(start, end))

    def upload_from_string(self, data):
        """Stores a small object straight away."""
        self.bucket.objects[self.name] = data

    def delete(self):
        """Removes the stored object."""
        del self.bucket.objects[self.name]

    def download_to_filename(self, filename):
        """Writes the stored object to a local file, failing first if the test asked for that."""
        self.bucket.fail_if_asked(self.name)
        with open(filename, "wb") as file:
            file.write(self.bucket.objects[self.name])


class FakeBucket:
    """Stands in for the client's bucket: keeps what was uploaded, and can fail or pause an upload."""

    def __init__(self):
        """Starts empty, with no failures and no gate."""
        self.objects = {}
        self.attempts = []
        self.attempt_starts = []     # (object name, file offset) once per upload attempt or chunk
        self.chunk_offsets = []      # (object name, offset) for every chunk actually sent
        self.confirm_calls = []      # object names asked "how many bytes have you kept?"
        self.buffers = {}            # object name -> bytes sent so far, including a failed attempt
        self.committed = {}          # object name -> bytes Cloud Storage has kept
        self.fail_after = {}         # object-name ending -> raise once this many bytes are committed
        self.hold_back = {}          # object-name ending -> keep this many bytes of the next chunk uncommitted
        self.ranges = []             # (object name, start, end) inclusive ranges a download asked for
        self.reads = 0
        self.bad_crc = False          # report a checksum that will not match the downloaded file
        self.failures_left = {}      # object-name ending -> how many more tries should fail
        self.gate_on = None          # object-name ending whose upload waits at the gate after each chunk
        self.at_gate = threading.Event()
        self.gate = threading.Event()

    def note_chunk(self, name: str, offset: int, data: bytes) -> None:
        """Stores one sent chunk and treats all of it as committed, until a hold-back says otherwise."""
        previous: bytes = self.buffers.get(name, b"")
        self.buffers[name] = previous[:offset] + data
        self.committed[name] = offset + len(data)
        self.chunk_offsets.append((name, offset))

    def take_hold_back(self, name: str) -> int:
        """Gives the bytes to leave uncommitted on this chunk, once, if the test asked for a short confirm."""
        for ending, hold in list(self.hold_back.items()):
            if name.endswith(ending):
                del self.hold_back[ending]
                return hold
        return 0

    def raise_if_past_fail_after(self, name: str) -> None:
        """Raises once this object has committed the number of bytes the test set, then forgets that limit."""
        for ending, limit in list(self.fail_after.items()):
            if name.endswith(ending) and self.committed.get(name, 0) >= limit:
                del self.fail_after[ending]
                raise ConnectionError("fake network error")

    def blob(self, name, chunk_size=None):
        """Gives a fake object with the given name."""
        return FakeBlob(self, name)

    def list_blobs(self, prefix=""):
        """Lists the stored objects whose names start with the prefix, like the real bucket."""
        return [FakeBlob(self, name) for name in sorted(self.objects) if name.startswith(prefix)]

    def fail_if_asked(self, name):
        """Raises a network-style error while the test still wants this object's tries to fail."""
        for ending, left in self.failures_left.items():
            if name.endswith(ending) and left > 0:
                self.failures_left[ending] = left - 1
                raise ConnectionError("fake network error")

    def wait_at_gate(self, name):
        """Holds the upload after a chunk until the test opens the gate, if this object is gated."""
        if self.gate_on is not None and name.endswith(self.gate_on):
            self.at_gate.set()
            self.gate.wait(WAIT_SECONDS)


@pytest.fixture
def bucket(tmp_path, monkeypatch):
    """Turns uploads on against a fake bucket, with a recorded sandbox and its snapshot files on disk."""
    monkeypatch.setenv("SBX_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv(uploads.BUCKET_ENV, f"gs://{BUCKET}")
    monkeypatch.setattr(uploads, "RETRY_DELAY_SECONDS", 0)
    fake = FakeBucket()
    monkeypatch.setattr(uploads, "storage_bucket", lambda: fake)
    monkeypatch.setattr(uploads, "send_gcs", send_chunks)
    monkeypatch.setattr(uploads, "_jobs", {})
    db.create_tables()
    ensure_resume_columns()
    db.insert_sandbox(ID)
    db.set_state(ID, SandboxState.PAUSED)
    write_snapshot_files()
    return fake


def send_chunks(job, path: str, filename: str, size: int) -> None:
    """Sends one file through the fake blob and continues from the byte count the fake says it kept."""
    name: str = uploads.object_path(job.sandbox_id, job.snapshot_id, filename)
    blob = uploads.storage_bucket().blob(name)
    row = db.get_sandbox(job.sandbox_id)
    session_url: str | None = None
    if row.upload_snapshot_id == job.snapshot_id and row.upload_object == filename:
        session_url = row.upload_session_url
    if not session_url:
        session_url = blob.session_url()
    uploads.remember_session(job, filename, session_url)
    blob.begin_upload_attempt()
    offset: int = blob.confirmed_bytes()
    with open(path, "rb") as handle:
        while offset < size:
            handle.seek(offset)
            with job.reading:
                if job.stop.is_set():
                    raise uploads.UploadStopped
                chunk: bytes = handle.read(uploads.CHUNK_BYTES)
            if not chunk:
                break
            blob.upload_chunk(offset, chunk)
            if job.stop.is_set():
                raise uploads.UploadStopped
            offset = blob.confirmed_bytes()
    if job.stop.is_set():
        raise uploads.UploadStopped
    blob.finish_upload()


def write_snapshot_files():
    """Puts small stand-ins for vmstate, mem and rootfs.ext4 where a paused sandbox keeps them."""
    os.makedirs(host_manager.snapshot_dir(ID), exist_ok=True)
    for path in uploads.snapshot_files(ID):
        with open(path, "wb") as file:
            file.write(os.path.basename(path).encode().ljust(FILE_BYTES, b"."))


def upload_status():
    """Gives the sandbox's recorded upload status."""
    return db.get_sandbox(ID).upload_status


def wait_for_upload_status(status):
    """Waits until the upload thread records the given status, failing the test if it never does."""
    deadline = time.monotonic() + WAIT_SECONDS
    while upload_status() != status:
        assert time.monotonic() < deadline, f"upload never reached {status}, still {upload_status()}"
        time.sleep(0.01)


def object_endings(fake):
    """Lists the file names stored in the fake bucket, without their folder."""
    return sorted(name.rsplit("/", 1)[-1] for name in fake.objects)


def ensure_resume_columns() -> None:
    """Adds the resume columns to this test's database when the production schema does not have them yet."""
    with closing(db.connect()) as conn:
        have: set[str] = {row["name"] for row in conn.execute("PRAGMA table_info(sandboxes)")}
        for name, kind in RESUME_COLUMNS:
            if name not in have:
                conn.execute(f"ALTER TABLE sandboxes ADD COLUMN {name} {kind}")


def resume_row() -> sqlite3.Row:
    """Gives the sandbox's upload session and download offset, straight from the database."""
    with closing(db.connect()) as conn:
        return conn.execute(
            """SELECT upload_snapshot_id, upload_object, upload_session_url,
                      download_snapshot_id, download_object, download_offset
               FROM sandboxes WHERE id = ?""",
            (ID,),
        ).fetchone()


def set_resume(**fields: str | int | None) -> None:
    """Writes the resume columns a crash would have left behind."""
    assignments: str = ", ".join(f"{name} = ?" for name in fields)
    with closing(db.connect()) as conn:
        conn.execute(f"UPDATE sandboxes SET {assignments} WHERE id = ?", (*fields.values(), ID))


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

def test_bucket_name_drops_the_gs_prefix(monkeypatch):
    monkeypatch.setenv(uploads.BUCKET_ENV, " gs://my-bucket/ ")
    assert uploads.bucket_name() == "my-bucket"


def test_snapshot_ids_sort_by_time_and_differ_within_a_second():
    first = uploads.new_snapshot_id()
    second = uploads.new_snapshot_id()
    assert first != second
    assert first[:16] <= second[:16]          # the time part, e.g. 20261118T153012Z
    assert first[8] == "T" and first[15] == "Z"


def test_files_go_into_a_folder_per_sandbox_and_snapshot():
    job = uploads.UploadJob(ID, "20261118T153012Z-a3f9")
    assert uploads.object_name(job, "mem") == f"{ID}/20261118T153012Z-a3f9/mem"


# ---------------------------------------------------------------------------
# Uploading
# ---------------------------------------------------------------------------

def test_no_bucket_means_no_upload(bucket, monkeypatch):
    monkeypatch.delenv(uploads.BUCKET_ENV)
    uploads.start_upload(ID)
    assert upload_status() is None
    assert bucket.objects == {}


def test_upload_copies_every_file_then_marks_it_complete(bucket):
    uploads.start_upload(ID)
    wait_for_upload_status(UploadStatus.DONE)

    assert object_endings(bucket) == sorted([*FILE_NAMES, uploads.COMPLETE_MARKER])
    assert list(bucket.objects)[-1].endswith(f"/{uploads.COMPLETE_MARKER}")   # written last
    assert len({name.rsplit("/", 1)[0] for name in bucket.objects}) == 1        # one folder
    for path in uploads.snapshot_files(ID):
        stored = next(data for name, data in bucket.objects.items() if name.endswith("/" + os.path.basename(path)))
        assert stored == open(path, "rb").read()
    assert uploads._jobs == {}


def test_a_failed_file_is_tried_again_from_the_start(bucket):
    bucket.failures_left["/mem"] = 2
    uploads.start_upload(ID)
    wait_for_upload_status(UploadStatus.DONE)
    assert sum(name.endswith("/mem") for name in bucket.attempts) == 3
    assert uploads.COMPLETE_MARKER in object_endings(bucket)


def test_upload_fails_after_the_last_retry_without_marking_it_complete(bucket):
    bucket.failures_left["/mem"] = uploads.UPLOAD_ATTEMPTS
    uploads.start_upload(ID)
    wait_for_upload_status(UploadStatus.FAILED)
    assert sum(name.endswith("/mem") for name in bucket.attempts) == uploads.UPLOAD_ATTEMPTS
    assert uploads.COMPLETE_MARKER not in object_endings(bucket)
    assert uploads._jobs == {}


# ---------------------------------------------------------------------------
# Stopping (a resume or destroy)
# ---------------------------------------------------------------------------

def test_stop_mid_file_cancels_and_no_file_is_read_afterwards(bucket):
    bucket.gate_on = "/rootfs.ext4"
    uploads.start_upload(ID)
    assert bucket.at_gate.wait(WAIT_SECONDS)       # part-way through the disk

    uploads.stop_upload(ID)
    reads_when_stopped = bucket.reads
    bucket.gate.set()                              # let the thread try to carry on
    time.sleep(0.05)

    assert bucket.reads == reads_when_stopped
    assert upload_status() == UploadStatus.CANCELLED
    assert "rootfs.ext4" not in object_endings(bucket)
    assert uploads.COMPLETE_MARKER not in object_endings(bucket)


def test_stop_waits_for_a_chunk_read_already_in_progress(bucket):
    job = uploads.UploadJob(ID, uploads.new_snapshot_id())
    uploads.register(job)
    stopped = threading.Event()

    job.reading.acquire()                          # a read is in progress
    threading.Thread(target=lambda: (uploads.stop_upload(ID), stopped.set()), daemon=True).start()
    assert not stopped.wait(0.1)                   # stop is waiting for it
    job.reading.release()
    assert stopped.wait(WAIT_SECONDS)


def test_a_stopped_upload_cannot_overwrite_the_next_pauses_status(bucket):
    bucket.gate_on = "/mem"
    uploads.start_upload(ID)
    assert bucket.at_gate.wait(WAIT_SECONDS)
    old_job = uploads._jobs[ID]
    uploads.stop_upload(ID)

    new_job = uploads.UploadJob(ID, uploads.new_snapshot_id())
    uploads.register(new_job)                      # the next pause's upload
    uploads.finish(old_job, UploadStatus.FAILED)   # the old thread ending late

    assert upload_status() == UploadStatus.PENDING
    assert uploads._jobs[ID] is new_job
    bucket.gate.set()


def test_stop_with_no_upload_does_nothing(bucket):
    uploads.stop_upload(ID)
    assert upload_status() is None


def test_complete_marker_is_refused_once_stopped():
    job = uploads.UploadJob(ID, uploads.new_snapshot_id())
    job.stop.set()
    with pytest.raises(uploads.UploadStopped):
        uploads.send_complete_marker(job)


def test_reader_passes_seek_and_tell_through(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"0123456789")
    job = uploads.UploadJob(ID, "snap")
    with open(path, "rb") as file:
        reader = uploads.StoppableReader(file, job)
        assert reader.seek(0, os.SEEK_END) == 10
        reader.seek(2)
        assert (reader.read(3), reader.tell()) == (b"234", 5)


# ---------------------------------------------------------------------------
# Restoring from the bucket (7b)
# ---------------------------------------------------------------------------

OLDER = "20261101T000000Z-aaaa"
NEWER = "20261102T000000Z-bbbb"
NEWEST_UNFINISHED = "20261103T000000Z-cccc"


def put_in_bucket(fake, snapshot_id, complete=True):
    """Stores a snapshot's three files in the fake bucket, each saying which snapshot it came from."""
    for name in FILE_NAMES:
        fake.objects[f"{ID}/{snapshot_id}/{name}"] = f"{snapshot_id}:{name}".encode()
    if complete:
        fake.objects[f"{ID}/{snapshot_id}/{uploads.COMPLETE_MARKER}"] = b""


def local_contents():
    """Gives what each local snapshot file holds, or None for one that's missing."""
    contents = {}
    for path in uploads.snapshot_files(ID):
        contents[os.path.basename(path)] = open(path, "rb").read() if os.path.exists(path) else None
    return contents


def partial_files():
    """Lists any half-downloaded files left in the sandbox's folders."""
    folders = [host_manager.sandbox_dir(ID), host_manager.snapshot_dir(ID)]
    names = [name for folder in folders for name in os.listdir(folder)]
    return [name for name in names if name.endswith(uploads.PARTIAL_SUFFIX)]


def delete_local_snapshot():
    """Removes the sandbox's local snapshot files, as if they were lost."""
    for path in uploads.snapshot_files(ID):
        os.remove(path)


def test_restore_downloads_the_newest_complete_copy(bucket):
    """Checks the newest folder with the complete marker wins, and a newer unfinished one is skipped."""
    put_in_bucket(bucket, OLDER)
    put_in_bucket(bucket, NEWER)
    put_in_bucket(bucket, NEWEST_UNFINISHED, complete=False)
    delete_local_snapshot()

    downloads.restore_from_bucket(ID)

    assert local_contents() == {name: f"{NEWER}:{name}".encode() for name in FILE_NAMES}
    assert partial_files() == []


def test_restore_does_nothing_without_a_complete_copy(bucket):
    """Checks unfinished copies are never used."""
    put_in_bucket(bucket, NEWEST_UNFINISHED, complete=False)
    delete_local_snapshot()

    downloads.restore_from_bucket(ID)

    assert set(local_contents().values()) == {None}


def test_restore_does_nothing_without_a_bucket(bucket, monkeypatch):
    """Checks a dev host with no SNAPSHOT_BUCKET never touches storage."""
    monkeypatch.delenv(uploads.BUCKET_ENV)
    monkeypatch.setattr(uploads, "storage_bucket", lambda: pytest.fail("storage was used"))
    delete_local_snapshot()

    downloads.restore_from_bucket(ID)

    assert not downloads.has_complete_copy(ID)


def test_a_failed_download_changes_no_local_file(bucket):
    """Checks files from two snapshots never mix: nothing is replaced unless all three downloaded."""
    before = local_contents()
    put_in_bucket(bucket, NEWER)
    bucket.failures_left["mem"] = 1

    with pytest.raises(ConnectionError):
        downloads.restore_from_bucket(ID)

    assert local_contents() == before


def test_has_complete_copy_needs_the_complete_marker(bucket):
    """Checks only a whole copy counts as something the bucket can restore."""
    put_in_bucket(bucket, NEWEST_UNFINISHED, complete=False)
    assert not downloads.has_complete_copy(ID)

    put_in_bucket(bucket, OLDER)
    assert downloads.has_complete_copy(ID)


# ---------------------------------------------------------------------------
# Deleting bucket copies (6b): on every delete of a sandbox
# ---------------------------------------------------------------------------

def test_delete_bucket_copies_removes_only_that_sandboxs_folder(bucket):
    """Checks every pause's copy of the sandbox goes, and other sandboxes' copies stay."""
    put_in_bucket(bucket, OLDER)
    put_in_bucket(bucket, NEWER)
    other = f"sbx_{'d' * 32}/{OLDER}/mem"
    bucket.objects[other] = b"keep"

    uploads.delete_bucket_copies(ID)

    assert list(bucket.objects) == [other]


def test_delete_bucket_copies_does_nothing_without_a_bucket(monkeypatch):
    """Checks a dev host with no SNAPSHOT_BUCKET never touches storage."""
    monkeypatch.delenv(uploads.BUCKET_ENV, raising=False)
    monkeypatch.setattr(uploads, "storage_bucket", lambda: pytest.fail("storage was used"))

    uploads.delete_bucket_copies(ID)


def test_unit_tests_never_point_at_a_real_bucket():
    """Checks no test can upload to the host's real bucket, even when the host's .env sets SNAPSHOT_BUCKET."""
    assert uploads.bucket_name() == ""


# ---------------------------------------------------------------------------
# Resuming a transfer after a crash or a lost response
# ---------------------------------------------------------------------------

STORED_SNAP = "20261118T153012Z-a3f9"


def test_a_failed_upload_continues_from_the_confirmed_byte(bucket):
    """Checks a retry sends only the bytes Cloud Storage does not already have."""
    bucket.fail_after["/mem"] = 16
    uploads.start_upload(ID)
    wait_for_upload_status(UploadStatus.DONE)

    offsets: list[int] = [offset for name, offset in bucket.chunk_offsets if name.endswith("/mem")]
    assert offsets.count(0) == 1
    assert any(name.endswith("/mem") for name in bucket.confirm_calls)
    stored: bytes = next(data for name, data in bucket.objects.items() if name.endswith("/mem"))
    assert stored == open(host_manager.mem_path(ID), "rb").read()


def test_a_short_confirm_is_sent_again_from_the_reported_byte(bucket, monkeypatch):
    """Checks a chunk Cloud Storage only partly kept is sent again from the byte it reports."""
    monkeypatch.setattr(uploads, "CHUNK_BYTES", 16)
    bucket.hold_back["/mem"] = 4
    uploads.start_upload(ID)
    wait_for_upload_status(UploadStatus.DONE)

    offsets: list[int] = [offset for name, offset in bucket.chunk_offsets if name.endswith("/mem")]
    assert offsets[1] == 12
    assert any(name.endswith("/mem") for name in bucket.confirm_calls)


def test_startup_marks_done_when_the_stored_folder_is_already_complete(bucket):
    """Checks a lost success response does not upload the snapshot a second time."""
    put_in_bucket(bucket, STORED_SNAP)
    set_resume(upload_snapshot_id=STORED_SNAP)
    db.set_upload_status(ID, UploadStatus.UPLOADING)
    before: dict[str, bytes] = dict(bucket.objects)

    recovery.restart_unfinished_uploads()
    wait_for_upload_status(UploadStatus.DONE)

    assert bucket.objects == before


def test_startup_skips_a_file_the_bucket_already_has_in_full(bucket):
    """Checks startup sends only the files the stored folder does not already have."""
    snap_vmstate: str = f"{ID}/{STORED_SNAP}/vmstate"
    bucket.objects[snap_vmstate] = open(host_manager.vmstate_path(ID), "rb").read()
    set_resume(upload_snapshot_id=STORED_SNAP, upload_object="vmstate")
    db.set_upload_status(ID, UploadStatus.UPLOADING)

    recovery.restart_unfinished_uploads()
    wait_for_upload_status(UploadStatus.DONE)

    assert not any(name.endswith("/vmstate") for name in bucket.attempts)
    assert f"{ID}/{STORED_SNAP}/mem" in bucket.objects
    assert f"{ID}/{STORED_SNAP}/{uploads.COMPLETE_MARKER}" in bucket.objects


def test_cancel_clears_the_session_and_the_next_pause_uses_a_new_folder(bucket):
    """Checks a resume drops the upload address, and the next pause does not continue it."""
    bucket.gate_on = "/mem"
    uploads.start_upload(ID)
    assert bucket.at_gate.wait(WAIT_SECONDS)
    started = resume_row()
    assert started["upload_snapshot_id"]
    assert started["upload_object"] == "mem"
    assert started["upload_session_url"]

    uploads.stop_upload(ID)
    bucket.gate.set()
    time.sleep(0.05)
    cleared = resume_row()
    assert cleared["upload_snapshot_id"] is None
    assert cleared["upload_object"] is None
    assert cleared["upload_session_url"] is None

    uploads.start_upload(ID)
    wait_for_upload_status(UploadStatus.DONE)
    finished: set[str] = {name.rsplit("/", 1)[0] for name in bucket.objects if name.endswith("/" + uploads.COMPLETE_MARKER)}
    assert len(finished) == 1
    assert started["upload_snapshot_id"] not in next(iter(finished))


def test_download_refetches_from_the_saved_offset(bucket, monkeypatch):
    """Checks bytes flushed after the saved offset are dropped and fetched again."""
    monkeypatch.setattr(uploads, "CHUNK_BYTES", 16)
    put_in_bucket(bucket, NEWER)
    mem_name: str = f"{ID}/{NEWER}/mem"
    content: bytes = b"m" * 64
    bucket.objects[mem_name] = content
    with open(host_manager.mem_path(ID) + uploads.PARTIAL_SUFFIX, "wb") as part:
        part.write(content[:16] + b"X" * 16)
    set_resume(download_snapshot_id=NEWER, download_object="mem", download_offset=16)

    downloads.restore_from_bucket(ID)

    assert open(host_manager.mem_path(ID), "rb").read() == content
    mem_ranges: list[int] = [start for name, start, end in bucket.ranges if name == mem_name]
    assert mem_ranges[0] == 16
    assert all(start >= 16 for start in mem_ranges)


def test_download_offset_stays_put_when_the_flush_fails(bucket, monkeypatch):
    """Checks a chunk that never reached disk does not move the saved offset."""
    put_in_bucket(bucket, NEWER)
    set_resume(download_snapshot_id=NEWER, download_object="vmstate", download_offset=0)
    before: dict[str, bytes | None] = local_contents()

    def fail_flush(fd: int) -> None:
        """Refuses the flush, as a full disk would."""
        raise OSError("disk full")

    monkeypatch.setattr(downloads.os, "fsync", fail_flush)
    with pytest.raises(OSError):
        downloads.restore_from_bucket(ID)

    assert resume_row()["download_offset"] == 0
    assert local_contents() == before


def test_a_newer_snapshot_drops_the_old_partial_and_its_offset(bucket):
    """Checks a newer finished snapshot is not appended onto an older partial."""
    put_in_bucket(bucket, OLDER)
    put_in_bucket(bucket, NEWER)
    with open(host_manager.mem_path(ID) + uploads.PARTIAL_SUFFIX, "wb") as part:
        part.write(b"old-partial")
    set_resume(download_snapshot_id=OLDER, download_object="mem", download_offset=8)

    downloads.restore_from_bucket(ID)

    assert local_contents()["mem"] == f"{NEWER}:mem".encode()
    assert partial_files() == []
    assert resume_row()["download_snapshot_id"] != OLDER
    mem_ranges: list[int] = [start for name, start, end in bucket.ranges if name.endswith("/mem")]
    assert mem_ranges[0] == 0


def test_a_bad_checksum_does_not_replace_local_files(bucket):
    """Checks a finished download is thrown away when it does not match the object's checksum."""
    before: dict[str, bytes | None] = local_contents()
    put_in_bucket(bucket, NEWER)
    bucket.bad_crc = True

    with pytest.raises(OSError):
        downloads.restore_from_bucket(ID)

    assert local_contents() == before
    assert resume_row()["download_offset"] == 0
    assert partial_files() == []
