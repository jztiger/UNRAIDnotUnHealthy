# UNRAIDnotUnHealthy

A single-container, all-in-one Prometheus + Grafana monitoring stack for
[Unraid](https://unraid.net). One install, one port, comprehensive
dashboards covering system, disks/SMART, Docker containers, GPU, and IPMI.

> If your Unraid box is healthy, this dashboard tells you so.
> If it isn't, this dashboard tells you *exactly* what's wrong.

## What's inside

A single Docker image bundles everything, supervised by
[s6-overlay](https://github.com/just-containers/s6-overlay):

| Component                | Purpose                                           |
| ------------------------ | ------------------------------------------------- |
| Prometheus               | Time-series database + scraper                    |
| Grafana                  | Dashboards (pre-provisioned)                      |
| Loki                     | Log store (queried alongside metrics in Grafana)  |
| Grafana Alloy            | Log collector — Docker containers + host syslog   |
| `node_exporter`          | CPU, RAM, network, filesystems, host temps        |
| `cadvisor`               | Per-container CPU/RAM/network/IO                  |
| `smartctl_exporter`      | Per-disk SMART attributes, temps, spinup state    |
| `nvidia_gpu_exporter`    | NVIDIA GPU utilisation, VRAM, temp, power         |
| `ipmi_exporter`          | Motherboard sensors, fan RPM, power supply health |
| `ups-modbus-exporter`    | APC Smart-UPS load, in/out voltage, battery, runtime (Modbus TCP) |
| `acinfinity-exporter`    | AC Infinity Controller 69 Pro closet temp/humidity/VPD + per-port fan power (AC Infinity cloud API) |

All exporters bind to `127.0.0.1`. Grafana (port `3000`) is exposed; Prometheus
(port `9090`) is also reachable when remote-write auth is configured, so the
Raspberry Pi closet collector can push UP-Sense metrics (see **Closet collector
(Raspberry Pi)** below).

## Quick start (Unraid)

1. Add the template via Community Apps (or import `unraid-template.xml`).
2. Set the host paths in the template (see **Required mounts** below).
3. Apply. Open `http://<tower-ip>:3000` — default login `admin / admin`.
4. The bundled dashboards land in the **UNRAIDnotUnHealthy** folder automatically.

### Required mounts

| Host path           | Container path           | Why                                   |
| ------------------- | ------------------------ | ------------------------------------- |
| `/mnt`              | `/rootfs/mnt` (ro)       | node_exporter filesystem stats (array, pools, /mnt/user) |
| `/boot`             | `/rootfs/boot` (ro)      | node_exporter filesystem stats (flash) |
| `/proc`             | `/rootfs/proc` (ro)      | cAdvisor — per-container network counters (`/rootfs/proc/PID/net/dev`) |
| `/proc`             | `/host/proc` (ro)        | node_exporter / cadvisor              |
| `/sys`              | `/host/sys` (ro)         | node_exporter / cadvisor              |
| `/sys`              | `/sys` (ro)              | cAdvisor — per-container cgroup enumeration |
| `/var/lib/docker/image` | `/rootfs/var/lib/docker/image` (ro) | cAdvisor — container → rw-layer lookup. **Only this subdir**, never the whole `/var/lib/docker` (see below) |
| `/var/run/docker.sock` | `/var/run/docker.sock` (ro) | cadvisor + Alloy — container metadata + log streams |
| `/var/log`          | `/host/var/log` (ro)     | Alloy — syslog / messages / kern.log  |
| `/dev`              | `/dev`                   | smartctl_exporter — disk SMART        |
| `/mnt/user/appdata/unraidnotunhealthy/prometheus` | `/var/lib/prometheus` | TSDB persistence |
| `/mnt/user/appdata/unraidnotunhealthy/grafana`    | `/var/lib/grafana`    | Grafana DB persistence |
| `/mnt/user/logs/unraidnotunhealthy`                | `/var/lib/loki`       | Loki log store — under `logs` share for capacity headroom |
| `/mnt/user/plexmedia/dbexport` *(optional)* | `/var/lib/grafana/plex_data` (rw) | Plex library snapshot for the **Plex Media Analysis** dashboard. Produced by the User Scripts entry `plex_media_analysis` (daily). Mount can be omitted on hosts without Plex — the dashboard simply shows "no data". `rw` is needed because SQLite refuses to open without journal-file creation rights; the dashboard only issues SELECTs and the daily snapshot overwrites atomically. |

Container needs `--privileged` (SMART + IPMI raw device access — same
pattern as scrutiny and other hardware-monitoring containers).

### Environment variables

| Var | Default | Notes |
| --- | --- | --- |
| `TZ` | `UTC` | IANA timezone, e.g. `America/Los_Angeles`. |
| `PROMETHEUS_RETENTION` | `30d` | TSDB retention window. Bigger = more disk. |
| `LOKI_RETENTION` | `14d` | Log retention window. Logs use disk fast — bump only if you have headroom. |
| `PUID` / `PGID` | `1000` / `1000` (Unraid template: `99` / `100`) | Remap the in-container `unhealthy` user to a host uid/gid so persistent volumes don't end up root-owned. |
| `GF_SECURITY_ADMIN_PASSWORD` | unset | Initial Grafana admin password. If unset, Grafana defaults to `admin` and prompts a change on first login. |
| `UPS_MODBUS_HOST` | `192.168.1.168` | LAN IP of an APC Smart-UPS with Modbus TCP enabled. See **APC UPS (optional)** below. |
| `ACINFINITY_EMAIL` / `ACINFINITY_PASSWORD` | unset | AC Infinity cloud account credentials. Set both to enable `acinfinity-exporter` (Controller 69 Pro closet climate + per-port fan power); idles if unset. |
| `PROMETHEUS_REMOTE_WRITE_PASSWORD_BCRYPT` / `PROM_BASIC_AUTH_PASSWORD` | unset | Enable HTTP basic auth on Prometheus so the Raspberry Pi closet collector can `remote_write` UP-Sense metrics. The first is a bcrypt hash (`htpasswd -nBC 10 closet-pi`), the second its plaintext (Grafana sends it). Leave blank to keep Prometheus open (no auth). See **Closet collector (Raspberry Pi)** below. |

### Closet collector (Raspberry Pi)

The closet UP-Sense sensor reports to a UniFi Protect NVR on a LAN segment the
Unraid container can't reach. A small collector runs on a Raspberry Pi on that
segment instead: it runs the same `unifi-protect-exporter` plus a `vmagent` that
`remote_write`s the metrics back to this container's Prometheus over HTTP basic
auth. Set `PROMETHEUS_REMOTE_WRITE_PASSWORD_BCRYPT` + `PROM_BASIC_AUTH_PASSWORD`
here, and deploy the Pi side per [`pi/README.md`](pi/README.md). AC Infinity
climate stays in-container (it uses an outbound cloud API). Leave the auth vars
blank to skip — Prometheus stays open and the closet panels simply show a gap.

### APC UPS (optional)

If you have an APC Smart-UPS with a network/SmartConnect port, enable Modbus on
the UPS LCD (**Advanced → Configuration → Modbus**, read-only is enough) and set
`UPS_MODBUS_HOST` to its LAN IP. The `ups-modbus-exporter` sidecar then polls
Modbus TCP (port `502`) for output **load**, **input/output voltage**, output
current/frequency, battery charge/voltage, and runtime, feeding the **UPS /
Power** dashboard. The UPS must be reachable from the Unraid host.

This is metrics-only and complementary to `apcupsd` — many Smart-UPS (e.g. the
SMC "C" series) expose load and AC voltage over Modbus but **not** over USB/HID,
so keep `apcupsd` on USB for graceful shutdown and use this for the richer
telemetry. If the UPS is unreachable the exporter idles and
`apcups_scrape_success` reads `0`, so the dashboard shows "no link" rather than
silently disappearing.

### NVIDIA GPU (optional)

If you have the [Nvidia-Driver](https://forums.unraid.net/topic/98978-plugin-nvidia-driver/)
plugin installed, set `--runtime=nvidia` and pass `NVIDIA_VISIBLE_DEVICES=all`.
Without these, the GPU exporter starts but reports no devices — harmless.

### IPMI (optional)

If your motherboard exposes IPMI, the exporter uses `freeipmi` against
`/dev/ipmi0`. If your board lacks IPMI, the exporter logs a warning and
the IPMI dashboard panels show "no data" — also harmless.

### UniFi Dream Wall syslog / CEF (optional, off by default)

An opt-in UDP/1515 receiver forwards UniFi SIEM (CEF) and syslog to Loki. It needs
`UNIFI_SYSLOG_ENABLED=true` **and** an explicit `UNIFI_SYSLOG_ALLOWED_SOURCES`
allowlist, otherwise it opens no socket. See [docs/unifi-syslog.md](docs/unifi-syslog.md).

## Local development

```sh
./scripts/docker-build.sh        # version-stamped build + up -d
# or
docker compose up --build        # plain — version reports as 'unknown'
```

Then `http://localhost:3000`. Build version (commit + count + UTC time) is
visible via `docker inspect unraidnotunhealthy --format '{{json .Config.Labels}}'`
or the `BUILD_*` env vars inside the container.

### Push a new image to your Unraid host

```sh
bash scripts/deploy-unraid.sh    # push → wait for CI → ssh + update_container → verify
```

The script pushes to `main`, waits for the GitHub Actions workflow to build and publish `ghcr.io/jztiger/unraidnotunhealthy:latest`, SSHes to Unraid (`root@192.168.1.133:2222`), and invokes `php /usr/local/emhttp/plugins/dynamix.docker.manager/scripts/update_container UNRAIDnotUnHealthy` — the same code path as clicking **Update** in the Unraid Docker tab. Health check via Grafana's `/api/health`.

End-to-end is typically 60-90s once the GHA layer cache is warm; first cold build ~3-5 min.

## Unraid deployment (native template)

Production runs under Unraid's native template management. The template at `unraid-template.xml` in this repo is the source of truth — copy it to `/boot/config/plugins/dockerMan/templates-user/my-UNRAIDnotUnHealthy.xml` on the Unraid USB, then in the Docker tab click **Add Container** → User templates → **UNRAIDnotUnHealthy**.

Key settings the template ships with:

- `<Repository>ghcr.io/jztiger/unraidnotunhealthy:latest</Repository>` — pulled from GHCR, not built on the box
- Network: `bridge` (Grafana on `<unraid-ip>:3000`)
- Persistent paths default to:
  - **Prometheus TSDB** → `/mnt/user/appdb/unraidnotunhealthy/prometheus` (array-only, grows with retention)
  - **Grafana DB** → `/mnt/user/appdb/unraidnotunhealthy/grafana` (array-only)
  - **Loki logs** → `/mnt/user/logs/unraidnotunhealthy` (array-only)

  Putting the growing TSDBs on `appdb` (array share) instead of `appdata` (cache pool) keeps the cache from filling over time. Override any of these in the Edit form if your share layout differs.

- Required host bind mounts (read-only): `/mnt`, `/boot`, `/proc`, `/sys`, `/var/lib/docker/image`, `/var/run/docker.sock`, `/var/log`. Read-write `/dev` for SMART + IPMI.
- **Never bind the host root (`/`) or the whole `/var/lib/docker`.** Both contain Docker's data root, so Docker gives them `rslave` propagation and this container's setup mounts leak into the host mount namespace; every container recreated afterwards (e.g. by CA Auto Update) then fails in runc with `error jailing process inside rootfs ... /sys ... invalid argument`. `tests/test_unraid_template.py` enforces this.
- Extra Parameters must keep `--cgroupns=host`. Unraid 7 runs cgroup v2, where Docker's default private cgroup namespace hides every other container from cAdvisor, leaving the Containers dashboard empty. Add `--runtime=nvidia` next to it for GPU metrics.

Since the image is published to a private GHCR package, Unraid needs `docker login ghcr.io` once with a PAT that has `read:packages` scope. Persist by saving `/root/.docker/config.json` to `/boot/config/docker-auth/` and restoring it via `/boot/config/go` (Unraid's `/root` is tmpfs).

For updates: click **Update** in the Docker tab any time, or run `bash scripts/deploy-unraid.sh` from the dev box.

## Project layout

```
.
├── Dockerfile               # multi-stage; pulls upstream binaries
├── docker-compose.yml       # for local dev
├── unraid-template.xml      # Unraid template (source of truth for production deploy)
├── rootfs/                  # baked into image (s6 services + configs)
│   └── etc/
│       ├── s6-overlay/...   # one longrun service per exporter
│       └── prometheus/prometheus.yml
└── grafana/
    ├── provisioning/        # datasource + dashboard providers
    └── dashboards/          # JSON dashboards bundled in image
```

## Dashboards

| Dashboard      | What it shows                                                          |
| -------------- | ---------------------------------------------------------------------- |
| **Overview**   | Single-screen health: load, RAM, network, container count, alert tally |
| **Disks/SMART**| Per-disk temps, hours, reallocated/pending sectors, self-test results  |
| **Containers** | Per-container CPU/RAM/network/IO with selector                         |
| **GPU**        | Util %, VRAM used, temp, power draw, encoder/decoder load              |
| **IPMI**       | Fan RPMs, motherboard temps, voltages, PSU health                      |
| **Logs**       | Live tail + search across Docker containers and host syslog (Loki)     |
| **Crucible usage** | Who is on Crucible and when, which pages, how they signed in, tray apps and versions, uploads, Discord bot use, speed, errors, CPU and memory. From the same log, plus cAdvisor. People's names come from that private log; none are in this repo. |
| **Crucible AI usage** | Lookups made by AI apps through Crucible: by app, person and tool, time taken, answer size, scan reads, refusals. Read from the `crucible` container's log in Loki, so it reaches back as far as `LOKI_RETENTION`; empty on hosts without that container. |
| **Sonarr & Radarr** | Library size, missing, queue, quality breakdown, health, root-folder space — drill-downs link to the *arr UIs. Requires `SONARR_API_KEY` / `RADARR_API_KEY` env. |
| **Plex Media Analysis** | Codec, resolution, HDR/Dolby Vision, audio codec/channels/Atmos, container, bitrate distribution, top-bitrate movies, drill-down table. Reads a daily SQLite snapshot at `/var/lib/grafana/plex_data/plex_snapshot.db` (mount optional — dashboard quietly shows "no data" without it). |
| **UPS / Power** | APC Smart-UPS output load, input/output voltage, battery charge/voltage, runtime, current, frequency, and link status. Requires an APC UPS with Modbus TCP enabled and `UPS_MODBUS_HOST` set (see **APC UPS (optional)**). |

All panels carry history (default 6h, configurable). The Plex Media Analysis dashboard is point-in-time (refreshes once a day with the snapshot).

## Versions pinned

See `Dockerfile` `ARG` block at the top of the file.

## License

MIT — see [LICENSE](LICENSE).
