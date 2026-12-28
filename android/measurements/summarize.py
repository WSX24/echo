"""Summarize the anonymized PCM measurements without reading any audio."""
import csv
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

METRICS = ("openUs", "callUs", "firstReadUs", "firstPcmUs", "block320Us", "previewUs", "shutterUs")


def summarize(samples):
    groups = defaultdict(list)
    for row in samples:
        groups[row["profile"], row["phase"]].append(row)
    for (profile, phase), rows in sorted(groups.items()):
        valid = [r for r in rows if r["valid"] == "True" and r["fallback"] == "false"
                 and all(int(r[k]) > 0 for k in METRICS)]
        result = dict(profile=profile, phase=phase, attempts=len(rows), valid=len(valid),
                      under120=sum(int(r["firstPcmUs"]) < 120_000 for r in valid))
        for field in METRICS:
            values = sorted(int(r[field]) for r in valid)
            if values:
                result[field + "_p50"] = statistics.median(values)
                result[field + "_p95"] = values[math.ceil(len(values) * .95) - 1]
                result[field + "_max"] = values[-1]
        yield result


if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("redmi-pcm.csv")
    with path.open(encoding="utf-8-sig", newline="") as source:
        fields = ["profile", "phase", "attempts", "valid", "under120"]
        fields.extend(k + suffix for k in METRICS for suffix in ("_p50", "_p95", "_max"))
        writer = csv.DictWriter(sys.stdout, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(summarize(csv.DictReader(source)))
