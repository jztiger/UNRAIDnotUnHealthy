"""Guards for the host bind mounts in unraid-template.xml and the exporter run scripts.

Background (diagnosed 2026-10-19): the container used to bind the host root
(`/` -> /rootfs) and Docker's data root (`/var/lib/docker`). Both contain
Docker's own data root, so Docker gave them rslave propagation and the
container's setup mounts leaked into the HOST mount namespace. Every container
recreated afterwards then died in runc with
"error jailing process inside rootfs: mount .../sys ... invalid argument".

These tests make sure that never comes back:
  * no bind source is `/`, `/var/lib/docker`, or anything under it except the
    single narrow, read-only `/var/lib/docker/image` dir cAdvisor needs for
    container-id -> rw-layer lookups;
  * the legacy <Data> block and the <Config Type="Path"> entries stay in sync
    (Unraid reads <Config>; humans read <Data>);
  * node_exporter's mount-point exclude keeps the bound host paths
    (/boot, /mnt/*) and drops the unbound ones (which would otherwise statfs
    the container's own filesystem under /rootfs and report nonsense);
  * cAdvisor's per-container disk-usage walk stays disabled (it needs
    /var/lib/docker/containers, which is no longer bound).
"""
import re
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "unraid-template.xml"
NODE_EXPORTER_RUN = ROOT / "rootfs/etc/s6-overlay/s6-rc.d/node_exporter/run"
CADVISOR_RUN = ROOT / "rootfs/etc/s6-overlay/s6-rc.d/cadvisor/run"

DOCKER_ROOT = "/var/lib/docker"
ALLOWED_UNDER_DOCKER_ROOT = {"/var/lib/docker/image"}


def _template():
    return ET.parse(TEMPLATE).getroot()


def _config_paths(root):
    out = set()
    for c in root.findall("Config"):
        if c.get("Type") != "Path":
            continue
        host = (c.text or "").strip() or c.get("Default")
        out.add((host, c.get("Target"), c.get("Mode")))
    return out


def _data_volumes(root):
    return {
        (v.findtext("HostDir"), v.findtext("ContainerDir"), v.findtext("Mode"))
        for v in root.findall("Data/Volume")
    }


def _bind_sources(root):
    return {h for h, _, _ in _config_paths(root)} | {h for h, _, _ in _data_volumes(root)}


def test_no_bind_of_host_root_or_docker_data_root():
    sources = _bind_sources(_template())
    assert "/" not in sources, "binding the host root leaks mounts into the host namespace"
    assert DOCKER_ROOT not in sources, "binding the docker data root leaks mounts into the host namespace"
    for src in sources:
        if src == DOCKER_ROOT or src.startswith(DOCKER_ROOT + "/"):
            assert src in ALLOWED_UNDER_DOCKER_ROOT, f"unexpected bind under the docker data root: {src}"


def test_docker_image_dir_bind_is_read_only():
    paths = {h: (t, m) for h, t, m in _config_paths(_template())}
    assert "/var/lib/docker/image" in paths, "cAdvisor needs /var/lib/docker/image for rw-layer lookups"
    target, mode = paths["/var/lib/docker/image"]
    assert target == "/rootfs/var/lib/docker/image"
    assert mode == "ro"


def test_rootfs_subtree_binds():
    """cAdvisor only reads /rootfs/proc if it exists (that is how it decides it
    is not in the host namespace); node_exporter statfs()es /rootfs/<mountpoint>."""
    by_target = {t: (h, m) for h, t, m in _config_paths(_template())}
    assert "/rootfs" not in by_target, "the whole host root must not be bound"
    for host, target in (("/proc", "/rootfs/proc"), ("/mnt", "/rootfs/mnt"), ("/boot", "/rootfs/boot")):
        assert by_target.get(target) == (host, "ro"), f"{host} -> {target} (ro) missing"


def test_data_block_matches_path_configs():
    root = _template()
    assert _data_volumes(root) == _config_paths(root)


def test_extra_params_share_host_cgroup_namespace():
    """cgroup v2 (Unraid 7 default): with a private cgroup namespace cAdvisor only
    sees the root cgroup, so every per-container panel is empty."""
    extra = (_template().findtext("ExtraParams") or "").split()
    assert "--cgroupns=host" in extra


def _node_exporter_exclude_regex():
    text = NODE_EXPORTER_RUN.read_text()
    m = re.search(r"--collector\.filesystem\.mount-points-exclude='([^']+)'", text)
    assert m, "mount-points-exclude flag not found in node_exporter run script"
    return re.compile(m.group(1))


def test_node_exporter_exclude_keeps_bound_mounts():
    rx = _node_exporter_exclude_regex()
    for keep in ("/boot", "/mnt/disk1", "/mnt/disk14", "/mnt/cache", "/mnt/cachetwo",
                 "/mnt/user", "/mnt/user0", "/mnt/disks", "/mnt/remotes/nas"):
        assert not rx.search(keep), f"{keep} must be exported"


def test_node_exporter_exclude_drops_unbound_mounts():
    rx = _node_exporter_exclude_regex()
    for drop in ("/", "/mnt", "/dev", "/dev/shm", "/proc", "/sys", "/sys/fs/cgroup", "/run",
                 "/run/user/0", "/usr", "/lib/firmware", "/var/log", "/var/lib/docker",
                 "/var/lib/docker/btrfs", "/etc/libvirt", "/tmp", "/hugetlbfs"):
        assert rx.search(drop), f"{drop} is not bound under /rootfs and must be excluded"


def test_cadvisor_disk_usage_metrics_disabled():
    text = CADVISOR_RUN.read_text()
    m = re.search(r"-disable_metrics=([\w,]+)", text)
    assert m, "cadvisor must pass -disable_metrics"
    disabled = set(m.group(1).split(","))
    assert "disk" in disabled, "container disk-usage walk needs /var/lib/docker/containers, which is not bound"
    # the upstream defaults must stay disabled too (tcp/udp/process are expensive)
    assert {"tcp", "udp", "advtcp", "process", "sched"} <= disabled
    assert "diskIO" not in disabled, "block I/O counters come from cgroups and must stay on"
