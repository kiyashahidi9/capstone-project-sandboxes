"""
A fake gcloud and git for running the real host installer with no Google Cloud project
gcloud answers every call the installer makes; the VM is a folder, so files the installer writes there can be read back
git passes everything to the real git except `ls-remote`, which answers from FAKE_TAGS
"""

import os
import shutil
import stat
from pathlib import Path

REAL_GIT = shutil.which("git")
VM_COMMIT = "f" * 40      # the commit the fake VM's repo reports after a checkout

FAKE_GCLOUD = r'''#!/usr/bin/env bash
# the fake VM's files live under $FAKE_VM; every call is logged, one per line
printf '%s\n' "$*" >> "$FAKE_LOG"
case "$1 $2" in
  "auth list") [[ -n $FAKE_LOGGED_OUT ]] || echo dev@example.com ;;
  "config get-value") echo "${CLOUDSDK_CORE_PROJECT:-${FAKE_PROJECT:-proj}}" ;;
  "billing projects") echo "${FAKE_BILLING:-True}" ;;
  "compute instances")
    if [[ $3 == describe && $* == *serviceAccounts* ]]; then echo "sbx-host@${CLOUDSDK_CORE_PROJECT:-${FAKE_PROJECT:-proj}}.iam.gserviceaccount.com"; fi ;;
  "compute ssh")
    for arg in "$@"; do [[ $arg == --command=* ]] && command=${arg#--command=}; done
    printf 'ssh: %s\n' "${command//$'\n'/ }" >> "$FAKE_LOG"
    case $command in
      whoami) echo sbx ;;
      *"tar -xzf - -C "*)
        target=${command#*-C }
        mkdir -p "$FAKE_VM$target"; tar -xzf - -C "$FAKE_VM$target" ;;
      *"umask 077 && cat > "*)
        target=${command#*cat > }; target=${target%\'*}
        mkdir -p "$FAKE_VM$(dirname "$target")"; cat > "$FAKE_VM$target" ;;
      *"sudo test -f "*) test -f "$FAKE_VM${command#*sudo test -f }" ;;
      *"sudo test -d "*) test -d "$FAKE_VM${command#*sudo test -d }" ;;
      *"grep"*"SANDBOX_ADMIN_KEY"*) grep '^SANDBOX_ADMIN_KEY=' "$FAKE_VM/home/sbx/capstone-project-sandboxes/.env" ;;
      *"rev-parse HEAD"*) if [[ -f $FAKE_VM/checked-out ]]; then echo "$FAKE_VM_COMMIT"; fi ;;
      *"checkout -q"*)
        # git refuses `fetch --tags` when a tag the VM has moved on GitHub
        if [[ -n $FAKE_CHECKOUT_FAILS || ( -n $FAKE_TAG_MOVED && $command == *"fetch -q --tags"* ) ]]; then exit 1; fi
        touch "$FAKE_VM/checked-out" ;;
      *"curl"*) echo 401 ;;
    esac ;;
esac
'''

FAKE_GIT = r'''#!/usr/bin/env bash
if [[ $1 == ls-remote ]]; then
  printf 'git %s\n' "$*" >> "$FAKE_LOG"
  for tag in $FAKE_TAGS; do [[ " $* " == *" refs/tags/$tag "* ]] && exit 0; done
  exit 2
fi
exec "$REAL_GIT" "$@"
'''


# what the installer and the fake gcloud run, for a PATH without git
TOOLS = ("bash", "cat", "dirname", "env", "grep", "mkdir", "openssl", "sleep", "touch")


def fake_host(tmp_path: Path, tags: str = "", with_gcloud: bool = True, with_git: bool = True, **settings: str) -> dict[str, str]:
    """The environment for running the installer against the fake: a bin folder first on PATH, and the FAKE_* settings."""
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    scripts = {"git": FAKE_GIT} if with_git else {}
    if with_gcloud:
        scripts["gcloud"] = FAKE_GCLOUD
    for name, text in scripts.items():
        path = bin_dir / name
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    (tmp_path / "vm").mkdir(exist_ok=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith(("SANDBOX_", "FAKE_", "ZONE", "VM_NAME"))}
    env.update(
        PATH=f"{bin_dir}:/usr/bin:/bin" if with_git else f"{bin_dir}:{tools_without_git(tmp_path)}",
        HOME=str(tmp_path / "home"),
        REAL_GIT=REAL_GIT,
        FAKE_LOG=str(tmp_path / "gcloud.log"),
        FAKE_VM=str(tmp_path / "vm"),
        FAKE_VM_COMMIT=VM_COMMIT,
        FAKE_TAGS=tags,
        **{f"FAKE_{name.upper()}": value for name, value in settings.items()},
    )
    return env


def tools_without_git(tmp_path: Path) -> Path:
    """A folder of links to the few tools the installer needs, and no git."""
    folder = tmp_path / "tools"
    folder.mkdir(exist_ok=True)
    for name in TOOLS:
        (folder / name).symlink_to(shutil.which(name))
    return folder


def put_env_on_vm(tmp_path: Path, admin_key: str) -> None:
    """Gives the fake VM the .env of an earlier install."""
    env_file = tmp_path / "vm" / "home" / "sbx" / "capstone-project-sandboxes" / ".env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(f"SANDBOX_ADMIN_KEY={admin_key}\nAGENT_CMD=x\n")
    (tmp_path / "vm" / "opt" / "agents").mkdir(parents=True, exist_ok=True)
    (tmp_path / "vm" / "opt" / "agents" / "secrets.env").write_text("OPENAI_API_KEY=k\n")


def log(tmp_path: Path) -> list[str]:
    path = tmp_path / "gcloud.log"
    return path.read_text().splitlines() if path.exists() else []
