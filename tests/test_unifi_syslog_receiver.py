"""Tests for rootfs/usr/local/bin/unifi-syslog-receiver.

All fixtures are synthetic (RFC 5737 / RFC 3849 documentation addresses). The
end-to-end tests use real localhost UDP sockets and a fake Loki HTTP server;
127.0.0.0/8 is all loopback on Linux, so 127.0.0.2 can stand in for an
"authorized" sender and 127.0.0.1 for an unauthorized one.
"""
import importlib.util
import json
import pathlib
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.machinery import SourceFileLoader

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "rootfs/usr/local/bin/unifi-syslog-receiver"


def load_module():
    spec = importlib.util.spec_from_file_location(
        "unifi_syslog_receiver", SCRIPT,
        loader=SourceFileLoader("unifi_syslog_receiver", str(SCRIPT)),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


m = load_module()

CEF = ("CEF:0|Ubiquiti|UniFi Network|11.1.61|544|Admin Accessed UniFi Network|1|"
       "UNIFIcategory=System UNIFIsubCategory=Admin UNIFIhost=Lab Dream Wall "
       "src=192.0.2.10 msg=User accessed UniFi Network")


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def quiet(_msg):
    pass


def cfg(**kw):
    base = dict(enabled=True, bind="127.0.0.1", port=0, allowed=m.parse_allowlist("127.0.0.0/8"),
                batch_wait=0.1, backoff=0.01, backoff_max=0.02, http_timeout=2.0, flush_timeout=2.0)
    base.update(kw)
    return m.Config(**base)


# ---------------------------------------------------------------- config
def test_disabled_by_default_without_validation():
    assert m.load_config({}).enabled is False
    assert m.load_config({"UNIFI_SYSLOG_ENABLED": "false", "UNIFI_SYSLOG_ALLOWED_SOURCES": "garbage"}).enabled is False


@pytest.mark.parametrize("allow", [None, "", "  ,  ", "not-an-ip", "192.0.2.1, nope", "0.0.0.0/0", "::/0", "192.0.2.0/33"])
def test_enabled_requires_valid_allowlist(allow):
    env = {"UNIFI_SYSLOG_ENABLED": "true"}
    if allow is not None:
        env["UNIFI_SYSLOG_ALLOWED_SOURCES"] = allow
    with pytest.raises(m.ConfigError):
        m.load_config(env)


@pytest.mark.parametrize("env", [
    {"UNIFI_SYSLOG_ENABLED": "maybe"},
    {"UNIFI_SYSLOG_PORT": "70000"},
    {"UNIFI_SYSLOG_PORT": "abc"},
    {"UNIFI_SYSLOG_BIND": "not-an-ip"},
    {"UNIFI_SYSLOG_LOKI_URL": "ftp://x"},
])
def test_invalid_settings_fail_closed(env):
    env = dict({"UNIFI_SYSLOG_ENABLED": "true", "UNIFI_SYSLOG_ALLOWED_SOURCES": "192.0.2.1"}, **env)
    with pytest.raises(m.ConfigError):
        m.load_config(env)


def test_valid_config_has_no_site_defaults():
    c = m.load_config({"UNIFI_SYSLOG_ENABLED": "1", "UNIFI_SYSLOG_ALLOWED_SOURCES": "192.0.2.1, 198.51.100.0/24 2001:db8::/32"})
    assert c.enabled and c.port == 1515
    assert len(c.allowed) == 3
    assert "192.168" not in repr(m.Config())


# ---------------------------------------------------------------- addresses
def test_mapped_ipv4_and_scope_normalization():
    nets = m.parse_allowlist("192.0.2.10/32")
    assert str(m.normalize_ip("::ffff:192.0.2.10")) == "192.0.2.10"
    assert m.is_allowed(m.normalize_ip("::ffff:192.0.2.10"), nets)
    assert not m.is_allowed(m.normalize_ip("::ffff:192.0.2.11"), nets)
    assert str(m.normalize_ip("fe80::1%eth0")) == "fe80::1"
    # IPv4 address never matches an IPv6 network (and vice versa) without raising
    assert not m.is_allowed(m.normalize_ip("192.0.2.10"), m.parse_allowlist("2001:db8::/32"))
    assert m.is_allowed(m.normalize_ip("2001:db8::5"), m.parse_allowlist("2001:db8::/32"))


# ---------------------------------------------------------------- CEF parsing
def test_bare_cef_with_spaces_in_values():
    fmt, f = m.parse_message(CEF)
    assert fmt == "cef"
    assert f["cef_vendor"] == "Ubiquiti" and f["cef_class_id"] == "544"
    assert f["cef_name"] == "Admin Accessed UniFi Network"
    assert f["cef_severity"] == "1"
    assert f["unifi_category"] == "System" and f["unifi_subcategory"] == "Admin"
    assert f["unifi_host"] == "Lab Dream Wall"
    assert f["src"] == "192.0.2.10" and f["msg"] == "User accessed UniFi Network"
    assert "syslog_severity" not in f  # CEF severity is never mapped to syslog


def test_header_escapes():
    hdr, ext = m.split_cef_header(r"CEF:0|Vend\|or|Prod\\uct|1.0|1|Na\|me|5|a=b")
    assert hdr[1] == "Vend|or" and hdr[2] == "Prod\\uct" and hdr[5] == "Na|me"
    assert ext == "a=b"


def test_extension_escapes():
    kv = m.parse_cef_extension(r"msg=a\=b c\\d line\nbreak src=192.0.2.1")
    assert kv["msg"] == "a=b c\\d line\nbreak"
    assert kv["src"] == "192.0.2.1"


def test_escaped_backslash_before_equals_is_not_an_escaped_equals():
    kv = m.parse_cef_extension(r"k=v\\=x src=192.0.2.1")
    assert kv["k"] == "v\\=x"  # backslash, then a literal '='
    kv = m.parse_cef_extension(r"msg=C:\\ src=192.0.2.1")
    assert kv == {"msg": "C:\\", "src": "192.0.2.1"}


def test_escaped_equals_does_not_start_a_new_key():
    kv = m.parse_cef_extension(r"msg=see a\=b now src=192.0.2.1")
    assert kv == {"msg": "see a=b now", "src": "192.0.2.1"}


def test_extra_extension_keys_land_in_cef_ext():
    _, f = m.parse_message("CEF:0|V|P|1|2|N|3|cs1=one two cs1Label=L UNIFIcategory=Security")
    assert f["cef_ext"] == {"cs1": "one two", "cs1Label": "L"}
    assert f["unifi_category"] == "Security"


@pytest.mark.parametrize("text", ["CEF:0|only|three", "CEF:0|a|b|c|d|e"])
def test_malformed_cef_falls_back_to_raw_with_error(text):
    fmt, f = m.parse_message(text)
    assert fmt == "raw" and f["parse_error"] == "malformed_cef_header"
    assert f["message"] == text
    assert "cef_name" not in f


def test_cef_in_rfc3164_wrapper():
    fmt, f = m.parse_message("<134>Dec 16 10:00:00 dreamwall " + CEF)
    assert fmt == "syslog_cef"
    assert f["syslog_hostname"] == "dreamwall" and f["syslog_severity"] == 6
    assert f["syslog_severity_name"] == "info" and f["syslog_facility"] == 16
    assert f["unifi_category"] == "System"


def test_cef_in_rfc3164_wrapper_with_tag():
    fmt, f = m.parse_message("<134>Dec 16 10:00:00 dreamwall unifi[12]: " + CEF)
    assert fmt == "syslog_cef" and f["syslog_app"] == "unifi" and f["syslog_procid"] == "12"
    assert f["cef_name"] == "Admin Accessed UniFi Network"


def test_cef_in_rfc5424_wrapper():
    fmt, f = m.parse_message("<134>1 2026-12-16T10:00:00Z dw.example UniFi 77 ID47 [meta k=\"v\"] " + CEF)
    assert fmt == "syslog_cef"
    assert f["syslog_hostname"] == "dw.example" and f["syslog_msgid"] == "ID47"
    assert f["src"] == "192.0.2.10"


def test_rfc3164_without_hostname_still_finds_cef():
    fmt, f = m.parse_message("<134>Dec 16 10:00:00 " + CEF)
    assert fmt == "syslog_cef" and f["unifi_category"] == "System"
    assert "syslog_hostname" not in f


def test_bom_before_cef_in_rfc5424_message():
    fmt, f = m.parse_message("<134>1 2026-12-16T10:00:00Z dw.example UniFi - - - \ufeff" + CEF)
    assert fmt == "syslog_cef" and f["cef_name"] == "Admin Accessed UniFi Network"


def test_cef_after_pri_only():
    fmt, f = m.parse_message("<14>" + CEF)
    assert fmt == "syslog_cef" and f["syslog_severity"] == 6 and f["unifi_host"] == "Lab Dream Wall"


def test_plain_firewall_syslog_line():
    line = ("<4>Dec 16 10:00:01 dreamwall kernel: [WAN_LOCAL-D-2000] IN=eth8 OUT= "
            "SRC=198.51.100.7 DST=203.0.113.9 PROTO=TCP SPT=4444 DPT=22")
    fmt, f = m.parse_message(line)
    assert fmt == "rfc3164"
    assert f["fw_rule"] == "WAN_LOCAL-D-2000" and f["fw_src"] == "198.51.100.7"
    assert f["fw_dpt"] == "22" and f["fw_in"] == "eth8" and f["fw_out"] == ""
    assert "[WAN_LOCAL-D-2000]" in f["message"]


def test_repeated_hostname_firewall_details():
    raw = ('<13>Dec 16 18:06:45 Dream-Wall Dream-Wall [WAN_LOCAL-D-2147483647] '
           'DESCR="[WAN_LOCAL]Block All Traffic" IN=eth19 OUT= MAC=ff:ff:ff:ff:ff:ff '
           'SRC=192.168.1.11 DST=192.168.1.255 LEN=49 TTL=64 PROTO=TCP SPT=12345 DPT=443 SYN ACK')
    _, line = m.build_record(raw, '192.0.2.1', 1, country_lookup=m.CountryLookup(''))
    rec = json.loads(line)
    assert rec['fw_rule'] == 'WAN_LOCAL-D-2147483647'
    assert rec['fw_action'] == 'Drop'
    assert rec['fw_description'] == '[WAN_LOCAL]Block All Traffic'
    assert rec['fw_src_country'] == rec['fw_dst_country'] == 'Private / LAN'
    assert rec['fw_tcp_flags'] == 'SYN ACK'
    assert rec['fw_len'] == '49'
    assert rec['raw'] == raw


@pytest.mark.parametrize('tag,action', [('A', 'Accept'), ('D', 'Drop'), ('R', 'Reject')])
def test_firewall_action_is_explicit(tag, action):
    _, f = m.parse_message(f'[LAN_IN-{tag}-123] SRC=192.0.2.1 DST=198.51.100.1 LEN=60 PROTO=UDP LEN=40')
    assert f['fw_action'] == action
    assert f['fw_len'] == '60'


@pytest.mark.parametrize('address,expected', [
    ('192.168.1.11', 'Private / LAN'), ('172.31.255.255', 'Private / LAN'),
    ('10.1.2.3', 'Private / LAN'), ('fd00::1', 'Private / LAN'),
    ('::ffff:192.168.1.11', 'Private / LAN'), ('224.0.0.1', 'Multicast'),
    ('ff02::1', 'Multicast'), ('169.254.1.1', 'Link-local'),
    ('fe80::1%eth0', 'Link-local'), ('127.0.0.1', 'Loopback'),
    ('192.0.2.1', 'Reserved / non-public'), ('100.64.0.1', 'Reserved / non-public'),
    ('bad', 'Invalid address'), ('0.0.0.0', 'Unspecified'),
])
def test_nonpublic_country_classification(address, expected):
    assert m.CountryLookup('').lookup(address) == expected


def test_country_database_boundaries_and_missing_database(tmp_path):
    import sqlite3
    import ipaddress
    path = tmp_path / 'country.sqlite3'
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE ranges(version INTEGER,start BLOB,end BLOB,country TEXT,PRIMARY KEY(version,start))')
    for start, end, country in [('8.8.8.0', '8.8.8.255', 'US'), ('2606:4700:4700::', '2606:4700:4700::ffff', 'US')]:
        a, b = ipaddress.ip_address(start), ipaddress.ip_address(end)
        db.execute('INSERT INTO ranges VALUES(?,?,?,?)', (a.version, a.packed, b.packed, country))
    db.commit()
    db.close()
    geo = m.CountryLookup(str(path))
    assert geo.lookup('8.8.8.0') == geo.lookup('8.8.8.255') == 'US'
    assert geo.lookup('8.8.9.0') == 'Unknown'
    assert geo.lookup('2606:4700:4700::1111') == 'US'
    assert 'unavailable' in m.CountryLookup(str(tmp_path / 'missing')).lookup('8.8.8.8')
    path.write_bytes(b'not a database')
    assert 'unavailable' in m.CountryLookup(str(path)).lookup('8.8.8.8')


@pytest.mark.parametrize("text,fmt", [("just some text", "raw"), ("<13>hello there", "syslog")])
def test_unparsed_messages_are_kept(text, fmt):
    got, f = m.parse_message(text)
    assert got == fmt and f["message"] in (text, "hello there")


def test_record_preserves_raw_sender_time_and_avoids_label_key_collisions():
    fmt, line = m.build_record(CEF, "192.0.2.77", 1_765_879_200_000_000_000)
    rec = json.loads(line)
    assert fmt == "cef" and rec["raw"] == CEF
    assert rec["sender"] == "192.0.2.77" and rec["received_ns"] == 1_765_879_200_000_000_000
    assert rec["received_at"].startswith("2025-12-16T")
    for k in ("host", "job", "format", "level"):
        assert k not in rec


def test_parser_exception_never_loses_message(monkeypatch):
    monkeypatch.setattr(m, "parse_message", lambda t: 1 / 0)
    fmt, line = m.build_record("hello", "192.0.2.1", 1)
    rec = json.loads(line)
    assert fmt == "raw" and rec["raw"] == "hello" and rec["parse_error"].startswith("parser_exception")


# ---------------------------------------------------------------- receiver internals
def test_rejected_and_mapped_sources_without_sockets():
    rx = m.Receiver(cfg(allowed=m.parse_allowlist("192.0.2.10/32")), out=quiet)
    rx._handle(CEF.encode(), "192.0.2.99")
    rx._handle(CEF.encode(), "fe80::1%eth0")
    rx._handle(CEF.encode(), "not-an-address")
    assert rx.counters["rejected"] == 3 and rx._q.empty()
    rx._handle(CEF.encode(), "::ffff:192.0.2.10")
    assert rx.counters["received"] == 1
    fmt, ts, line = rx._q.get_nowait()
    assert fmt == "cef" and json.loads(line)["sender"] == "192.0.2.10"


def test_undecodable_bytes_and_empty_datagrams():
    rx = m.Receiver(cfg(), out=quiet)
    rx._handle(b"\xff\xfehello\r\n", "127.0.0.1")
    rx._handle(b"\r\n\x00", "127.0.0.1")
    assert rx.counters["empty"] == 1
    rec = json.loads(rx._q.get_nowait()[2])
    assert rec["raw"] == "\\xff\\xfehello\r\n"


def test_raw_preserves_whitespace_and_terminators_while_parsing_cef():
    rx = m.Receiver(cfg(), out=quiet)
    original = "  " + CEF + "  \r\n\x00"
    rx._handle(original.encode(), "127.0.0.1")
    fmt, _, line = rx._q.get_nowait()
    rec = json.loads(line)
    assert rec["raw"] == original
    assert fmt == "cef" and rec["unifi_category"] == "System"


def test_queue_overflow_drops_new_and_counts_without_blocking():
    rx = m.Receiver(cfg(queue_size=2), out=quiet)
    t0 = time.monotonic()
    for i in range(10):
        rx._handle(f"msg {i}".encode(), "127.0.0.1")
    assert time.monotonic() - t0 < 2
    assert rx._q.qsize() == 2
    assert rx.counters["queued"] == 2 and rx.counters["dropped_queue_full"] == 8
    assert rx.counters["received"] == 10


def test_oversized_datagram_is_truncated_and_flagged_and_raw_not_duplicated():
    rx = m.Receiver(cfg(max_message_bytes=256), out=quiet)
    rx._handle(b"A" * 5000, "127.0.0.1")
    rec = json.loads(rx._q.get_nowait()[2])
    assert rec["raw"] == "A" * 256 and rec["truncated"] is True
    assert "message" not in rec  # identical to raw, stored once


def test_stats_line_lists_rejected_sources_and_first_rejection_is_logged_immediately():
    out = []
    rx = m.Receiver(cfg(allowed=m.parse_allowlist("192.0.2.1")), out=out.append)
    for _ in range(3):
        rx._handle(b"x", "198.51.100.5")
    rx._handle(b"x", "198.51.100.6")
    # 1st: immediate first-seen line; 2nd: first rate-limited emission; 3rd: suppressed
    assert sum("198.51.100.5" in o for o in out) == 2
    assert any("198.51.100.6" in o for o in out)  # a second source is not hidden
    assert "rejected_sources=198.51.100.5:3,198.51.100.6:1" in rx.stats_line()


def test_rejected_source_tracking_is_bounded():
    rx = m.Receiver(cfg(allowed=m.parse_allowlist("192.0.2.1")), out=quiet)
    for i in range(100):
        rx._handle(b"x", f"198.51.100.{i}")
    assert len(rx.rejected_sources) <= 32


def test_entry_timestamps_strictly_increase():
    rx = m.Receiver(cfg(), out=quiet)
    for _ in range(20):
        rx._handle(b"same", "127.0.0.1")
    ts = [rx._q.get_nowait()[1] for _ in range(20)]
    assert ts == sorted(set(ts))


def test_rate_limited_log_suppresses_and_reports():
    out, now = [], [0.0]
    rl = m.RateLimitedLog(interval=10, out=out.append, clock=lambda: now[0])
    for _ in range(5):
        rl("k", "boom")
    assert out == ["boom"]
    now[0] = 11
    rl("k", "boom")
    assert out[1] == "boom (+4 similar suppressed)"


# ---------------------------------------------------------------- forwarding bounds
def test_retryable_failures_are_bounded():
    calls = []

    def post(body):
        calls.append(body)
        raise m.RetryableError("loki down")

    rx = m.Receiver(cfg(max_retries=2), post=post, out=quiet)
    rx._deliver([("cef", 1, "a"), ("raw", 2, "b")])
    assert len(calls) == 3  # 1 try + 2 retries, then give up
    assert rx.counters["dropped_forward"] == 2 and rx.counters["forward_errors"] == 3
    assert rx.counters["forwarded"] == 0


def test_permanent_failure_is_not_retried():
    calls = []

    def post(body):
        calls.append(body)
        raise m.PermanentError("loki returned 400")

    rx = m.Receiver(cfg(max_retries=5), post=post, out=quiet)
    rx._deliver([("cef", 1, "a")])
    assert len(calls) == 1 and rx.counters["dropped_forward"] == 1


def test_recovers_after_transient_failure_and_groups_by_format():
    bodies = []

    def post(body):
        if not bodies:
            bodies.append(None)
            raise m.RetryableError("blip")
        bodies.append(json.loads(body))

    rx = m.Receiver(cfg(max_retries=3), post=post, out=quiet)
    rx._deliver([("cef", 1, "a"), ("raw", 2, "b"), ("cef", 3, "c")])
    streams = {s["stream"]["format"]: s for s in bodies[1]["streams"]}
    assert set(streams) == {"cef", "raw"}
    assert streams["cef"]["stream"] == {"host": "dreamwall", "job": "unifi_syslog", "format": "cef"}
    assert [v[1] for v in streams["cef"]["values"]] == ["a", "c"]
    assert rx.counters["forwarded"] == 3 and rx.counters["dropped_forward"] == 0


# ---------------------------------------------------------------- end to end
class FakeLoki:
    def __init__(self, status=204):
        self.bodies, self.status = [], status
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                outer.bodies.append(json.loads(self.rfile.read(n)))
                self.send_response(outer.status)
                self.end_headers()

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/loki/api/v1/push"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def lines(self):
        return [(s["stream"], v) for b in list(self.bodies) for s in b["streams"] for v in s["values"]]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _send(payload, src):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((src, 0))
    s.sendto(payload, ("127.0.0.1", PORT[0]))
    s.close()


PORT = [0]


def test_udp_to_loki_end_to_end_rejects_unauthorized_source():
    loki = FakeLoki()
    rx = m.Receiver(cfg(allowed=m.parse_allowlist("127.0.0.2/32"), loki_url=loki.url), out=quiet)
    rx.start()
    PORT[0] = rx.bound_port
    try:
        _send(b"UNAUTHORIZED_MARKER " + CEF.encode(), "127.0.0.1")
        _send(CEF.encode(), "127.0.0.2")
        _send(b"<13>plain line", "127.0.0.2")
        assert wait_for(lambda: len(loki.lines()) >= 2)
    finally:
        rx.stop()
        loki.close()
    lines = loki.lines()
    assert not any("UNAUTHORIZED_MARKER" in v[1] for _, v in lines)
    by_fmt = {st["format"]: json.loads(v[1]) for st, v in lines}
    assert set(by_fmt) == {"cef", "syslog"}
    assert all(st["host"] == "dreamwall" and st["job"] == "unifi_syslog" and set(st) == {"host", "job", "format"}
               for st, _ in lines)
    rec = by_fmt["cef"]
    assert rec["sender"] == "127.0.0.2" and rec["raw"] == CEF and rec["unifi_host"] == "Lab Dream Wall"
    assert lines[0][1][0].isdigit()  # Loki ns timestamp
    assert rx.counters["rejected"] == 1 and rx.counters["forwarded"] == 2


def test_loki_client_error_is_counted_and_not_retried():
    loki = FakeLoki(status=400)
    rx = m.Receiver(cfg(loki_url=loki.url, max_retries=5), out=quiet)
    rx.start()
    PORT[0] = rx.bound_port
    try:
        _send(b"hello", "127.0.0.1")
        assert wait_for(lambda: rx.counters["dropped_forward"] == 1)
    finally:
        rx.stop()
        loki.close()
    assert len(loki.bodies) == 1 and rx.counters["forward_errors"] == 1


def test_loki_5xx_is_retried_then_dropped():
    loki = FakeLoki(status=503)
    rx = m.Receiver(cfg(loki_url=loki.url, max_retries=2), out=quiet)
    rx.start()
    PORT[0] = rx.bound_port
    try:
        _send(b"hello", "127.0.0.1")
        assert wait_for(lambda: rx.counters["dropped_forward"] == 1)
    finally:
        rx.stop()
        loki.close()
    assert len(loki.bodies) == 3


def test_stalled_loki_never_blocks_receive_and_memory_stays_bounded():
    release = threading.Event()
    rx = m.Receiver(cfg(queue_size=3, batch_size=1), post=lambda body: release.wait(10), out=quiet)
    rx.start()
    PORT[0] = rx.bound_port
    try:
        for i in range(30):
            _send(f"m{i}".encode(), "127.0.0.1")
            time.sleep(0.002)
        assert wait_for(lambda: rx.counters["received"] == 30)
        assert rx.counters["dropped_queue_full"] > 0
        assert rx._q.qsize() <= 3
    finally:
        release.set()
        rx.stop()


def test_shutdown_is_prompt_even_with_loki_down_and_long_backoff():
    def post(body):
        raise m.RetryableError("down")

    rx = m.Receiver(cfg(max_retries=10, backoff=5.0, backoff_max=30.0, flush_timeout=1.0), post=post, out=quiet)
    rx.start()
    PORT[0] = rx.bound_port
    _send(b"hello", "127.0.0.1")
    assert wait_for(lambda: rx.counters["forward_errors"] >= 1)
    t0 = time.monotonic()
    rx.stop(timeout=5)
    assert time.monotonic() - t0 < 4
    assert not any(t.is_alive() for t in rx._threads)


def test_main_fails_closed_without_binding(monkeypatch):
    """Enabled but no allowlist: main() must idle (not bind). Stop it via the event
    its signal handler sets."""
    import signal as _signal

    handlers = {}
    monkeypatch.setattr(m.signal, "signal", lambda sig, h: handlers.__setitem__(sig, h))
    bound = []
    monkeypatch.setattr(m.Receiver, "start", lambda self: bound.append(1))
    result = []
    t = threading.Thread(target=lambda: result.append(m.main({"UNIFI_SYSLOG_ENABLED": "true"})), daemon=True)
    t.start()
    assert wait_for(lambda: _signal.SIGTERM in handlers)
    time.sleep(0.1)
    assert t.is_alive() and not bound  # idling, nothing started
    handlers[_signal.SIGTERM](_signal.SIGTERM, None)
    t.join(3)
    assert result == [0] and not bound
