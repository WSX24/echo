import wave
from functools import lru_cache
from threading import Lock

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


def transcribe(path):
    """Read local PCM16 WAV. Timestamps refer to spoken tokens, excluding punctuation."""
    with wave.open(str(path), "rb") as audio:
        if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (16000, 1, 2):
            raise ValueError("expected 16 kHz mono PCM16 WAV")
        if not audio.getnframes():
            return parse_result([])
    with _lock:
        return parse_result(_model().generate(input=str(path), batch_size_s=60))
