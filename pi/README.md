# Closet collector (Raspberry Pi)

The Unraid container (192.168.1.100) cannot reach the UniFi Protect NVR
(192.168.0.159) — the 1.x→0.x direction is blocked. This Pi (192.168.0.95) sits
on the NVR's LAN, runs the UP-Sense exporter locally, and `remote_write`s the
metrics to the container's Prometheus.

## First-time setup

1. Clone this repo on the Pi.
2. `cp pi/.env.example pi/.env` and fill in:
   - `UNIFI_PROTECT_API_KEY` — a **freshly rotated** Protect Integration API key
     (Protect → Settings → Control Plane → Integrations). Do not reuse the key
     pasted in chat history; it is compromised.
   - `UNIFI_PROTECT_HOST` defaults to `192.168.0.159` (the NVR) — only change it
     if your NVR has a different address.
   - `REMOTE_WRITE_USER` defaults to `closet-pi`. Leave it as-is: the container's
     Prometheus web-config hardcodes that username, so changing it here would
     break auth. `REMOTE_WRITE_PASSWORD` must be the plaintext behind the
     container's `PROMETHEUS_REMOTE_WRITE_PASSWORD_BCRYPT` (i.e. equal to the
     container's `PROM_BASIC_AUTH_PASSWORD`).
   - `UNIFI_NETWORK_API_KEY` — a read-only UniFi Network API key for the Dream Wall
     (Settings → Control Plane → Integrations). Feeds the `unpoller` service
     (WAN/port/client metrics, job `unpoller`, instance `dream-wall`).
     The URL is in `pi/unpoller.conf` (`https://unifi.local`, mapped to 192.168.0.1; the console cert is pinned from `pi/certs/dreamwall.pem`, TLS verification stays on).
3. From the repo root: `cd pi && docker compose up -d --build`
   (cd into `pi/` so Compose loads `pi/.env` on every Compose version; the build
   context `..` still resolves to the repo root.)

## Generating the bcrypt hash (run once, on any machine with htpasswd)

```bash
htpasswd -nBC 10 closet-pi
# Output: closet-pi:$2b$10$....   <- copy the part AFTER the colon
```

Put the hash in the container's `PROMETHEUS_REMOTE_WRITE_PASSWORD_BCRYPT`
(Unraid template, masked) and the same plaintext in `PROM_BASIC_AUTH_PASSWORD`
(container) and `REMOTE_WRITE_PASSWORD` (Pi `.env`).

## Verify

```bash
# Exporter sees the sensor (run on the Pi):
docker exec unifi-protect-exporter \
  python3 -c "import urllib.request; print(urllib.request.urlopen('http://localhost:9688/metrics').read().decode())" \
  | grep "Server Room"

# Samples landed in Prometheus (run anywhere that can reach 192.168.1.100):
curl -s -u closet-pi:PASSWORD \
  'http://192.168.1.100:9090/api/v1/query?query=unifi_sensor_temperature_celsius' | jq .
```

## WAS-110 fiber module

`was110-exporter` reads the 8311 firmware's JSON page at `192.168.11.1` (no login)
and feeds job `was110`: `was110_up`, processor/optics temperature, optical power
and `was110_ploam_state` (11 = no signal, 51 = connected). Dashboard: "WAS-110
Fiber Module". The Pi needs a route to `192.168.11.0/24` through the gateway.
After changing `vmagent-scrape.yml`, run `docker compose restart vmagent`.

## Dream Wall RPS check

RPS spreads network load over the Dream Wall's CPU cores and is lost on reboot.
`dreamwall-rps-check.sh` turns it back on. Install it as `~/dreamwall-rps/check.sh`
with its own key (`id_ed25519`) and pinned `known_hosts`, and run it from cron:
`*/5 * * * * $HOME/dreamwall-rps/check.sh`. On the Dream Wall the key belongs in
`/root/.ssh/authorized_keys2` with `restrict`, `from=` and a forced `command=`.
It feeds job `dreamwall-rps`: `dreamwall_rps_check_ok`,
`dreamwall_rps_check_timestamp_seconds`, `dreamwall_rps_reapplied_timestamp_seconds`.

## Updating

```bash
git pull && cd pi && docker compose up -d --build
```
