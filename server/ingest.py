import hashlib
import math
import struct
import wave
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image

from .protocol import ApiError, unsupported

SAMPLE_RATE = 16000
MAX_ORIGINAL = 64 * 1024 * 1024
MAX_META = 128 * 1024
MAX_BODY = MAX_ORIGINAL + MAX_META + 16 * 1024
FILE_LIMITS = {"photo": 2 * 1024 * 1024, "audio_chunk": 60_000, "original": MAX_ORIGINAL}


@contextmanager
def temporary_path(directory):
    with NamedTemporaryFile(dir=directory, delete=False) as file:
        path = Path(file.name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def stage(source, destination, limit):
    hash_state = hashlib.sha256()
    length = 0
    with destination.open("wb") as file:
        while block := source.read(1024 * 1024):
            length += len(block)
            if length > limit:
                raise ApiError(413, "FILE_TOO_LARGE", "上传文件超过大小限制")
            hash_state.update(block)
            file.write(block)
    return hash_state.hexdigest()


def check_photo(path, *, thumbnail=False):
    try:
        with Image.open(path, formats=("JPEG",) if thumbnail else ("JPEG", "PNG")) as image:
            suffix = ".jpg" if image.format == "JPEG" else ".png"
            if thumbnail and max(image.size) > 512:
                raise unsupported("缩略图最长边须在 512 像素以内")
            image.verify()
        with Image.open(path, formats=("JPEG", "PNG")) as image:
            image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise unsupported("图片无法解码或格式不受支持") from None
    return suffix


def check_chunk(path, duration_ms):
    try:
        with wave.open(str(path), "rb") as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, SAMPLE_RATE):
                raise unsupported("音频分片须为 16 kHz 单声道 PCM16 WAV")
            frames = audio.getnframes()
            if not frames or len(audio.readframes(frames)) != 2 * frames:
                raise unsupported("音频分片不完整")
    except (wave.Error, EOFError, struct.error):
        raise unsupported("音频分片无法解码") from None
    if abs(frames * 1000 / SAMPLE_RATE - duration_ms) >= 1:
        raise unsupported("音频分片声明时长与实际时长不符")
    return frames


def combine_audio(destination, chunks):
    with wave.open(str(destination), "wb") as output:
        output.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        for path, frames in chunks:
            with wave.open(str(path), "rb") as source:
                pcm = source.readframes(frames)
                if len(pcm) != 2 * frames or source.getnframes() != frames:
                    raise ValueError("Stored WAV part does not match the registered frame count")
                output.writeframesraw(pcm)


def duration_ms(frames):
    return math.ceil(frames * 1000 / SAMPLE_RATE)
