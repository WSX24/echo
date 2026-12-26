"""Shared-photo handling at the boundary between P4 and the renderer."""

from pydantic import ValidationError


def groups(entries):
    """Only an adjacent text entry may continue the same primary photo."""
    result = []
    for entry in entries:
        if result and entry["layout"] == "text":
            primary = result[-1][0]
            if entry["asset_ids"] == primary["asset_ids"][:1] and entry["time"] == primary["time"]:
                result[-1].append(entry)
                continue
        result.append([entry])
    return result


def read_journal(model, output):
    """Accept native P4 output and shared-photo JSON exported by newer P4."""
    try:
        return model.model_validate(output).model_dump(mode="json")
    except ValidationError as error:
        # P4 51b5c62 rejects even a valid continuation as a repeated photo.
        # Never retry unrelated schema failures with a less strict validator.
        if not all(str(e.get("ctx", {}).get("error")) == "repeated photo" for e in error.errors()):
            raise

    from media.models import Entry

    days = []
    originals = []
    voices = set()
    for day in output["days"]:
        entries = [Entry.model_validate(item).model_dump(mode="json") for item in day["entries"]]
        for entry in entries:
            if entry["voice_id"] in voices:
                raise ValueError("Repeated journal voice")
            voices.add(entry["voice_id"])
        originals.append(entries)
        days.append({**day, "entries": [group[0] for group in groups(entries)]})
    if output["voice_count"] != len(voices):
        raise ValueError("Invalid journal voice count")
    # Validate the visible images, dates and all other fields with P4.
    visible = {**output, "days": days, "voice_count": sum(len(day["entries"]) for day in days)}
    journal = model.model_validate(visible).model_dump(mode="json")
    for day, entries in zip(journal["days"], originals):
        day["entries"] = entries
    journal["voice_count"] = len(voices)
    return journal


def restore_shared_voices(journal, voices):
    """Older P4 drops voices once all bound photos have been used."""
    days = [groups(day["entries"]) for day in journal["days"]]
    selected = {entry["voice_id"] for day in journal["days"] for entry in day["entries"]}
    primaries = {group[0]["asset_ids"][0]: group for rows in days for group in rows}
    for voice in sorted(voices, key=lambda v: (v.recorded_at, v.id)):
        if voice.id in selected or not voice.clean_text.strip():
            continue
        matches = [key for key in voice.asset_ids if key in primaries]
        if len(matches) != 1:
            continue
        group = primaries[matches[0]]
        group.append({
            "time": group[0]["time"], "voice_id": voice.id, "text": voice.clean_text.strip(),
            "layout": "text", "asset_ids": matches,
        })
        journal["voice_count"] += 1
    for day, rows in zip(journal["days"], days):
        day["entries"] = [entry for group in rows for entry in group]
