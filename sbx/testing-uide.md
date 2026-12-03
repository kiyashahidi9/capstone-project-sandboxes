# Testing guide: resume a snapshot copy

This file is for this branch only. Run it on the sandbox host (`sbx-node-1`), against its real `SNAPSHOT_BUCKET` and a real Firecracker microVM. A laptop pytest run cannot do this. It uses a fake bucket and does not open `/dev/kvm`.

Allow about 30 minutes. `mem` is the guest RAM, so one pause uploads a few gigabytes. Use a sandbox you create here and delete it at the end. Do not point this at a sandbox a person is using.

Tick each `- [ ]`. If a command does not print what its comment says, stop and write down the command and the output.

## What this branch changes

A paused sandbox is copied to Cloud Storage so it can be restored after the copy on the host is lost. The copy is three files, in order: `vmstate`, `mem`, and `rootfs.ext4`. An empty object named `complete` is written last. A restore trusts a folder only when `complete` is there.

```text
gs://<SNAPSHOT_BUCKET>/<sandbox_id>/<snapshot_id>/vmstate
gs://<SNAPSHOT_BUCKET>/<sandbox_id>/<snapshot_id>/mem
gs://<SNAPSHOT_BUCKET>/<sandbox_id>/<snapshot_id>/rootfs.ext4
gs://<SNAPSHOT_BUCKET>/<sandbox_id>/<snapshot_id>/complete
```

On the host:

```text
/var/sbx/<sandbox_id>/snap/vmstate
/var/sbx/<sandbox_id>/snap/mem
/var/sbx/<sandbox_id>/rootfs.ext4
```

A download writes each file to the same path plus `.part` until all three have arrived, then renames them into place.

An upload stores one Cloud Storage session URL, plus the folder id and the file name (`upload_snapshot_id`, `upload_object`, `upload_session_url`). No chunk number is stored. After each chunk, and again after a restart, the host asks that session how many bytes were kept and continues from there. Cloud Storage does not show an object until its last chunk succeeds. A dead session (about a week with no activity) sends that one file again from byte 0 into the same folder. Resuming the microVM clears the session, because the guest then writes the disk.

A download stores one byte offset (`download_snapshot_id`, `download_object`, `download_offset`). The offset is updated only after the chunk is flushed to disk. A later try cuts a longer `.part` back to that offset. When the file reaches full size, its CRC32C must match the object or the `.part` is deleted and the offset returns to 0.

## 0. On the host

SSH to the VM, then paste this once. Paste it again after a reconnect.

```bash
cd ~/capstone-project-sandboxes/sbx
KEY=$(sudo grep '^SANDBOX_ADMIN_KEY=' ../.env | cut -d= -f2-)
BUCKET=$(sudo grep '^SNAPSHOT_BUCKET=' ../.env | cut -d= -f2-)
API=localhost:8000
api()   { curl -s -H "Authorization: Bearer $KEY" "$@"; }
new()   { api -X POST $API/sandboxes | jq -r .id; }
pause() { api -X POST $API/sandboxes/$ID/pause | jq -c '{state}'; }
get()   { api "$API/sandboxes/$ID/files?path=$1"; echo; }
put()   { api -X PUT "$API/sandboxes/$ID/files?path=$1" --data-binary "$2" | jq -c .; }
col()   { sudo .venv/bin/python -c "import sqlite3, sys; print(sqlite3.connect('/var/sbx/state.db').execute('SELECT '+sys.argv[2]+' FROM sandboxes WHERE id = ?', (sys.argv[1],)).fetchone()[0])" $ID "$1"; }
row()   { sudo .venv/bin/python -c "import sqlite3, sys; c=sqlite3.connect('/var/sbx/state.db'); c.row_factory=sqlite3.Row; r=c.execute('SELECT upload_status, upload_snapshot_id, upload_object, upload_session_url IS NOT NULL AS has_url, download_snapshot_id, download_object, download_offset FROM sandboxes WHERE id=?', (sys.argv[1],)).fetchone(); print(dict(r) if r else None)" $ID; }
wait_upload() { for i in $(seq 60); do [ "$(col upload_status)" = done ] && break; sleep 5; done; col upload_status; }
until_mem() { for i in $(seq 60); do [ "$(col upload_object)" = mem ] && break; sleep 2; done; col upload_object; }
```

- [ ] `echo $BUCKET` prints a `gs://` bucket. If it is empty, uploads are off and this test cannot run.
- [ ] `systemctl is-active sbx-api` prints `active`.

Host unit tests, including the seven that start real microVMs. They run only as root when `/dev/kvm` exists, which is this machine. They skip on a laptop.

```bash
sudo systemctl stop sbx-api
sudo .venv/bin/pytest -q
sudo systemctl start sbx-api
until curl -s -o /dev/null $API/sandboxes; do sleep 1; done
```

- [ ] pytest prints no `failed` and no `skipped`.

## 1. An upload continues after the API is killed

Create a sandbox, pause it, and kill the API while `mem` is the file being sent. `vmstate` is small, so it finishes first and becomes a real object. `mem` does not exist as an object until its last chunk. The saved folder id is the proof of which copy is in progress.

```bash
ID=$(new)
put /root/notes.txt 'resume-upload'
pause                                              # {"state":"paused"}
until_mem                                          # mem
SNAP=$(col upload_snapshot_id)
echo "$SNAP"
gcloud storage objects describe $BUCKET/$ID/$SNAP/vmstate --format='value(generation)'
```

- [ ] `until_mem` prints `mem`.
- [ ] `SNAP` is a timestamp-looking folder name, not empty.
- [ ] The `describe` command prints a generation number. Write it down as G.

```bash
sudo systemctl kill -s SIGKILL sbx-api             # crash. systemd starts the service again
until curl -s -o /dev/null $API/sandboxes; do sleep 1; done
row
```

- [ ] After the service answers, `upload_snapshot_id` is still `$SNAP` while `upload_status` is `uploading` or `pending`. A crash did not mint a second folder.
- [ ] `has_url` is `1` while the status is not yet `done`.

```bash
wait_upload                                        # done
gcloud storage ls $BUCKET/$ID/                     # one folder, and its name contains $SNAP
gcloud storage objects describe $BUCKET/$ID/$SNAP/vmstate --format='value(generation)'
gcloud storage ls $BUCKET/$ID/$SNAP/               # complete, mem, rootfs.ext4, vmstate
```

- [ ] `wait_upload` prints `done`.
- [ ] `gcloud storage ls $BUCKET/$ID/` shows one folder, and that folder is `$SNAP`.
- [ ] The generation is still G. `vmstate` was not uploaded a second time.
- [ ] The folder contains `complete`.

## 2. Resuming the microVM drops the session

A second pause must not continue the cancelled session. The guest writes the disk after resume, so that copy is no longer valid.

```bash
ID=$(new)
pause                                              # {"state":"paused"}
until_mem                                          # mem
OLD=$(col upload_snapshot_id)
get /root/notes.txt                                # this resumes the VM and cancels the upload
row                                                # upload_snapshot_id is None, has_url is 0
pause                                              # {"state":"paused"}
wait_upload                                        # done
gcloud storage ls $BUCKET/$ID/ | grep complete
```

- [ ] After `get`, the session columns are empty.
- [ ] After `wait_upload`, the folder that contains `complete` does not contain `$OLD`.

`notes.txt` was never written in this sandbox, so `get` may 404. That still resumes the VM. The check is the session row and the folder name, not the file body.

## 3. A download continues after the API is killed

Pause, wait until the bucket copy is finished, delete the local snapshot, and start a read. The read downloads the snapshot before it resumes the microVM. Kill the API once a `.part` file and a saved offset exist.

```bash
ID=$(new)
put /root/notes.txt 'from the bucket'
pause                                              # {"state":"paused"}
wait_upload                                        # done
sudo rm -rf /var/sbx/$ID/snap /var/sbx/$ID/rootfs.ext4
get /root/notes.txt > /tmp/resume-get.out &
for i in $(seq 30); do
  [ -n "$(sudo find /var/sbx/$ID -name '*.part' -print -quit)" ] && break
  sleep 1
done
sudo find /var/sbx/$ID -name '*.part' -printf '%s %p\n'
row
```

- [ ] A `.part` file is listed.
- [ ] `download_offset` is a number greater than 0, or the download already finished and `get` printed `from the bucket`. If it already finished, repeat this part once. The kill has to land while a `.part` file exists.

```bash
PART=$(sudo find /var/sbx/$ID -name '*.part' -print -quit)
sudo dd if=/dev/zero bs=1024 count=4 >> "$PART"    # extra bytes past the saved offset
sudo systemctl kill -s SIGKILL sbx-api
until curl -s -o /dev/null $API/sandboxes; do sleep 1; done
get /root/notes.txt                                # from the bucket
sudo find /var/sbx/$ID -name '*.part' -print
```

- [ ] `get` prints `from the bucket`.
- [ ] No `.part` file remains. The extra bytes were cut off, the rest was fetched, and the checksum matched.

## 4. A bad checksum does not become the live snapshot

Use a new sandbox. Build a finished `.part` that is the right length and the wrong bytes, and set the offset to that length. The resume must reject it.

```bash
ID=$(new)
put /root/notes.txt 'good copy'
pause
wait_upload
SNAP=$(gcloud storage ls $BUCKET/$ID/ | grep -o '[0-9]\{8\}T[0-9]\{6\}Z-[0-9a-f]*' | head -1)
sudo rm -rf /var/sbx/$ID/snap /var/sbx/$ID/rootfs.ext4
sudo mkdir -p /var/sbx/$ID/snap
SIZE=$(gcloud storage objects describe $BUCKET/$ID/$SNAP/vmstate --format='value(size)')
sudo python3 -c "open('/var/sbx/$ID/snap/vmstate.part','wb').write(b'x'*int('$SIZE'))"
sudo .venv/bin/python -c "import sqlite3,sys; c=sqlite3.connect('/var/sbx/state.db'); c.execute(\"UPDATE sandboxes SET download_snapshot_id=?, download_object='vmstate', download_offset=? WHERE id=?\", (sys.argv[1], int(sys.argv[2]), sys.argv[3])); c.commit()" $SNAP $SIZE $ID
get /root/notes.txt; echo                           # detail says the resume failed
sudo journalctl -u sbx-api --since '2 min ago' | grep -F "checksum mismatch" || true
```

- [ ] `get` does not print `good copy`.
- [ ] The journal contains `checksum mismatch for vmstate`.
- [ ] `/var/sbx/$ID/snap/vmstate` does not exist. The bad `.part` was not renamed into place.

## 5. Cleanup

```bash
api -X DELETE $API/sandboxes/$ID; echo            # {"ok":true}
gcloud storage ls $BUCKET/$ID/                     # matched no objects
```

- [ ] The sandbox row is gone from the API and its bucket folder is gone.

Delete any earlier `$ID` from parts 1–3 the same way if those sandboxes are still paused.
