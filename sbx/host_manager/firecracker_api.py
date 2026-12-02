"""Calls to Firecracker's HTTP API, over the socket file each sandbox's Firecracker opens.

Each function sends one of the curl calls from steps 1c (boot) and 4a (snapshots).
"""

from __future__ import annotations

import httpx

from host_manager import config, paths


def firecracker_client(sandbox_id: str) -> httpx.Client:
    """Gives an HTTP client that talks to the sandbox's Firecracker through its socket file."""
    transport = httpx.HTTPTransport(uds=paths.socket_path(sandbox_id))
    return httpx.Client(transport=transport, base_url="http://localhost", timeout=config.SNAPSHOT_HTTP_TIMEOUT)


def raise_if_rejected(response: httpx.Response, method: str, path: str) -> None:
    """Raises RuntimeError with Firecracker's own message if it refused a call."""
    if response.is_error:
        raise RuntimeError(
            f"Firecracker rejected {method} {path} ({response.status_code}): {response.text}"
        )


def firecracker_put(client: httpx.Client, path: str, body: dict) -> None:
    """Sends one PUT to Firecracker, raising RuntimeError if it's refused."""
    raise_if_rejected(client.put(path, json=body), "PUT", path)


def firecracker_patch(client: httpx.Client, path: str, body: dict) -> None:
    """Sends one PATCH to Firecracker, raising RuntimeError if it's refused."""
    raise_if_rejected(client.patch(path, json=body), "PATCH", path)


# --- booting a new VM -----------------------------------------------------------

def set_boot_source(client: httpx.Client) -> None:
    """Tells Firecracker which kernel to boot and with which options."""
    firecracker_put(client, "/boot-source", {
        "kernel_image_path": config.KERNEL_PATH,
        "boot_args": config.BOOT_ARGS,
    })


def attach_root_drive(client: httpx.Client, sandbox_id: str) -> None:
    """Attaches the sandbox's disk image as the VM's writable root drive."""
    firecracker_put(client, "/drives/rootfs", {
        "drive_id": "rootfs",
        "path_on_host": paths.disk_path(sandbox_id),
        "is_root_device": True,
        "is_read_only": False,
    })


def set_machine_config(client: httpx.Client) -> None:
    """Sets the VM's number of vCPUs and amount of memory."""
    firecracker_put(client, "/machine-config", {
        "vcpu_count": config.VCPU_COUNT,
        "mem_size_mib": config.MEMORY_MIB,
    })


def attach_network(client: httpx.Client) -> None:
    """Connects the VM's network card to tap0 in its namespace."""
    firecracker_put(client, "/network-interfaces/eth0", {
        "iface_id": "eth0",
        "guest_mac": config.GUEST_MAC,
        "host_dev_name": config.TAP_DEVICE,
    })


def start_instance(client: httpx.Client) -> None:
    """Boots the VM (only works after the four setup calls)."""
    firecracker_put(client, "/actions", {"action_type": "InstanceStart"})


def configure_and_boot_vm(sandbox_id: str) -> None:
    """Sends Firecracker the four setup calls, then boots the VM."""
    with firecracker_client(sandbox_id) as client:
        set_boot_source(client)
        attach_root_drive(client, sandbox_id)
        set_machine_config(client)
        attach_network(client)
        start_instance(client)


# --- snapshots ------------------------------------------------------------------

def freeze_vm(client: httpx.Client) -> None:
    """Stops the VM's CPUs so nothing changes while the snapshot is taken."""
    firecracker_patch(client, "/vm", {"state": "Paused"})


def unfreeze_vm(client: httpx.Client) -> None:
    """Starts the VM's CPUs again after a freeze."""
    firecracker_patch(client, "/vm", {"state": "Resumed"})


def create_snapshot(client: httpx.Client, sandbox_id: str) -> None:
    """Asks Firecracker to save the frozen VM's state and memory into snap/."""
    firecracker_put(client, "/snapshot/create", {
        "snapshot_type": "Full",
        "snapshot_path": paths.vmstate_path(sandbox_id),
        "mem_file_path": paths.mem_path(sandbox_id),
    })


def load_snapshot(client: httpx.Client, sandbox_id: str) -> None:
    """Asks Firecracker to restore the VM from snap/ and start it running."""
    firecracker_put(client, "/snapshot/load", {
        "snapshot_path": paths.vmstate_path(sandbox_id),
        "mem_backend": {"backend_type": "File", "backend_path": paths.mem_path(sandbox_id)},
        "resume_vm": True,
    })


def restore_vm(sandbox_id: str) -> None:
    """Loads the sandbox's snapshot into its newly started Firecracker."""
    with firecracker_client(sandbox_id) as client:
        load_snapshot(client, sandbox_id)
