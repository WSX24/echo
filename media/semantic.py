"""Optional local Chinese-CLIP ranking. No network or model downloads at inference."""
import hashlib
import logging
import pickle
from functools import lru_cache
from pathlib import Path
from threading import RLock

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent / ".cache" / "clip"
WEIGHTS = ROOT / "pytorch_model.bin"
DIGEST = "7b7b583c210c867410bc6bdb8a55fe14eec62999e0a9ea31ff222dc501f9cfbe"
_LOCK = RLock()
log = logging.getLogger(__name__)


class SemanticUnavailable(RuntimeError):
    """Optional dependencies or the local checkpoint could not be loaded."""


@lru_cache(maxsize=1)
def _load():
    try:
        return _load_checkpoint()
    except (ImportError, OSError, ValueError, RuntimeError, EOFError, pickle.UnpicklingError) as exc:
        raise SemanticUnavailable("Chinese-CLIP unavailable") from exc


def _load_checkpoint():
    if not WEIGHTS.is_file() or not (ROOT / "vocab.txt").is_file():
        raise FileNotFoundError("Chinese-CLIP weights or vocabulary missing")
    import torch
    from transformers import BertTokenizer, ChineseCLIPModel

    h = hashlib.sha256()
    with WEIGHTS.open("rb") as source:
        for block in iter(lambda: source.read(1048576), b""):
            h.update(block)
    if h.hexdigest() != DIGEST:
        raise ValueError("Chinese-CLIP checksum mismatch")
    tokenizer = BertTokenizer(vocab=str(ROOT / "vocab.txt"))
    model, info = ChineseCLIPModel.from_pretrained(
        str(ROOT), local_files_only=True, weights_only=True,
        use_safetensors=False, output_loading_info=True)
    if info.get("missing_keys") or info.get("mismatched_keys"):
        raise ValueError("Chinese-CLIP incomplete checkpoint")
    return torch, tokenizer, model.eval()


def _unit(features):
    tensor = getattr(features, "pooler_output", features)
    return (tensor / tensor.norm(dim=-1, keepdim=True).clamp_min(1e-8)).cpu().numpy()


def image_vectors(paths):
    """Map asset IDs to normalized embeddings. Only pass trusted server paths."""
    if not paths:
        return {}
    with _LOCK:
        torch, _, model = _load()
        vectors = {}
        items = list(paths.items())
        for start in range(0, len(items), 4):
            batch = {}
            for key, path in items[start:start + 4]:
                try:
                    buf = np.fromfile(path, np.uint8)
                    img = cv2.imdecode(buf, cv2.IMREAD_COLOR) if buf.size else None
                    if img is None:
                        raise OSError("Image decoding failed")
                    img = cv2.resize(img, (224, 224), interpolation=cv2.INTER_AREA)
                except (OSError, cv2.error):
                    log.warning("Cannot read image for asset %s", key, exc_info=True)
                    continue
                rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB) / 255.
                batch[key] = ((rgb - [.48145466, .4578275, .40821073]) /
                              [.26862954, .26130258, .27577711]).transpose(2, 0, 1)
            if batch:
                pixels = torch.tensor(np.stack(list(batch.values())), dtype=torch.float32)
                with torch.inference_mode():
                    features = model.get_image_features(pixel_values=pixels)
                    vectors.update(zip(batch, _unit(features)))
        return vectors


def similarities(lib, vectors):
    """Cosine similarity per binding. Never compare partial candidate groups."""
    ids = {a.id for a in lib.assets if a.quality}
    groups = [(v, [k for k in v.asset_ids if k in ids]) for v in lib.voices
              if v.clean_text.strip()]
    groups = [(v, keys) for v, keys in groups if keys and all(k in vectors for k in keys)]
    if not groups:
        return {}
    with _LOCK:
        torch, tokenizer, model = _load()
        result = {}
        for start in range(0, len(groups), 16):
            chunk = groups[start:start + 16]
            inputs = tokenizer([v.clean_text for v, _ in chunk], padding=True,
                               truncation=True, max_length=52, return_tensors="pt")
            with torch.inference_mode():
                texts = _unit(model.get_text_features(**inputs))
            for (v, keys), text in zip(chunk, texts):
                result[v.id] = {i: float(text @ vectors[i]) for i in keys}
        return result


def relative_scores(cosines):
    """Bounded relative preference. Ties stay equal; tiny gaps remain tiny."""
    values = {}
    for voice, row in cosines.items():
        if not row:
            continue
        best = max(row.values())
        for key, value in row.items():
            values[voice, key] = float(np.exp((value - best) / .04))
    return values
