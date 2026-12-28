import logging
import re
import wave
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

import numpy as np

_lock = Lock()


@lru_cache(maxsize=1)
def _model():
    from funasr import AutoModel
    return AutoModel(model="paraformer-zh", vad_model="fsmn-vad", punc_model="ct-punc",
                     device="cpu", disable_update=True, trust_remote_code=False)


def parse_result(results):
    if not results:
        return {"clean_text": "", "timestamps_ms": []}
    result = results[0]
    text = result["text"].strip()
    if not text:
        return {"clean_text": "", "timestamps_ms": []}
    times = result.get("timestamp")
    if not times:
        raise ValueError("ASR returned text without timestamps")
    spans = []
    for start, end in times:
        if not 0 <= start < end or (spans and start < spans[-1][0]):
            raise ValueError("invalid ASR timestamp")
        spans.append([int(start), int(end)])
    return {"clean_text": text, "timestamps_ms": spans}


def _early_release(frames, start, end, floor, loud):
    """Extend only through connected energy that settles into measured quiet."""
    cut = end // 10
    if end - start < 60 or cut + 12 > len(frames):
        return None
    # AC levels exclude DC offsets. Require energy across the decoder boundary.
    levels = np.std(frames[cut - 5:cut + 40].astype(np.float32), axis=1)
    gate = max(2 * floor, .08 * loud, 20)
    if np.count_nonzero(levels[:5] > gate) < 4:
        return None
    active = levels[5:] > gate
    # Stop before a separated click or a new phrase. A sustained background
    # without a quiet interval is insufficient evidence to move the boundary.
    breaks = np.flatnonzero(np.convolve((~active).astype(int), np.ones(4), "valid") == 4)
    if not len(breaks):
        return None
    stop = int(breaks[0])
    if not 8 <= stop <= 32 or active[:stop].mean() < .8:
        return None
    if np.median(levels[5:5 + stop]) > .5 * loud:
        return None
    # Brief broadband noise can also have a clean end. Only extend a
    # periodic release, with evidence from the first and last 40 ms.
    for window in (frames[cut:cut + 4], frames[cut + stop - 4:cut + stop]):
        signal = window.astype(np.float64).ravel()
        signal -= signal.mean()
        corr = np.correlate(signal, signal, mode="full")[len(signal)-1:]
        if corr[0] <= 0 or corr[40:201].max() < .45 * corr[0]:
            return None
    return (cut + stop + 2) * 10


def _refine_ends(pcm, spans):
    """Use sustained speech near pauses, leaving continuous speech unchanged."""
    frames = pcm[:len(pcm) // 160 * 160].reshape(-1, 160)
    if len(frames) < 20 or not spans:
        return
    rms = np.sqrt(np.mean(frames.astype(np.float32) ** 2, axis=1))
    floor, loud = np.percentile(rms, [20, 95])
    if loud < max(100, 2 * floor):
        return
    # Require speech in at least two of three 10 ms frames.
    active = np.convolve((rms > floor + .20 * (loud - floor)).astype(int),
                         [1, 1, 1], mode="same") >= 2
    for i, (start, end) in enumerate(spans):
        limit = spans[i + 1][0] if i + 1 < len(spans) else len(pcm) // 16
        if end > limit:
            continue
        if i + 1 < len(spans) and limit - end < 100:
            continue
        if i == len(spans) - 1:
            extended = _early_release(frames, start, end, floor, loud)
            if extended is not None:
                spans[i][1] = extended
                continue
        last = None
        for k in range(start // 10, min(len(active), (end + 240) // 10, limit // 10)):
            if active[k]:
                last = (k + 1) * 10
            elif last is not None and k * 10 >= max(start + 200, last + 120):
                break
        # A loud earlier syllable can mask a softer final vowel. Use a
        # local noise reference only when the decoder left a quiet tail.
        threshold = max(2 * floor, .08 * loud)
        if i == len(spans) - 1 and end - start >= 300:
            stop = end // 10
            noise = rms[stop - 12:stop]
            local = np.median(noise) if len(noise) == 12 else floor
            if local <= floor and np.max(noise) <= max(2 * local, floor):
                threshold = max(2 * local, .08 * loud)
                if last is None:
                    first = (start + 9) // 10
                    levels = np.std(frames[first:stop].astype(np.float32), axis=1)
                    # Require a sustained onset, not a click in trailing silence.
                    runs = np.convolve((levels > threshold).astype(int), np.ones(6), "valid")
                    voiced = np.flatnonzero(runs >= 5)
                    if len(voiced) and voiced[0] < 18 and np.all(np.diff(voiced) <= 6):
                        last = int(first + voiced[-1] + 6) * 10
        if last is None:
            continue
        # Retain weak release sounds. Only extend into gaps, never into another token.
        if i + 1 < len(spans):
            if last > end:
                spans[i][1] = min(limit, last + 40)
        elif end > last:
            # Let the release settle for 20 ms, then require a full 100 ms
            # near the noise floor before using the shorter trailing pad.
            offset = last // 10 + 2
            tail = rms[offset:offset + 10]
            quiet = len(tail) == 10 and np.max(tail) <= floor + .05 * (loud - floor)
            if quiet or end - last >= 120:
                pad = 40 if quiet else 60
                # Follow a continuous softer vowel after the strong frames.
                # Stop at a break, so a later click cannot revive the tail.
                if not quiet:
                    release = frames[offset:min(end // 10, last // 10 + 18)]
                    weak = np.std(release.astype(np.float32), axis=1) > threshold
                    for j in range(len(weak) - 5):
                        if weak[j:j + 6].sum() < 4:
                            break
                        pad = max(pad, (j + 6) * 10 + 40)
                spans[i][1] = min(end, max(start + 100, last + pad))


def _split_internal_pause(pcm, spans):
    """Revisit a long joined token only with one clear break between voiced runs."""
    if len(spans) < 2:
        return
    frames = pcm[:len(pcm) // 160 * 160].reshape(-1, 160)
    rms = np.sqrt(np.mean(frames.astype(np.float32) ** 2, axis=1))
    for current, following in zip(spans, spans[1:]):
        start, end = current
        if end != following[0] or end - start < 400 or following[1] - end > 300:
            continue
        first = (start + 9) // 10
        levels = rms[first:end // 10]
        if len(levels) < 40 or np.max(levels) < 500:
            continue
        quiet = levels < 50
        edges = np.flatnonzero(np.diff(np.r_[False, quiet, False]))
        gaps = [(a, b) for a, b in edges.reshape(-1, 2) if b - a >= 6]
        if len(gaps) != 1:
            continue
        a, b = gaps[0]
        if a < 12 or not 10 <= len(levels) - b <= 20 or b - a > 15:
            continue
        if min(np.median(levels[a-8:a]), np.median(levels[b:b+8])) < 500:
            continue
        boundary = int((first + (a + b) / 2) * 10)
        if following[1] - boundary <= 450:
            current[1] = following[0] = boundary


def _refine_releases(pcm, spans):
    """Shorten a fading release without moving the following syllable."""
    if len(spans) < 5:
        return
    typical = int(np.median([end - start for start, end in spans]))
    window = np.hanning(160)
    for current, following in zip(spans, spans[1:]):
        start, end = current
        duration = end - start
        gap = following[0] - end
        if (not 0 <= gap <= 20 or not 240 <= duration <= 600
                or duration <= max(typical, following[1] - following[0])
                or end * 16 > len(pcm)):
            continue
        # Anchor complete 10 ms frames at the end, including non-grid starts.
        frames = pcm[end*16 - (duration // 10)*160:end*16].reshape(-1, 160)
        rms = np.sqrt(np.mean(frames.astype(np.float32) ** 2, axis=1))
        loud = np.percentile(rms, 90)
        if loud < 100 or (gap == 0 and rms[-3:].mean() > .30 * loud):
            continue
        # Ignore low-frequency voicing. Require a sustained 6 dB drop above 500 Hz.
        spectrum = np.fft.rfft(frames * window)
        power = (np.abs(spectrum[:, 5:]) ** 2).sum(axis=1)
        peak = np.percentile(power, 90)
        if peak <= 0:
            continue
        last = np.flatnonzero(power >= peak * .25)[-1]
        tail = int(len(power) - last - 1) * 10
        if tail >= 30:
            # Keep a release frame, never trim below the local median.
            trim = min(tail - 10, duration - typical, max(20, duration - 240), 60)
            current[1] -= trim


def _review_suffix(model, pcm, result):
    """Recheck a lone Latin suffix only when both speed variants agree."""
    text = "".join(c for c in result["clean_text"] if c.isalnum())
    if (not re.fullmatch(r"[一-鿿]{6,}[a-zA-Z]", text)
            or len(text) != len(result["timestamps_ms"]) or len(pcm) > 30 * 16000):
        return
    candidates = []
    with TemporaryDirectory() as folder:
        for speed in (.95, 1.05):
            path = Path(folder) / f"{speed}.wav"
            samples = np.interp(np.arange(0, len(pcm), speed), np.arange(len(pcm)), pcm)
            with wave.open(str(path), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                wav.writeframes(samples.astype("<i2").tobytes())
            alt = parse_result(model.generate(input=str(path), batch_size_s=60))
            word = "".join(c for c in alt["clean_text"] if c.isalnum())
            if (len(alt["timestamps_ms"]) != len(text) or word[:-1] != text[:-1]
                    or not re.fullmatch(r"[一-鿿]", word[-1:])):
                return
            candidates.append((word, alt["clean_text"]))
    if candidates[0][0] == candidates[1][0]:
        # Original token count and time axis remain unchanged.
        result["clean_text"] = candidates[0][1]


def transcribe(path):
    """Read local PCM16 WAV. Timestamps refer to spoken tokens, excluding punctuation."""
    with wave.open(str(path), "rb") as audio:
        if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (16000, 1, 2):
            raise ValueError("expected 16 kHz mono PCM16 WAV")
        if not audio.getnframes():
            return parse_result([])
        pcm = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
    with _lock:
        model = _model()
        result = parse_result(model.generate(input=str(path), batch_size_s=60))
        try:
            _review_suffix(model, pcm, result)
        except (OSError, RuntimeError, ValueError, KeyError, wave.Error):
            logging.getLogger(__name__).warning("ASR suffix review unavailable, keeping original")
    _refine_ends(pcm, result["timestamps_ms"])
    _split_internal_pause(pcm, result["timestamps_ms"])
    if re.fullmatch(r"[一-鿿]+", "".join(c for c in result["clean_text"] if c.isalnum())):
        _refine_releases(pcm, result["timestamps_ms"])
    return result
