#!/usr/bin/env python3
"""Convert a downloaded DB-IP Country Lite CSV.gz into the receiver's local DB.

Usage: build-unifi-country-db.py input.csv.gz output.sqlite3
Data: https://db-ip.com/db/download/ip-to-country-lite (CC BY 4.0).
No addresses or logs are sent anywhere. Download the monthly file separately.
Restart only the receiver after replacement to clear its bounded lookup cache.
"""
import csv
import gzip
import ipaddress
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile


def build(source, destination):
    destination = Path(destination)
    fd, temporary = tempfile.mkstemp(prefix=destination.name + ".", dir=destination.parent)
    os.close(fd)
    db = sqlite3.connect(temporary)
    try:
        db.execute("CREATE TABLE ranges(version INTEGER, start BLOB, end BLOB, country TEXT, PRIMARY KEY(version,start)) WITHOUT ROWID")
        count = 0
        previous = {}
        with gzip.open(source, "rt", encoding="utf-8", newline="") as data:
            for start, end, country in csv.reader(data):
                a, b = ipaddress.ip_address(start), ipaddress.ip_address(end)
                if a.version != b.version or a > b or not re.fullmatch(r"[A-Z]{2}", country):
                    raise ValueError("Invalid country database row")
                if a.version in previous and a <= previous[a.version]:
                    raise ValueError("Overlapping or unsorted country database ranges")
                previous[a.version] = b
                db.execute("INSERT INTO ranges VALUES(?,?,?,?)", (a.version, a.packed, b.packed, country))
                count += 1
        if count < 100000:
            raise ValueError("Country database is unexpectedly small; keeping the existing file")
        db.execute("CREATE TABLE metadata(source TEXT, filename TEXT, imported_at TEXT)")
        db.execute("INSERT INTO metadata VALUES(?,?,datetime('now'))", ("DB-IP Lite CC BY 4.0 https://db-ip.com", Path(source).name))
        db.commit()
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Country database integrity check failed")
        db.close()
        os.chmod(temporary, 0o644)
        os.replace(temporary, destination)
        return count
    finally:
        db.close()
        if os.path.exists(temporary):
            os.unlink(temporary)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    print(f"Imported {build(*sys.argv[1:])} country ranges")
