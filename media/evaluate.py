"""Evaluate manually labelled, local test cases without logging audio/text."""
import argparse
import json
from pathlib import Path

from . import generate_log, transcribe


def evaluate(cases, folder):
    matches, alignments = [], []
    for case in cases.get("pairs", []):
        if "image_paths" in case:
            paths = {}
            for key, name in case["image_paths"].items():
                path = (folder / name).resolve()
                if not path.is_relative_to(folder.resolve()) or not path.is_file():
                    raise ValueError("评测图片必须位于样本目录内")
                paths[key] = path
            trace = {}
            journal = generate_log(case["library"], image_paths=paths, diagnostics=trace)
            if not trace or any(row["cosine"] is None for row in trace.values()):
                raise ValueError("评测缺少模型或候选图片，无法验证图文匹配")
        else:
            journal = generate_log(case["library"])
        selected = next((e["asset_ids"] for day in journal["days"] for e in day["entries"]
                         if e["voice_id"] == case["voice_id"]), [])
        matches.append(bool(selected) and set(selected) <= set(case["acceptable_ids"]))
    for case in cases.get("recordings", []):
        actual = transcribe(folder / case["wav"])
        text = "".join(c for c in actual["clean_text"] if c.isalnum())
        ref = case["timestamps_ms"]
        got = actual["timestamps_ms"]
        if not ref or text != case["spoken"] or len(ref) != len(got) or len(ref) != len(text):
            alignments.append(None)
            continue
        alignments.append(max(max(abs(a-c), abs(b-d)) for (a,b),(c,d) in zip(ref, got)))
    return dict(pairs=matches, correct=sum(matches), max_errors_ms=alignments,
                passed=len(matches) == 20 and sum(matches) >= 14 and len(alignments) == 10
                and all(x is not None and x < 150 for x in alignments))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("cases", type=Path)
    path = parser.parse_args().cases
    print(json.dumps(evaluate(json.loads(path.read_text("utf-8-sig")), path.parent), indent=2))
