"""Every path and number the host manager depends on, so nothing is hidden inside a function.

Other modules read these as config.NAME at call time, so a test can change one value in one place.
Paths can also be overridden with environment variables.
"""

from __future__ import annotations

import os


def default_fc_dir() -> str:
    """Finds the ~/fc folder that holds the kernel and base image, even when run with sudo."""
    if "SBX_FC_DIR" in os.environ:
        return os.environ["SBX_FC_DIR"]
    real_user = os.environ.get("SUDO_USER", "")
    real_home = os.path.expanduser(f"~{real_user}")
    return f"{real_home}/fc"


SBX_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # sbx/, the folder above this package
SCRIPTS_DIR = f"{SBX_ROOT}/scripts"

FC_DIR = default_fc_dir()
KERNEL_PATH = f"{FC_DIR}/vmlinux"
BASE_IMAGE_PATH = f"{FC_DIR}/rootfs.ext4"

SANDBOXES_ROOT = os.environ.get("SBX_ROOT", "/var/sbx")
CGROUP_ROOT = os.environ.get("SBX_CGROUP_ROOT", "/sys/fs/cgroup/sandboxes")
NETNS_DIR = "/run/netns"   # where `ip netns` keeps namespaces; wiped by a reboot, like the cgroups

MIN_SANDBOX_NUMBER = 1
MAX_SANDBOX_NUMBER = 250          # 10.201.0.<N> must be a valid last octet

# VM settings (the same values we sent by hand with curl in step 1c)
BOOT_ARGS = "console=ttyS0 reboot=k panic=1 pci=off"
VCPU_COUNT = 2
MEMORY_MIB = 1024
GUEST_MAC = "06:00:AC:10:00:02"   # makes the test image use 172.16.0.2
TAP_DEVICE = "tap0"               # same name in every namespace (see 1d)

GUEST_AGENT_PORT = 49983          # same port as E2B's envd (see 1e)

# How long to wait for things (seconds)
SOCKET_WAIT_TIMEOUT = 5.0
SOCKET_POLL_INTERVAL = 0.05
HEALTH_WAIT_TIMEOUT = 30.0
HEALTH_POLL_INTERVAL = 0.2
HEALTH_HTTP_TIMEOUT = 1.0         # one /health check; no answer this fast means not up yet
PROCESS_EXIT_TIMEOUT = 5.0
PROCESS_EXIT_POLL_INTERVAL = 0.05
EXEC_HTTP_MARGIN = 30.0           # extra HTTP time on top of a command's own timeout
SNAPSHOT_HTTP_TIMEOUT = 60.0      # snapshot/create took 9.2s in 4a; httpx's default 5s would cut it off
SYNC_TIMEOUT = 60                 # seconds the guest gets to write its cached files to disk before a pause
CLOCK_HTTP_TIMEOUT = 5.0          # setting the guest clock is instant; anything slower means it's stuck

BYTES_PER_MIB = 1024 * 1024
