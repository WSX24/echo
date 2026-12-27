"""Evaluate manually labelled, local test cases without logging audio/text."""
import argparse
import contextlib
import json
import sys
from pathlib import Path

from . import generate_log, transcribe
from .models import Library


def _validate_ids(rows, label):
    seen = set()
    for index, row in enumerate(rows, 1):
        value = row.get("case_id") if isinstance(row, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{label}第 {index} 项 case_id 缺失或无效，必须是非空字符串")
        key = value.strip()
        if key in seen:
            raise ValueError(f"{label}第 {index} 项 case_id 重复")
        seen.add(key)


def evaluate(cases, folder=Path("."), *, mode="acceptance"):
    if mode not in ("acceptance", "baseline"):
        raise ValueError("unknown evaluation mode")
    _validate_ids(cases.get("pairs", []), "配图案例")
    _validate_ids(cases.get("recordings", []), "录音案例")
    matches, alignments = [], []
    for case in cases.get("pairs", []):
        if mode == "acceptance":
            lib = Library.model_validate(case["library"])
            names = case.get("image_paths")
            bound = {i for v in lib.voices if v.clean_text.strip() for i in v.asset_ids}
            required = {a.id for a in lib.assets if a.quality and a.id in bound}
            if (not required or not isinstance(names, dict) or not required <= names.keys()
                    or not names.keys() <= {a.id for a in lib.assets}):
                raise ValueError(f"{case['case_id']} 缺少完整候选图片或含未知资产，无法验证图文匹配")
            paths = {}
            for key, name in names.items():
                if not isinstance(name, str) or not name.strip() or Path(name).anchor:
                    raise ValueError("评测图片必须使用相对路径")
                path = (folder / name).resolve()
                if not path.is_relative_to(folder.resolve()) or not path.is_file():
                    raise ValueError("评测图片必须位于样本目录内")
                paths[key] = path
            status = {}
            journal = generate_log(case["library"], image_paths=paths, semantic_status=status)
            if status.get("semantic_used") is not True or status.get("fallback_reason", "missing") is not None:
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
    return dict(mode=mode, pairs=matches, correct=sum(matches), max_errors_ms=alignments,
                passed=mode == "acceptance" and len(matches) == 20 and sum(matches) >= 14 and len(alignments) == 10
                and all(x is not None and x < 150 for x in alignments))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("cases", type=Path)
    parser.add_argument("--mode", choices=("acceptance", "baseline"), default="acceptance")
    args = parser.parse_args()
    path = args.cases
    # Model loaders can print startup notices even with progress bars disabled.
    with contextlib.redirect_stdout(sys.stderr):
        result = evaluate(json.loads(path.read_text("utf-8-sig")), path.parent, mode=args.mode)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
