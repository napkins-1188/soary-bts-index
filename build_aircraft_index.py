"""Build compact BTS tail-number buckets for Soary.

Each gzip file covers one service month and one of 64 flight-number buckets.
The entire archive stays at build time. Soary downloads only needed buckets.
"""
import argparse
import calendar
import csv
import gzip
import io
import json
import re
import subprocess
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from build_index import ARCHIVE, BTS

BUCKETS = 64
FIRST_MONTH = "2015-01"
FIELDS = (
    "FlightDate", "Reporting_Airline", "Flight_Number_Reporting_Airline",
    "Origin", "Dest", "CRSDepTime", "DepTime", "Tail_Number", "Cancelled", "Diverted",
)
TAIL = re.compile(r"N[1-9][0-9A-HJ-NP-Z]{0,4}\Z")


def months_available():
    with urlopen(BTS, timeout=45) as response:
        listing = response.read().decode()
    return sorted({
        f"{int(year):04d}-{int(month):02d}"
        for year, month in re.findall(rf"{ARCHIVE}(\d{{4}})_(\d{{1,2}})\.zip", listing)
    })


def month_number(month):
    year, number = map(int, month.split("-"))
    return year * 12 + number


def build_month(job):
    month, cache, output = job
    destination = output / month
    if all((destination / f"{n}.bin").is_file() for n in range(BUCKETS)):
        return month

    year, number = map(int, month.split("-"))
    archive = cache / f"bts-{month}.zip"
    if not archive.exists():
        partial = archive.with_suffix(".part")
        subprocess.run(
            ["curl", "--fail", "--silent", "--show-error", "--retry", "4",
             "--retry-delay", "2", "--connect-timeout", "20", "--max-time", "180",
             "--output", str(partial), f"{BTS}{ARCHIVE}{year}_{number}.zip"],
            check=True,
        )
        partial.replace(archive)

    buckets = [defaultdict(dict) for _ in range(BUCKETS)]
    days = set()
    with ZipFile(archive) as zipped:
        member, = (name for name in zipped.namelist() if name.lower().endswith(".csv"))
        with zipped.open(member) as source:
            rows = csv.reader(io.TextIOWrapper(source, encoding="utf-8-sig"))
            header = next(rows)
            fields = [header.index(field) for field in FIELDS]
            for row in rows:
                date, carrier, number_text, origin, dest, scheduled, actual, tail, cancelled, diverted = (
                    row[field] for field in fields
                )
                day = int(date[-2:])
                if not date.startswith(month + "-"):
                    raise ValueError(f"Unexpected service date {date} in {archive.name}")
                days.add(day)
                if (cancelled not in ("0", "0.00") or diverted not in ("0", "0.00")
                        or not number_text.isascii() or not number_text.isdecimal()):
                    continue
                flight_number = int(number_text)
                key = f"{carrier}{flight_number}|{origin}|{dest}"
                bucket = buckets[flight_number % BUCKETS]
                route = bucket[key]
                tail = tail.strip().upper()
                entry = [scheduled, actual, tail if TAIL.fullmatch(tail) else ""]
                route.setdefault(day, []).append(entry)

    if days != set(range(1, calendar.monthrange(year, number)[1] + 1)) or not any(buckets):
        raise ValueError(f"Incomplete archive {month}")
    destination.mkdir(parents=True, exist_ok=True)
    total = 0
    for number, bucket in enumerate(buckets):
        # A single row needs only its tail. Retain clocks for repeated segments,
        # including blank tails, so the app can reject an ambiguous match.
        compact = {
            key: {
                day: entries[0][2] if len(entries) == 1 else entries
                for day, entries in sorted(route.items())
                if len(entries) > 1 or entries[0][2]
            }
            for key, route in sorted(bucket.items())
        }
        payload = gzip.compress(json.dumps(
            {key: route for key, route in compact.items() if route},
            separators=(",", ":"),
        ).encode(), compresslevel=6, mtime=0)
        path = destination / f"{number}.bin"
        staged = path.with_suffix(".part")
        staged.write_bytes(payload)
        staged.replace(path)
        total += len(payload)
    print(f"{month} {total:,} bytes", flush=True)
    return month


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="Site root")
    parser.add_argument("--first", default=FIRST_MONTH)
    parser.add_argument("--last")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    root = args.output / "aircraft"
    output = root / "v1"
    months = [month for month in months_available()
              if month >= args.first and (args.last is None or month <= args.last)]
    if not months or months[0] != args.first or any(
        month_number(b) - month_number(a) != 1 for a, b in zip(months, months[1:])
    ):
        raise ValueError("Missing months in BTS archive catalog")
    if args.last is not None and months[-1] != args.last:
        raise ValueError("Last requested BTS month is not available")
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        completed = list(pool.map(build_month, ((month, args.cache, output) for month in months)))
    (root / "coverage.json").write_text(json.dumps({
        "first": completed[0], "last": completed[-1], "buckets": BUCKETS,
        "source": BTS,
    }) + "\n")
    print(f"Indexed {len(completed)} months from {completed[0]} to {completed[-1]}", flush=True)


if __name__ == "__main__":
    main()
