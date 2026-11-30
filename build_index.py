"""Build the rolling public BTS lookup files served by Soary."""
import argparse
import calendar
import csv
import gzip
import io
import json
import re
import shutil
import subprocess
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

BTS = "https://transtats.bts.gov/PREZIP/"
ARCHIVE = "On_Time_Reporting_Carrier_On_Time_Performance_1987_present_"
BUCKETS = 16
FORECAST_BUCKETS = 64
FORECAST_MONTHS = 3
FIELDS = (
    "Origin", "Dest", "CRSDepTime", "DepTime", "ArrTime", "DepDelay",
    "ActualElapsedTime",
)


def published_months():
    with urlopen(BTS, timeout=45) as response:
        listing = response.read().decode()
    all_months = {
        (int(year), int(month))
        for year, month in re.findall(rf"{ARCHIVE}(\d{{4}})_(\d{{1,2}})\.zip", listing)
    }
    months = sorted(all_months)[-24:]
    if len(months) != 24 or any(
        y2 * 12 + m2 != y1 * 12 + m1 + 1
        for (y1, m1), (y2, m2) in zip(months, months[1:])
    ):
        raise ValueError("BTS listing does not contain 24 consecutive months")
    return months


def build_month(job):
    (year, month), cache, output, include_forecast, forecast_only = job
    stem = f"{year}-{month:02d}"
    filename = f"{ARCHIVE}{year}_{month}.zip"
    archive = cache / f"bts-{stem}.zip"
    if not archive.exists():
        temporary = archive.with_suffix(".part")
        subprocess.run(
            ["curl", "--fail", "--silent", "--show-error", "--retry", "3",
             "--connect-timeout", "20", "--max-time", "240", "--output",
             str(temporary), BTS + filename],
            check=True,
        )
        temporary.replace(archive)

    shards = defaultdict(list)
    forecast = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
    published_days = set()
    with ZipFile(archive) as zipped:
        name, = [member for member in zipped.namelist() if member.lower().endswith(".csv")]
        with zipped.open(name) as member:
            for row in csv.DictReader(io.TextIOWrapper(member, encoding="utf-8-sig")):
                day = row["FlightDate"]
                if not day.startswith(stem + "-"):
                    raise ValueError(f"Unexpected flight date {day} in {filename}")
                published_days.add(day)
                if row["Cancelled"] not in ("0", "0.00") or row["Diverted"] not in ("0", "0.00"):
                    continue
                carrier = row["Reporting_Airline"]
                number = int(row["Flight_Number_Reporting_Airline"])
                if not forecast_only:
                    shards[day, number % BUCKETS].append(
                        [carrier, number, *(row[field] for field in FIELDS)]
                    )
                if include_forecast:
                    add_arrival(forecast, row, carrier, number)

    expected_days = {
        f"{stem}-{day:02d}" for day in range(1, calendar.monthrange(year, month)[1] + 1)
    }
    if published_days != expected_days or (not forecast_only and not shards):
        raise ValueError(f"Missing flight records in {filename}")
    for day in sorted(expected_days) if not forecast_only else ():
        directory = output / "v1" / day
        directory.mkdir(parents=True)
        for bucket in range(BUCKETS):
            data = json.dumps(shards[day, bucket], separators=(",", ":")).encode()
            (directory / f"{bucket}.json.gz").write_bytes(gzip.compress(data, compresslevel=6, mtime=0))
    print(f"Indexed {stem}: {sum(map(len, shards.values())):,} lookup rows, "
          f"{len(forecast):,} forecast keys", flush=True)
    return dict(forecast)


def add_arrival(counts_by_flight, row, carrier, number):
    # BTS ArrDelay is an integer difference expressed with a decimal suffix.
    delay = row["ArrDelay"]
    match = re.fullmatch(r"(-?\d+)(?:\.0+)?", delay)
    if not match:
        return
    minutes = int(match[1])
    origin, destination = row["Origin"], row["Dest"]
    if not all(re.fullmatch(r"[A-Z]{3}", code) for code in (origin, destination)):
        return
    counts = counts_by_flight[f"{carrier}{number}|{origin}|{destination}"]
    if minutes < 0:
        counts[0] += 1
    elif minutes < 15:
        counts[1] += 1
    else:
        counts[2 if minutes < 30 else 3 if minutes < 60 else 4] += 1
        counts[5] += minutes


def write_forecast(output, months, samples):
    totals = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
    for month in samples:
        for key, counts in month.items():
            totals[key] = [left + right for left, right in zip(totals[key], counts)]
    if not totals:
        raise ValueError("Missing forecast measurements")
    buckets = [dict() for _ in range(FORECAST_BUCKETS)]
    routes = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
    for key, counts in sorted(totals.items()):
        designator, origin, destination = key.split("|")
        number = int(designator[2:])
        buckets[number % FORECAST_BUCKETS][key] = counts
        route = f"{designator[:2]}|{origin}|{destination}"
        routes[route] = [left + right for left, right in zip(routes[route], counts)]
    route_buckets = [dict() for _ in range(FORECAST_BUCKETS)]
    for key, counts in sorted(routes.items()):
        bucket = sum(map(ord, key)) % FORECAST_BUCKETS
        route_buckets[bucket][key] = counts
    first_year, first_month = months[0]
    last_year, last_month = months[-1]
    first = f"{first_year}-{first_month:02d}-01"
    last = f"{last_year}-{last_month:02d}-{calendar.monthrange(last_year, last_month)[1]}"
    folder = output / "forecast" / "v1"
    folder.mkdir(parents=True)
    for prefix, group in (("", buckets), ("route-", route_buckets)):
        for number, flights in enumerate(group):
            data = json.dumps({"first": first, "last": last, "flights": flights},
                              separators=(",", ":")).encode()
            file = folder / f"{prefix}{number}.json.gz"
            file.write_bytes(gzip.compress(data, compresslevel=6, mtime=0))
    print(f"Forecast {first} through {last}: {len(totals):,} exact flight routes", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--forecast-only", action="store_true")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    args.output.mkdir(parents=True, exist_ok=False)
    months = published_months()
    forecast_months = months[-FORECAST_MONTHS:]
    indexed_months = forecast_months if args.forecast_only else months
    jobs = [
        (month, args.cache, args.output, month in forecast_months, args.forecast_only)
        for month in indexed_months
    ]
    with ProcessPoolExecutor(max_workers=args.workers) as workers:
        samples = list(workers.map(build_month, jobs))
    write_forecast(args.output, forecast_months, samples)
    if args.forecast_only:
        return
    first_year, first_month = months[0]
    last_year, last_month = months[-1]
    (args.output / "coverage.json").write_text(json.dumps({
        "first": f"{first_year}-{first_month:02d}-01",
        "last": f"{last_year}-{last_month:02d}-{calendar.monthrange(last_year, last_month)[1]}",
        "source": BTS,
    }) + "\n")
    shutil.copyfile(Path(__file__).with_name("index.html"), args.output / "index.html")


if __name__ == "__main__":
    main()
