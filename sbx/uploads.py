"""Copy each paused sandbox's snapshot to the client's bucket, so it survives losing the VM (Build Plan 7a).

After a pause, start_upload() copies vmstate, mem and rootfs.ext4 to
gs://<SNAPSHOT_BUCKET>/<sandbox_id>/<snapshot_id>/ on a background thread, then writes an
empty `complete` file last. A restore (downloads.py) only trusts a folder that has `complete`.

Each file is sent in chunks. After a chunk, Cloud Storage is asked how many bytes it kept.
The next chunk starts at that byte. The session address is stored on the sandbox row, so a
crash can ask the same upload again. No chunk number is stored.

Before a resume starts the VM, stop_upload() stops the copy and drops the session. The resumed
VM writes to rootfs.ext4, so a copy that kept reading would save a disk that no longer matches
mem. A stopped copy never gets `complete`.

Called with the sandbox's lock held (api/lifecycle.py). With SNAPSHOT_BUCKET unset (a dev host),
uploads do nothing.
"""
from __future__ import annotations

import functools
import logging
import os
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import BinaryIO
from urllib.parse import quote

from google.cloud import storage
from google.resumable_media.requests import ResumableUpload

import host_manager
from api import db
from api.models import UploadStatus


logger = logging.getLogger(__name__)

BUCKET_ENV = "SNAPSHOT_BUCKET"    # in .env, e.g. gs://my-project-sbx-snapshots; unset turns uploads off
GCS_PREFIX = "gs://"
COMPLETE_MARKER = "complete"      # written last; its presence means every file in the folder is whole
UPLOAD_ATTEMPTS = 4               # the first try plus 3 retries; a retry continues the same session
RETRY_DELAY_SECONDS = 5.0         # pause between tries, cut short if the upload is stopped
CHUNK_BYTES = 8 * 1024 * 1024     # bytes read and sent per request; a stop waits for at most one read
SNAPSHOT_ID_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
SNAPSHOT_ID_RANDOM_BYTES = 2      # random hex after the time, so two pauses in one second get different folders
PARTIAL_SUFFIX = ".part"          # a download's name until all three files are whole
UPLOAD_CONTENT_TYPE = "application/octet-stream"


class UploadStopped(Exception):
    """Raised inside an upload once a resume or destroy has asked it to stop."""


@dataclass
class UploadJob:
    """One snapshot copy under way: which sandbox, which bucket folder, and the switches that stop it."""

    sandbox_id: str
    snapshot_id: str
    stop: threading.Event = field(default_factory=threading.Event)
    reading: threading.Lock = field(default_factory=threading.Lock)   # held while a chunk of a file is read


class StoppableReader:
    """Reads a snapshot file for the storage library, refusing once the upload has been told to stop."""

    def __init__(self, file: BinaryIO, job: UploadJob) -> None:
        """Wraps an open file for one upload job."""
        self.file = file
        self.job = job

    def read(self, size: int = -1) -> bytes:
        """Gives the next bytes of the file, or raises UploadStopped once a stop was asked for."""
        with self.job.reading:
            if self.job.stop.is_set():
                raise UploadStopped
            return self.file.read(size)

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        """Moves to a place in the file; the library does this to measure the file and to resend a chunk."""
        return self.file.seek(offset, whence)

    def tell(self) -> int:
        """Gives the current place in the file."""
        return self.file.tell()


# The upload under way for each sandbox. Only the job in here may record upload_status, so a
# stopped thread still finishing a network request can't overwrite what a later pause recorded.
_jobs: dict[str, UploadJob] = {}
_jobs_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Called by the API (api/lifecycle.py), with the sandbox's lock held
# ---------------------------------------------------------------------------

def start_upload(sandbox_id: str) -> None:
    """Starts copying a paused sandbox's snapshot to the bucket; continues a stored session if one exists."""
    if not bucket_name():
        return
    row = db.get_sandbox(sandbox_id)
    if row.upload_snapshot_id and folder_is_complete(sandbox_id, row.upload_snapshot_id):
        db.set_upload_status(sandbox_id, UploadStatus.DONE)
        db.set_upload_resume(sandbox_id, None, None, None)
        return
    snapshot_id: str = row.upload_snapshot_id or new_snapshot_id()
    job = UploadJob(sandbox_id, snapshot_id)
    register(job)
    if snapshot_id != row.upload_snapshot_id:
        db.set_upload_resume(sandbox_id, snapshot_id, None, None)
    thread = threading.Thread(target=run_upload, args=(job,), name=f"sbx-upload-{sandbox_id}", daemon=True)
    thread.start()


def stop_upload(sandbox_id: str) -> None:
    """Stops the sandbox's upload, if one is under way, and forgets its session so a later pause starts fresh."""
    job = cancel_current_job(sandbox_id)
    if job is not None:
        with job.reading:
            pass   # a chunk read already in progress finishes here; every later read raises UploadStopped
        logger.info("stopped the upload of %s snapshot %s", sandbox_id, job.snapshot_id)
    db.set_upload_resume(sandbox_id, None, None, None)


# ---------------------------------------------------------------------------
# Which job is current
# ---------------------------------------------------------------------------

def register(job: UploadJob) -> None:
    """Makes a job the sandbox's current upload and records it as waiting to start."""
    with _jobs_lock:
        _jobs[job.sandbox_id] = job
        db.set_upload_status(job.sandbox_id, UploadStatus.PENDING)


def cancel_current_job(sandbox_id: str) -> UploadJob | None:
    """Tells the sandbox's current upload to stop and records it as cancelled; gives back the job, if there was one."""
    with _jobs_lock:
        job = _jobs.pop(sandbox_id, None)
        if job is None:
            return None
        job.stop.set()
        db.set_upload_status(sandbox_id, UploadStatus.CANCELLED)
    return job


def is_current(job: UploadJob) -> bool:
    """Checks the job is still its sandbox's upload, not one a resume or a later pause replaced; caller holds _jobs_lock."""
    return _jobs.get(job.sandbox_id) is job


def record_status(job: UploadJob, status: UploadStatus) -> None:
    """Records how far the upload has got, unless it has been cancelled."""
    with _jobs_lock:
        if is_current(job):
            db.set_upload_status(job.sandbox_id, status)


def finish(job: UploadJob, status: UploadStatus) -> None:
    """Records how the upload ended and lets go of it, unless it has been cancelled."""
    with _jobs_lock:
        if is_current(job):
            db.set_upload_status(job.sandbox_id, status)
            if status is UploadStatus.DONE:
                db.set_upload_resume(job.sandbox_id, None, None, None)
            del _jobs[job.sandbox_id]


def remember_session(job: UploadJob, filename: str, session_url: str | None) -> None:
    """Stores the Cloud Storage session for this file, unless the upload was already stopped. None clears the URL."""
    with _jobs_lock:
        if job.stop.is_set() or not is_current(job):
            raise UploadStopped
        db.set_upload_resume(job.sandbox_id, job.snapshot_id, filename, session_url)


# ---------------------------------------------------------------------------
# The upload thread
# ---------------------------------------------------------------------------

def run_upload(job: UploadJob) -> None:
    """Copies one snapshot to the bucket and records how it ended; runs on its own thread."""
    record_status(job, UploadStatus.UPLOADING)
    try:
        upload_snapshot(job)
    except UploadStopped:
        return   # stop_upload() already recorded it as cancelled
    except Exception:
        logger.exception("upload of %s snapshot %s failed", job.sandbox_id, job.snapshot_id)
        finish(job, UploadStatus.FAILED)
        return
    finish(job, UploadStatus.DONE)
    logger.info("uploaded %s snapshot %s", job.sandbox_id, job.snapshot_id)


def upload_snapshot(job: UploadJob) -> None:
    """Copies every file a resume needs to the bucket, then the marker that says the copy is whole."""
    for path in snapshot_files(job.sandbox_id):
        upload_with_retries(job, path)
    send_complete_marker(job)


def upload_with_retries(job: UploadJob, path: str) -> None:
    """Copies one file to the bucket, continuing from the bytes Cloud Storage already kept."""
    for attempt in range(1, UPLOAD_ATTEMPTS + 1):
        try:
            send_file(job, path)
            return
        except UploadStopped:
            raise
        except Exception:
            if attempt == UPLOAD_ATTEMPTS:
                raise
            logger.warning("upload of %s failed (try %d of %d); continuing it", path, attempt, UPLOAD_ATTEMPTS)
        wait_before_retry(job)


def wait_before_retry(job: UploadJob) -> None:
    """Waits a little before the next try, giving up at once if the upload is stopped meanwhile."""
    if job.stop.wait(RETRY_DELAY_SECONDS):
        raise UploadStopped


# ---------------------------------------------------------------------------
# Names and paths
# ---------------------------------------------------------------------------

def bucket_name() -> str:
    """Gives the client's snapshot bucket from .env, or an empty string when uploads are off."""
    name = os.environ.get(BUCKET_ENV, "").strip()
    return name.removeprefix(GCS_PREFIX).rstrip("/")


def new_snapshot_id() -> str:
    """Makes a name for one pause's folder in the bucket; names sort oldest to newest."""
    stamp = datetime.now(timezone.utc).strftime(SNAPSHOT_ID_TIME_FORMAT)
    return f"{stamp}-{secrets.token_hex(SNAPSHOT_ID_RANDOM_BYTES)}"


def snapshot_files(sandbox_id: str) -> list[str]:
    """Lists the host files a resume needs: the VM's memory, its CPU state and its disk."""
    return [
        host_manager.vmstate_path(sandbox_id),
        host_manager.mem_path(sandbox_id),
        host_manager.disk_path(sandbox_id),
    ]


def object_name(job: UploadJob, file_name: str) -> str:
    """Gives where one file of this snapshot goes in the bucket."""
    return object_path(job.sandbox_id, job.snapshot_id, file_name)


def object_path(sandbox_id: str, snapshot_id: str, file_name: str) -> str:
    """Gives a file's name in the bucket: one folder per sandbox, one inside it per pause."""
    return f"{sandbox_id}/{snapshot_id}/{file_name}"


# ---------------------------------------------------------------------------
# Talking to Cloud Storage
# ---------------------------------------------------------------------------

@functools.cache
def storage_bucket() -> storage.Bucket:
    """Connects to the client's snapshot bucket as the VM's service account; made once, on first use."""
    return storage.Client().bucket(bucket_name())


def stored_size(name: str) -> int | None:
    """Gives how many bytes the bucket already has of one object, or None when the object is absent."""
    blob = storage_bucket().blob(name)
    if not blob.exists():
        return None
    blob.reload()
    return blob.size


def folder_is_complete(sandbox_id: str, snapshot_id: str) -> bool:
    """Checks the snapshot folder has the marker that means every file in it is whole."""
    return stored_size(object_path(sandbox_id, snapshot_id, COMPLETE_MARKER)) is not None


def send_file(job: UploadJob, path: str) -> None:
    """Sends one file from the byte Cloud Storage has already kept, skipping it when the copy is already full."""
    filename: str = os.path.basename(path)
    name: str = object_path(job.sandbox_id, job.snapshot_id, filename)
    size: int = os.path.getsize(path)
    if stored_size(name) == size:
        return
    send_gcs(job, path, filename, size)


def send_gcs(job: UploadJob, path: str, filename: str, size: int) -> None:
    """Sends one file with a Cloud Storage resumable session, asking after each chunk how far it got."""
    bucket = storage_bucket()
    name: str = object_path(job.sandbox_id, job.snapshot_id, filename)
    upload_url: str = (
        "https://storage.googleapis.com/upload/storage/v1/b/"
        f"{quote(bucket.name, safe='')}/o?uploadType=resumable"
    )
    row = db.get_sandbox(job.sandbox_id)
    saved: str | None = None
    if row.upload_snapshot_id == job.snapshot_id and row.upload_object == filename:
        saved = row.upload_session_url
    transport = bucket.client._http
    with open(path, "rb") as handle:
        reader = StoppableReader(handle, job)
        upload = ResumableUpload(upload_url, CHUNK_BYTES)
        restarted: bool = False
        if not (saved and session_still_there(upload, reader, saved, size, transport, filename)):
            upload = start_new_session(job, filename, name, size, transport, upload_url, reader)
            restarted = True
        while upload.bytes_uploaded < size:
            if job.stop.is_set():
                raise UploadStopped
            reader.seek(upload.bytes_uploaded)
            upload._stream = reader
            try:
                upload.transmit_next_chunk(transport)
            except UploadStopped:
                raise
            except Exception as error:
                if session_still_there(upload, reader, upload.resumable_url, size, transport, filename):
                    raise error
                if restarted:
                    raise error
                upload = start_new_session(job, filename, name, size, transport, upload_url, reader)
                restarted = True
                continue
            if upload.bytes_uploaded < size and not session_still_there(
                upload, reader, upload.resumable_url, size, transport, filename,
            ):
                if restarted:
                    raise ConnectionError(f"upload session for {filename} is gone")
                upload = start_new_session(job, filename, name, size, transport, upload_url, reader)
                restarted = True


def session_still_there(upload: ResumableUpload, reader: StoppableReader, session_url: str, size: int, transport, filename: str) -> bool:
    """Asks the saved session how many bytes it has kept. False means Cloud Storage has dropped that session."""
    upload._resumable_url = session_url
    upload._total_bytes = size
    upload._stream = reader
    try:
        upload.recover(transport)
        return True
    except Exception:
        logger.warning("upload session for %s is gone; sending that file again from byte 0", filename)
        return False


def start_new_session(job: UploadJob, filename: str, name: str, size: int, transport, upload_url: str, reader: StoppableReader) -> ResumableUpload:
    """Opens a new session for this file and stores its URL. The file is sent again from byte 0."""
    remember_session(job, filename, None)
    reader.seek(0)
    upload = ResumableUpload(upload_url, CHUNK_BYTES)
    upload.initiate(transport, reader, {"name": name}, UPLOAD_CONTENT_TYPE, total_bytes=size)
    remember_session(job, filename, upload.resumable_url)
    return upload


def send_complete_marker(job: UploadJob) -> None:
    """Writes the empty file that tells a restore this copy is whole; refuses if the upload was stopped."""
    if job.stop.is_set():
        raise UploadStopped
    storage_bucket().blob(object_name(job, COMPLETE_MARKER)).upload_from_string(b"")


# ---------------------------------------------------------------------------
# Deleting bucket copies (6b), when a sandbox is deleted for good
# ---------------------------------------------------------------------------

def delete_bucket_copies(sandbox_id: str) -> None:
    """Deletes every bucket copy of a sandbox's snapshots, so it stops costing storage; does nothing without a bucket."""
    if not bucket_name():
        return
    for blob in storage_bucket().list_blobs(prefix=f"{sandbox_id}/"):
        blob.delete()
