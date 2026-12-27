from collections import defaultdict
from urllib.parse import quote, urlencode

from .models import Journal, Library
from .photos import distance


def score(photo, voice, selected, relevance=0.):
    delta = abs((photo.captured_at - voice.recorded_at).total_seconds())
    proximity = 1 if voice.binding_source == "manual" else 1 / (1 + delta / 30)
    diversity = min((distance(photo, p) for p in selected), default=32)
    if not photo.quality or diversity <= 5:
        return -1
    return (.40 * proximity + .25 * photo.quality + .15 * min(1, diversity / 32)
            + .20 * relevance)


def generate_log(payload, *, image_paths=None, vectors=None, diagnostics=None,
                 semantic_status=None):
    """Optional trusted images or precomputed features. Preserve each nonblank source voice."""
    lib = Library.model_validate(payload)
    photos = {a.id: a for a in lib.assets}
    voices = [v for v in lib.voices if v.clean_text.strip()]
    if not voices:
        raise ValueError("至少留一句声音")
    from .semantic import SemanticUnavailable, image_vectors, similarities, relative_scores, log
    candidates = {v.id: [photos[i] for i in v.asset_ids if photos[i].quality]
                  for v in voices}
    cosines = {}
    reason = None
    if image_paths or vectors:
        bound = {a.id for group in candidates.values() for a in group}
        try:
            if vectors is None:
                vectors = image_vectors({key: image_paths[key] for key in bound if key in image_paths})
            if not bound.intersection(vectors):
                reason = "no_vectors"
            else:
                cosines = similarities(lib, vectors)
                if not bound.issubset(vectors):
                    reason = "incomplete_vectors"
        except SemanticUnavailable:
            log.warning("Semantic ranking unavailable", exc_info=True)
            reason = "model_unavailable"
    relevance = relative_scores(cosines)
    if semantic_status is not None:
        semantic_status.update(semantic_used=bool(relevance), fallback_reason=reason)
    # Reserve a primary image for constrained bindings before allocating extras.
    voices.sort(key=lambda v: (len(candidates[v.id]), v.binding_source != "manual",
                               v.recorded_at, v.id))
    used = defaultdict(list)
    picks = defaultdict(list)
    for extra in (False, True):
        for v in voices:
            group = candidates[v.id]
            chosen = picks[v.id]
            if extra and (not chosen or (len(v.clean_text) < 24 and len(group) < 4)):
                continue
            ranked = []
            for a in group:
                day = a.captured_at.date()
                if chosen and day != chosen[0].captured_at.date():
                    continue
                rank = score(a, v, used[day], relevance.get((v.id, a.id), 0.))
                if diagnostics is not None:
                    entry = diagnostics.setdefault((v.id, a.id), {
                        "cosine": cosines.get(v.id, {}).get(a.id),
                        "semantic_points": round(.20 * relevance.get((v.id, a.id), 0.), 4)})
                    entry["secondary" if extra else "primary"] = round(rank, 4)
                if rank >= 0:
                    ranked.append((-rank, a.captured_at, a.id))
            if ranked:
                a = photos[min(ranked)[2]]
                chosen.append(a)
                used[a.captured_at.date()].append(a)
    days = defaultdict(list)
    captions = defaultdict(list)
    # Only reuse an exact binding when an independent primary was unavailable.
    primaries = {group[0].id for group in picks.values() if group}
    for v in voices:
        group = picks[v.id]
        shared = not group
        if shared:
            options = [a for a in candidates[v.id] if a.id in primaries]
            if not options:
                raise ValueError(f"原话 {v.id} 没有可用的独立或共享配图，请调整绑定")
            group = [min(options, key=lambda a: (
                -score(a, v, [], relevance.get((v.id, a.id), 0.)), a.captured_at, a.id))]
        stamp = group[0].captured_at
        captions[group[0].id].append(dict(time=stamp.strftime("%H:%M"), voice_id=v.id,
                                       text=v.clean_text, asset_ids=[a.id for a in group],
                                       layout="text" if shared else "split" if len(group) == 2 else "full"))
    for key, rows in captions.items():
        rows.sort(key=lambda row: row["layout"] == "text")
        days[photos[key].captured_at.date()].extend(rows)
    return Journal(library_id=lib.id, title=lib.name, date_range=(min(days), max(days)),
                   photo_count=sum(map(len, picks.values())),
                   voice_count=sum(map(len, days.values())),
                   days=[dict(date=d, entries=sorted(rows, key=lambda r: r["time"]))
                         for d, rows in sorted(days.items())]).model_dump(mode="json")


def search(libraries, query):
    term = query.strip().casefold()
    if not term:
        return []
    hits = []
    for payload in libraries:
        lib = Library.model_validate(payload)
        bound = defaultdict(list)
        for v in sorted(lib.voices, key=lambda v: (v.recorded_at, v.id)):
            if not v.clean_text.strip():
                continue
            rank = max((weight for weight, value in [(3, v.clean_text), (2, v.summary),
                        *((2, k) for k in v.keywords)] if term in value.casefold()), default=0)
            for key in v.asset_ids:
                bound[key].append((rank, v))
        for a in lib.assets:
            stamp = a.captured_at
            day = stamp.date().isoformat()
            matches = [(rank, v) for rank, v in bound[a.id] if rank]
            if not matches and term not in lib.name.casefold() and term not in day:
                continue
            rows = matches or bound[a.id]
            voice = rows[0][1] if rows else None
            slot = ("dawn", "morning", "afternoon", "evening")[stamp.hour // 6]
            link = "/library/" + quote(lib.id, safe="") + "?" + urlencode(
                dict(date=day, slot=slot, focus=a.id))
            item = dict(library_id=lib.id, library_name=lib.name, asset_id=a.id, date=day,
                        voice_id=voice.id if voice else None, clean_text=voice.clean_text if voice else "",
                        more_voices=max(0, len(rows)-1), link=link, folded=[])
            order = (-max((r + 1 for r, _ in rows), default=0),
                     -stamp.timestamp(), -a.quality, lib.id, a.id)
            hits.append((order, item))
    visible, groups = [], defaultdict(list)
    for _, item in sorted(hits, key=lambda pair: pair[0]):
        group = groups[item["library_id"], item["voice_id"]]
        if item["voice_id"] and len(group) >= 3:
            group[2]["folded"].append(item)
        else:
            group.append(item)
            visible.append(item)
    return visible
