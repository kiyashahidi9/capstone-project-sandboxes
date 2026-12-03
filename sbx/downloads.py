"""Download a paused sandbox's snapshot from the bucket when the copy on the host is gone (Build Plan 7b).

A restore takes the newest folder that has the empty `complete` file. Each file is fetched in
chunks into a `.part` file. A chunk is flushed to disk before its end byte is saved on the
sandbox row, so the database is never ahead of the disk. The next try cuts the file back to
that byte and asks Cloud Storage for the rest.

A newer finished snapshot is not appended onto an older partial. The partials are thrown out
and the download starts at byte 0.
"""
from __future__ import annotations

import io
import logging
import os
import time

import host_manager
import uploads
from api import db


logger = logging.getLogger(__name__)


def restore_from_bucket(sandbox_id: str) -> None:
    """Downloads the sandbox's newest whole snapshot from the bucket; does nothing if there's none."""
    snapshot_id = newest_complete_snapshot(sandbox_id)
    if snapshot_id is None:
        return
    row = db.get_sandbox(sandbox_id)
    if row.download_snapshot_id not in (None, snapshot_id):
        remove_partials(sandbox_id)
        db.set_download_progress(sandbox_id, None, None, None)
    started: float = time.monotonic()
    download_snapshot(sandbox_id, snapshot_id)
    logger.warning("restored %s from bucket snapshot %s in %.1f s",
                   sandbox_id, snapshot_id, time.monotonic() - started)


def download_snapshot(sandbox_id: str, snapshot_id: str) -> None:
    """Downloads all three files of one bucket snapshot to where a paused sandbox keeps them."""
    os.makedirs(host_manager.snapshot_dir(sandbox_id), exist_ok=True)
    paths: list[str] = uploads.snapshot_files(sandbox_id)
    for path in paths:
        download_file(sandbox_id, snapshot_id, path)
    move_downloads_into_place(paths)


def has_complete_copy(sandbox_id: str) -> bool:
    """Checks whether the bucket holds a whole snapshot of the sandbox, so it can still be restored."""
    return newest_complete_snapshot(sandbox_id) is not None


def newest_complete_snapshot(sandbox_id: str) -> str | None:
    """Gives the newest of the sandbox's whole bucket copies, or None (always None without a bucket)."""
    if not uploads.bucket_name():
        return None
    snapshot_ids = complete_snapshot_ids(sandbox_id)
    return max(snapshot_ids) if snapshot_ids else None   # names start with the time, so the highest is newest


def complete_snapshot_ids(sandbox_id: str) -> list[str]:
    """Lists the sandbox's bucket folders that hold the complete marker, so every file in them is whole."""
    prefix: str = f"{sandbox_id}/"
    ending: str = f"/{uploads.COMPLETE_MARKER}"
    return [
        blob.name.removeprefix(prefix).removesuffix(ending)
        for blob in uploads.storage_bucket().list_blobs(prefix=prefix)
        if blob.name.endswith(ending)
    ]


def download_file(sandbox_id: str, snapshot_id: str, path: str) -> None:
    """Downloads one snapshot file in chunks, saving the end byte only after that chunk is on disk."""
    filename: str = os.path.basename(path)
    part: str = path + uploads.PARTIAL_SUFFIX
    name: str = uploads.object_path(sandbox_id, snapshot_id, filename)
    total: int | None = uploads.stored_size(name)
    if total is None:
        raise FileNotFoundError(name)
    offset: int = resume_offset(sandbox_id, snapshot_id, filename, part)
    db.set_download_progress(sandbox_id, snapshot_id, filename, offset)
    blob = uploads.storage_bucket().blob(name)
    mode: str = "rb+" if offset else "wb"
    with open(part, mode) as handle:
        while offset < total:
            end: int = min(offset + uploads.CHUNK_BYTES, total) - 1
            data: bytes = read_range(blob, offset, end)
            handle.seek(offset)
            written: int = handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            offset += written
            db.set_download_progress(sandbox_id, snapshot_id, filename, offset)


def resume_offset(sandbox_id: str, snapshot_id: str, filename: str, part: str) -> int:
    """Gives the byte to continue from, cutting off anything past the last byte saved in the database."""
    row = db.get_sandbox(sandbox_id)
    if row.download_snapshot_id != snapshot_id or row.download_object != filename:
        if os.path.exists(part):
            os.remove(part)
        return 0
    offset: int = row.download_offset or 0
    if offset <= 0 or not os.path.exists(part):
        if os.path.exists(part) and offset <= 0:
            os.remove(part)
        return 0
    size: int = os.path.getsize(part)
    if size < offset:
        os.remove(part)
        return 0
    if size > offset:
        with open(part, "rb+") as handle:
            handle.truncate(offset)
            handle.flush()
            os.fsync(handle.fileno())
    return offset


def read_range(blob, start: int, end: int) -> bytes:
    """Reads one inclusive byte range from a bucket object."""
    download_range = getattr(blob, "download_range", None)
    if download_range is not None:
        return download_range(start, end)
    buffer = io.BytesIO()
    blob.download_to_file(buffer, start=start, end=end, checksum=None)
    return buffer.getvalue()


def remove_partials(sandbox_id: str) -> None:
    """Deletes half-downloaded files so a different snapshot cannot be mixed in with them."""
    for path in uploads.snapshot_files(sandbox_id):
        part: str = path + uploads.PARTIAL_SUFFIX
        if os.path.exists(part):
            os.remove(part)


def move_downloads_into_place(paths: list[str]) -> None:
    """Gives the downloaded files their real names, only once all of them arrived, so two snapshots never mix."""
    for path in paths:
        os.replace(path + uploads.PARTIAL_SUFFIX, path)
