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
        last = None
        for k in range(start // 10, min(len(active), (end + 240) // 10, limit // 10)):
            if active[k]:
                last = (k + 1) * 10
            elif last is not None and k * 10 >= max(start + 200, last + 120):
                break
        if last is None:
            continue
        # Retain weak release sounds. Only extend into gaps, never into another token.
        if i + 1 < len(spans):
            if last > end:
                spans[i][1] = min(limit, last + 40)
        elif end - last >= 120:
            spans[i][1] = min(end, max(start + 100, last + 60))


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
    return result
