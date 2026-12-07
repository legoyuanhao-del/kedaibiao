#!/usr/bin/env python3
"""Aggregate recorded validation outcomes from local evaluation sandboxes."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime
import json
from pathlib import Path
import sys

OUTCOMES = ("first_pass", "l1_recovered", "l2_recovered", "failed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    parser.add_argument("--since", type=datetime.fromisoformat)
    parser.add_argument("--until", type=datetime.fromisoformat)
    parser.add_argument("--video-id", action="append", type=int)
    args = parser.parse_args()
    counts = defaultdict(Counter)
    video_ids = set(args.video_id or [])
    for path in dict.fromkeys(log.resolve() for log in args.logs):
        with path.open(encoding="utf-8") as source:
            for line_number, line in enumerate(source, 1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                    at = datetime.fromisoformat(event["at"])
                    if ((args.since and at < args.since) or (args.until and at >= args.until)
                            or (video_ids and event.get("video_id") not in video_ids)):
                        continue
                    outcome = event["outcome"]
                    if outcome not in OUTCOMES:
                        raise ValueError("unknown outcome")
                    counts[event["provider"] or "", event["model"] or "", event["stage"]][outcome] += 1
                except (ValueError, KeyError, TypeError) as error:
                    parser.exit(2, f"{path}:{line_number}: {error}; use timezone-aware date filters\n")
    writer = csv.writer(sys.stdout)
    writer.writerow(("provider", "model", "stage", "total", *OUTCOMES, "first_pass_percent"))
    for (provider, model, stage), outcomes in sorted(counts.items()):
        total = sum(outcomes.values())
        writer.writerow((provider, model, stage, total, *(outcomes[outcome] for outcome in OUTCOMES),
                         f"{100 * outcomes['first_pass'] / total:.2f}"))


if __name__ == "__main__":
    main()
