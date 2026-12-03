# Soary U.S. flight archive index

This repository publishes an index of the latest 24 available months of the
[U.S. Bureau of Transportation Statistics reporting carrier files](https://transtats.bts.gov/PREZIP/).
Each file contains public, completed, non-diverted U.S. domestic segments.

Request `v1/YYYY-MM-DD/BUCKET.json.gz`, where BUCKET is the numeric part of the
flight number modulo 16. This is a gzip-compressed JSON array of rows. Each row
contains the reporting carrier, numeric flight number, origin, destination,
scheduled local departure, actual local departure and arrival, departure delay
in minutes, and actual elapsed minutes. Filter by carrier and number. A published
day always includes all 16 files. See `coverage.json` for the published date range.

GitHub Actions rebuilds the index monthly from the official BTS publication.
To build locally, run `python3 build_index.py --cache /path/to/temp-input --output /path/to/new-output`.

## Arrival forecast files

`forecast/v1/{bucket}.json.gz` serves aggregate on-time statistics for the three latest published months. The bucket is the numeric flight number modulo 64. Each key is the operating carrier code plus flight number, origin, and destination (for example `WN2529|BWI|LAX`). Values count completed arrivals with signed BTS `ArrDelay` in five bands (early, 0–14, 15–29, 30–59, and 60+ minutes late), followed by total minutes among the 15+ minute arrivals. Cancellations, diversions, and missing delay observations are excluded. The optional `route-{bucket}.json.gz` files use keys such as `WN|BWI|LAX` and the sum of the key’s ASCII code points modulo 64. These fallback files combine all reported flights by the same carrier on that route. All files include public BTS records only.

Use `--forecast-only` to generate just these files for local verification or a bundled fallback.

## Aircraft lookup files

`aircraft/v1/YYYY-MM/BUCKET.bin` contains gzip-compressed JSON from U.S. BTS reporting-carrier files. The bucket is the numeric flight number modulo 64. Look up the operating flight and directional route key, such as `WN2373|DCA|MCI`, then the service day of month without a leading zero. The value is a tail number or a list of `[scheduled departure, actual departure, tail]` entries when multiple segments share that key and date. Cancelled and diverted flights are excluded. All 64 buckets are published for each completed month. The files contain public flight records.

`aircraft/coverage.json` lists the first and latest published months. Historical coverage starts in January 2015. GitHub Actions restores the frozen 2015–September 2026 baseline from the `aircraft-v1` release, adds later BTS months, and publishes the aircraft and flight indexes together. Local builds can use `python3 build_aircraft_index.py --cache /path/to/temp-input --output /path/to/site`.
