"""Optional end-to-end smoke test with a local Mandarin WAV and photo."""
import argparse
import json
from pathlib import Path

from . import Journal, analyze, generate_log, search, transcribe


def run(wav, image):
    lib = json.loads(Path(__file__).with_name("example.json").read_text("utf8"))
    metrics = analyze(image)
    if metrics["quality"] == 0:
        raise ValueError("test image is too dark, bright or blurry")
    lib["assets"][0].update(metrics)
    speech = transcribe(wav)
    text = speech["clean_text"]
    if not text or not speech["timestamps_ms"]:
        raise ValueError("no speech detected")
    lib["voices"][0]["clean_text"] = text
    journal = Journal.model_validate(generate_log(lib))
    hits = search([lib], text)
    if len(hits) != 1 or hits[0]["asset_id"] != journal.days[0].entries[0].asset_ids[0]:
        raise ValueError("search result does not match journal")
    return dict(quality=metrics["quality"], characters=sum(c.isalnum() for c in text),
                timestamps=len(speech["timestamps_ms"]), entries=journal.voice_count,
                hits=len(hits), punctuation=any(c in "。！？，、；,.?!" for c in text))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("wav", type=Path)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.wav, args.image), indent=2))
