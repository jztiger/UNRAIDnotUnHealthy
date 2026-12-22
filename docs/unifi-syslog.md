# UniFi Dream Wall syslog / CEF receiver

An **opt-in**, separate UDP listener (`rootfs/usr/local/bin/unifi-syslog-receiver`, s6 service
`unifi-syslog-receiver`, default UDP **1515**) that forwards UniFi SIEM/CEF and syslog
messages to the in-container Loki. It does not touch `bgw-syslog-forwarder` (UDP 1514,
`host=att-router`).

> Status: deployed and verified on 2026-12-16. UniFi OS, Network admin/client, and Protect
> admin events have reached Loki. Grafana loads the revised dashboard, including a detailed blocked-traffic table. Plain firewall drop
> events are verified. CEF Security and Internet delivery still require representative event tests.

## What it stores

One Loki line per accepted datagram, compact JSON:

| Field | Meaning |
|-------|---------|
| `raw` | original message text, including whitespace and terminators; limited to `MAX_MESSAGE_BYTES`, with undecodable bytes shown as `\xNN` |
| `received_at`, `received_ns`, `sender` | collector receive time and the (normalized) sender address |
| `parse_format` | same value as the `format` label |
| `cef_*`, `unifi_category`, `unifi_subcategory`, `unifi_host`, `src`, `dst`, `msg`, `cef_ext` | parsed CEF header/extension (`cef_severity` is stored exactly as received, scale 0–10) |
| `syslog_*` | RFC3164/5424 wrapper fields; `syslog_severity` is 0–7 from `<PRI>` and is **not** the CEF severity |
| `fw_*` | best-effort `SRC= DST= PROTO= …` from plain firewall lines |
| `parse_error` | set when something CEF-like could not be parsed; the message is still stored |

Labels (only these are indexed): `host=dreamwall`, `job=unifi_syslog`,
`format` ∈ `cef | syslog_cef | rfc3164 | rfc5424 | syslog | raw`. Sender IPs, usernames,
URLs and event names are deliberately **not** labels; query them from the JSON.

Retention follows the existing `LOKI_RETENTION` (default 14d); there is no separate setting.

## Grafana dashboard

**UniFi Dream Wall (syslog / CEF)** includes 22 panels: searchable received logs,
event counts and trends, CEF categories/event names, separate CEF and syslog severities,
Security/System/Internet event views, firewall rule counts, source/client IPs, destination
IPs and ports, reporting hosts, latest matching log time, syslog warnings/errors,
Wi-Fi anomaly counts, and counts of truncated messages or parsing errors.
The raw-log view includes unparsed messages. Grafana/Loki query result limits still apply;
narrow the time range or use Explore when investigating high-volume periods.

These are counts of exported log events, not every connection or packet. Ports and addresses
only appear when the source message contains those fields. Syslog alone does not measure
bandwidth, latency or packet loss. Category, reporting-device regex, and literal search-text filters apply to every panel.
Network Audit and Client Devices categories and Protect adminActivity are included.
Timestamp-free UPS/switch syslog is attributed to its embedded device name, with source IP
used only as a fallback. No alerts are configured yet.

## Configuration

| Variable | Default | Notes |
|----------|---------|-------|
| `UNIFI_SYSLOG_ENABLED` | `false` | must be true to open a socket |
| `UNIFI_SYSLOG_ALLOWED_SOURCES` | *(empty)* | **required when enabled**; comma/space separated IPs or CIDRs. `/0` is rejected. Empty/invalid → fail closed (logs once, binds nothing) |
| `UNIFI_SYSLOG_BIND` | `0.0.0.0` | IP literal; `::` gives dual-stack |
| `UNIFI_SYSLOG_PORT` | `1515` | |
| `UNIFI_SYSLOG_LOKI_URL` | `http://127.0.0.1:3100/loki/api/v1/push` | |
| `UNIFI_SYSLOG_QUEUE_SIZE` / `BATCH_SIZE` / `BATCH_WAIT` | `2000` / `100` / `1.0`s | |
| `UNIFI_SYSLOG_MAX_RETRIES` / `BACKOFF` / `BACKOFF_MAX` / `HTTP_TIMEOUT` | `3` / `0.5`s / `8`s / `5`s | |
| `UNIFI_SYSLOG_STATS_INTERVAL` | `60`s | counter line in the container log |
| `UNIFI_SYSLOG_MAX_MESSAGE_BYTES` | `8192` | longer datagrams are truncated (`"truncated":true`); bounds queue memory to roughly `QUEUE_SIZE` × a few × this |

Only the first four variables appear in the repo template / compose; the tuning knobs are
env-only (add them as extra variables if you need them).

**Production note:** Unraid runs from the template on the USB flash, not this repo's
`unraid-template.xml`. The new variables must be added there before enabling, and applying
them recreates the container — do that deliberately.

No site IPs are defaulted in code. IPv4-mapped IPv6 senders (`::ffff:a.b.c.d`) are matched
against IPv4 allowlist entries; write allowlist entries in plain IPv4 form.

## Setup

1. Build and deploy an image containing these changes using the project's deployment
   workflow. The receiver is disabled by default; changing environment variables on an
   older image will not install it. Decide the source address the collector will see (below), set
   `UNIFI_SYSLOG_ENABLED=true` and `UNIFI_SYSLOG_ALLOWED_SOURCES=<that address>` in the Unraid
   template (or `.env` locally). Apply — this is a container change, so do it deliberately.
2. Reachability. With macvlan the container's own IP exposes the listener only while enabled.
   In bridge mode nothing is published by default; add a UDP mapping yourself (see the
   commented example in `docker-compose.override.yml.example`) and bind it to a single LAN
   address.
3. In UniFi Network: *Integration → System Logging / SIEM → SIEM Server*, choose the
   categories (Monitoring, Internet, Power, Security, System), enter the collector IP and the
   port. Per [Ubiquiti's guide](https://help.ui.com/hc/en-us/articles/33349041044119-UniFi-System-Logs-SIEM-Integration)
   the payload is `CEF:Version|Device Vendor|Device Product|Device Version|Device Event Class ID|Name|Severity|[Extension]`.
4. Open the **UniFi Dream Wall (syslog / CEF)** dashboard (`uid unhealthy-unifi-dreamwall`,
   provisioned from `grafana/dashboards/`. The image includes this dashboard. Subsequent
   dashboard-only changes can also be copied into the container's provisioned dashboard
   directory, where Grafana reloads them; that does not install or update the receiver.

## Source address: verify before and after cutover

The allowlist matches the address the **collector sees**, which depends on routing/NAT between
the Dream Wall and the collector, and may change when the gateway path changes (for example
a different WAN/LAN interface, a new gateway, or the fiber-bypass cutover). Values seen so
far (`.1.113` primary WAN, `.0.1` LAN, `.1.254` planned gateway) are *observations to
re-check, not defaults*.

- Discovery: a disabled receiver opens no socket and logs nothing, so enable it with a
  placeholder allowlist that matches nothing (e.g. `192.0.2.1/32`) and point the Dream Wall's
  SIEM server at the collector. Each new rejected source is logged once immediately
  (`rejected first datagram from non-allowlisted source <ip>`, up to 32 per process), repeats are
  rate-limited, and the periodic `stats` line ends with `rejected_sources=<ip>:<count>,…`.
  The address attributable to the Dream Wall is the one to allowlist; then restart/apply.
- After any network change: repeat; if the source changed, logs stop and the `rejected`
  counter rises. Update the allowlist (comma-separate old and new during the transition).

## Verification (end-to-end marker)

From another LAN host (the Unraid host itself cannot reach its own macvlan container) that is
**temporarily** added to the allowlist — remove it afterwards. Synthetic message, no real data:

```sh
printf 'CEF:0|Ubiquiti|UniFi Network|11.1.61|544|Admin Accessed UniFi Network|1|UNIFIcategory=System UNIFIsubCategory=Admin UNIFIhost=Lab Dream Wall src=192.0.2.10 msg=UNIFI_E2E_MARKER' \
  | nc -u -w1 <collector-ip> 1515
```

Then in Grafana Explore (Loki):

```logql
{host="dreamwall", job="unifi_syslog"} |= "UNIFI_E2E_MARKER" | json
```

Diagnostics: the container log carries `unifi-syslog-receiver:` lines, including periodic
`stats received=… rejected=… queued=… dropped_queue_full=… forwarded=… forward_errors=…
dropped_forward=…`. Diagnostics are rate-limited. Rising `dropped_queue_full` or
`dropped_forward` means Loki cannot keep up or is down.

## Limits and safety

- UDP is lossy and unauthenticated; source IPs can be spoofed on the LAN. There is **no TLS**
  and **no durable queue**: during a Loki outage entries wait in a bounded in-memory queue,
  are retried a bounded number of times (connection errors, 429, 5xx; other 4xx are dropped),
  and are lost beyond that or on restart.
- Restrict UDP/1515 at the LAN firewall to the Dream Wall too; the allowlist is
  defense-in-depth, not a substitute.
- The receiver idles (no socket) when disabled or misconfigured so s6 does not restart-loop.
- No alert rules or notification destinations are configured.

## Disable / rollback

Set `UNIFI_SYSLOG_ENABLED=false` (or clear the allowlist) and apply; the service idles without a
socket. Remove the SIEM Server entry in UniFi. Already-stored logs age out per `LOKI_RETENTION`.
To remove the feature entirely, revert the commit that added it.

## Local validation (2026-12-16)

- `pytest -q`: 82 passed, 1 skipped. Includes real localhost UDP to a simulated Loki HTTP
  endpoint, allowed/rejected senders, parsing, raw-text preservation, bounded retries and
  queues, and shutdown behavior.
- An isolated Loki 3.3.0 instance accepted synthetic events from the receiver. All 17
  dashboard queries executed successfully and returned results for matching fixtures.
  Dashboard rendering in Grafana and live Dream Wall export remain unverified.
- The local test environment dropped 9 KB UDP datagrams before receiver receipt. The
  successful integration run used smaller datagrams and a test-only 256-byte limit to
  exercise truncation; the production default remains 8192 bytes. Live delivery, including
  representative message sizes, must be checked during deployment.


## Blocked traffic details and offline countries (2026-12-16)

The **Blocked traffic — detailed events** table is immediately below the top stats.
It selects UniFi rule tags with action `D` (Drop) or `R` (Reject); `A` (Accept) is excluded.
It shows the newest 1,000 matching exported events, receipt time, action, rule ID and description,
source/destination IPs, country codes or address scope, ports, protocol, interfaces, reporting
host, IP packet length, TCP flags, ICMP type/code, TTL, Ethernet MAC header, and original message.
Missing fields display a dash. The complete Ethernet header is not a single client MAC.

All dashboard filters apply. These plain firewall events are **Uncategorized**, so a
CEF-only category selection can hide them. Rule IDs are recovered at query time even for
older records with UniFi's repeated hostname. Newly received records include the additional
parsed fields; older records retain their original message and show “Not enriched (older log)”
for country. This table is a log sample, not a connection inventory or bandwidth measurement.

Public-IP country lookup uses an **offline DB-IP Country Lite** database, licensed CC BY 4.0:
[IP Geolocation by DB-IP](https://db-ip.com). The panel links to the provider for attribution.
Country codes are approximate; they do not establish a person's location. Private LAN,
multicast, link-local, loopback and reserved addresses are classified without geolocation.
No traffic addresses are sent to a geolocation API. Public IPv4 and IPv6 lookups use a bounded
4,096-entry cache. Missing/corrupt databases yield an explicit unknown value and logging continues.

`UNIFI_SYSLOG_COUNTRY_DB` defaults to `/var/lib/loki/unifi-country.sqlite3`, on the existing
persistent data mount. Download the provider's current monthly `dbip-country-lite-YYYY-MM.csv.gz`
and convert it with:

```sh
python3 scripts/build-unifi-country-db.py dbip-country-lite-YYYY-MM.csv.gz /path/to/unifi-country.sqlite3
```

The importer validates ordered non-overlapping IPv4/IPv6 ranges, checks SQLite integrity, and
atomically replaces the output. Install the result at the configured database path with read
access for the `unhealthy` user. Restart only `unifi-syslog-receiver` to clear cached results.
The December 2026 database contains 711,243 ranges. Refresh is manual; no monthly job is installed.

Deployment: dashboard JSON is in the existing provisioned bind mount, and the country database
is persisted on the Loki volume. Receiver source was updated in both local and host config-repo
working trees and applied to the running container, followed by a targeted s6 reload. That runtime
file survives a restart but not recreation from an older image: the next image build must include
these receiver changes. Backups are under the host's `dashboard-backups/blocked-*` directory.
