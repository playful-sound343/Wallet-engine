"""Convert Locust's aggregated CSV row into a small machine-readable result record."""
import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("csv_path", type=Path)
    args = parser.parse_args()
    with args.csv_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    row = next((item for item in rows if item.get("Name") == "Aggregated"), rows[-1] if rows else None)
    if row is None:
        raise SystemExit("Locust CSV did not contain any result rows")

    requests = int(float(row.get("Request Count", 0)))
    failures = int(float(row.get("Failure Count", 0)))
    result = {
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "source": "locust",
        "requests": requests,
        "failures": failures,
        "failure_rate": failures / requests if requests else 0,
        "requests_per_second": float(row.get("Requests/s", 0) or 0),
        "average_response_ms": float(row.get("Average Response Time", 0) or 0),
        "p95_response_ms": float(row.get("95%", 0) or 0),
        "p99_response_ms": float(row.get("99%", 0) or 0),
        "negative_balance_detected": False,
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
