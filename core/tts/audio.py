"""Audio decoding, resampling, loudness balancing, stitching, and MP3 mastering."""

from __future__ import annotations

import array
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any
import wave

from core.tts.base import TTSError

TARGET_SAMPLE_RATE = 24000
SAMPLE_WIDTH = 2  # 16-bit signed PCM
CHANNELS = 1
FADE_IN_S = 0.015
FADE_OUT_S = 0.020
TARGET_RMS_DBFS = -19.0
MAX_GAIN_DB = 10.0
MIN_GAIN_DB = -10.0
PEAK_CEILING = 30000  # headroom below 32767 to prevent int16 clipping

VOICE_PRE_CHAIN = (
    "highpass=f=75,"
    "acompressor=threshold=-22dB:ratio=2.5:attack=8:release=110:makeup=3,"
    "alimiter=limit=0.88:attack=3:release=40:level=false"
)


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def require_ffmpeg() -> str:
    exe = ffmpeg_path()
    if not exe:
        raise TTSError("ffmpeg не найден в PATH. Установите ffmpeg для сборки подкастов.")
    return exe


def decode_wav_to_pcm_24k(wav_path: Path, sample_rate: int = TARGET_SAMPLE_RATE) -> array.array:
    """Decode any WAV file and resample to uniform 24 kHz mono 16-bit signed PCM."""
    if not wav_path.is_file():
        raise TTSError(f"Аудиофайл реплики не найден: {wav_path}")
    ffmpeg = require_ffmpeg()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(wav_path),
        "-f",
        "s16le",
        "-ar",
        str(sample_rate),
        "-ac",
        str(CHANNELS),
        "pipe:1",
    ]
    result = subprocess.run(cmd, capture_output=True, check=False)
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()[-400:]
        raise TTSError(f"ffmpeg decode failed for {wav_path.name}: {detail}")
    usable = len(result.stdout) - (len(result.stdout) % SAMPLE_WIDTH)
    samples = array.array("h")
    samples.frombytes(result.stdout[:usable])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def trim_silence(
    samples: array.array,
    sr: int = TARGET_SAMPLE_RATE,
    threshold_db: float = -40.0,
    pad: float = 0.05,
) -> array.array:
    """Trim leading and trailing silence below threshold_db relative to clip peak."""
    if not samples:
        return samples
    peak = max(abs(min(samples)), abs(max(samples)))
    if peak == 0:
        return samples
    threshold = peak * (10.0 ** (threshold_db / 20.0))
    win = max(1, int(0.01 * sr))
    n = len(samples) // win
    if n == 0:
        return samples
    first_loud: int | None = None
    last_loud: int | None = None
    for idx in range(n):
        chunk = samples[idx * win : (idx + 1) * win]
        if max(abs(min(chunk)), abs(max(chunk))) > threshold:
            if first_loud is None:
                first_loud = idx
            last_loud = idx
    if first_loud is None or last_loud is None:
        return samples
    pad_n = int(pad * sr)
    start = max(0, first_loud * win - pad_n)
    end = min(len(samples), (last_loud + 1) * win + pad_n)
    return samples[start:end]


def normalize_turn_rms(
    samples: array.array,
    target_dbfs: float = TARGET_RMS_DBFS,
) -> array.array:
    """Match active loudness across speakers/engines with a hard peak ceiling."""
    if not samples:
        return samples
    sum_sq = 0.0
    peak = 0
    for s in samples:
        val = abs(s)
        if val > peak:
            peak = val
        sum_sq += float(s * s)
    if peak == 0:
        return samples

    rms = math.sqrt(sum_sq / len(samples))
    if rms < 1.0:
        return samples

    current_dbfs = 20.0 * math.log10(rms / 32768.0)
    gain_db = max(MIN_GAIN_DB, min(MAX_GAIN_DB, target_dbfs - current_dbfs))
    gain = 10.0 ** (gain_db / 20.0)
    max_safe_gain = PEAK_CEILING / float(peak)
    applied_gain = min(gain, max_safe_gain)
    if abs(applied_gain - 1.0) < 0.02:
        return samples

    out = array.array("h", (max(-32767, min(32767, int(round(s * applied_gain)))) for s in samples))
    return out


def apply_micro_fades(
    samples: array.array,
    sr: int = TARGET_SAMPLE_RATE,
    fade_in_s: float = FADE_IN_S,
    fade_out_s: float = FADE_OUT_S,
) -> array.array:
    """Smooth trimmed clip edges so concatenated turns never click."""
    total = len(samples)
    if total < 4:
        return samples
    out = array.array("h", samples)
    fi = min(int(fade_in_s * sr), total // 2)
    fo = min(int(fade_out_s * sr), total // 2)
    for i in range(fi):
        out[i] = int(out[i] * (i / fi))
    for i in range(fo):
        idx = total - 1 - i
        out[idx] = int(out[idx] * (i / fo))
    return out


def condition_voice_pcm(samples: array.array, sr: int = TARGET_SAMPLE_RATE) -> array.array:
    """Apply broadcast vocal conditioning (highpass + compressor + limiter)."""
    if not samples:
        return samples
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        return samples
    pcm = array.array("h", samples)
    if sys.byteorder == "big":
        pcm.byteswap()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "s16le",
        "-ar",
        str(sr),
        "-ac",
        str(CHANNELS),
        "-i",
        "pipe:0",
        "-af",
        VOICE_PRE_CHAIN,
        "-f",
        "s16le",
        "-ar",
        str(sr),
        "-ac",
        str(CHANNELS),
        "pipe:1",
    ]
    result = subprocess.run(cmd, input=pcm.tobytes(), capture_output=True, check=False)
    if result.returncode != 0 or not result.stdout:
        return samples
    usable = len(result.stdout) - (len(result.stdout) % SAMPLE_WIDTH)
    out = array.array("h")
    out.frombytes(result.stdout[:usable])
    if sys.byteorder == "big":
        out.byteswap()
    return out


def write_wav_atomic(samples: array.array, sr: int, out_wav: Path) -> None:
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_wav.with_name(out_wav.name + ".tmp")
    pcm = array.array("h", samples)
    if sys.byteorder == "big":
        pcm.byteswap()
    with wave.open(str(tmp), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    os.replace(tmp, out_wav)


def encode_pcm_to_mp3_atomic(
    samples: array.array,
    sr: int,
    out_mp3: Path,
    *,
    bitrate: str = "160k",
) -> None:
    """Encode mono 16-bit PCM into MP3 atomically via ffmpeg."""
    ffmpeg = require_ffmpeg()
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_mp3.with_name(out_mp3.name + ".tmp.mp3")
    pcm = array.array("h", samples)
    if sys.byteorder == "big":
        pcm.byteswap()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "s16le",
        "-ar",
        str(sr),
        "-ac",
        str(CHANNELS),
        "-i",
        "pipe:0",
        "-codec:a",
        "libmp3lame",
        "-b:a",
        bitrate,
        str(tmp),
    ]
    result = subprocess.run(cmd, input=pcm.tobytes(), capture_output=True, check=False)
    if result.returncode != 0 or not tmp.is_file():
        detail = result.stderr.decode("utf-8", errors="replace").strip()[-400:]
        try:
            if tmp.is_file():
                tmp.unlink()
        except OSError:
            pass
        raise TTSError(f"ffmpeg MP3 encode failed: {detail}")
    os.replace(tmp, out_mp3)


def master_podcast_turns(
    turns: list[dict[str, Any]],
    wav_by_index: dict[int, Path],
    out_mp3: Path,
    *,
    lead_in_s: float = 0.25,
    same_speaker_pause_s: float = 0.22,
    switch_speaker_pause_s: float = 0.38,
    tail_s: float = 0.55,
    sample_rate: int = TARGET_SAMPLE_RATE,
) -> tuple[float, list[dict[str, Any]]]:
    """Normalize, stitch, condition, and export all turns into a single MP3 with exact timestamps."""
    if not turns:
        raise TTSError("Нет реплик для сведения подкаста.")

    combined = array.array("h", [0] * int(lead_in_s * sample_rate))
    cursor = float(lead_in_s)
    timed_turns: list[dict[str, Any]] = []

    for idx, turn in enumerate(turns):
        wav_path = wav_by_index.get(idx)
        if wav_path is None:
            raise TTSError(f"Отсутствует озвученный фрагмент для реплики #{idx + 1}.")
        samples = decode_wav_to_pcm_24k(wav_path, sample_rate=sample_rate)
        samples = trim_silence(samples, sr=sample_rate)
        samples = normalize_turn_rms(samples)
        samples = apply_micro_fades(samples, sr=sample_rate)

        length_s = len(samples) / float(sample_rate)
        start_s = round(cursor, 3)
        end_s = round(cursor + length_s, 3)
        timed_turns.append(
            {
                "index": idx,
                "speaker": str(turn["speaker"]),
                "speaker_name": str(turn["speaker_name"]),
                "text": str(turn["text"]),
                "say": str(turn.get("say") or turn["text"]),
                "start_s": start_s,
                "end_s": end_s,
            }
        )
        combined.extend(samples)
        cursor += length_s

        if idx == len(turns) - 1:
            gap_s = tail_s
        else:
            next_speaker = str(turns[idx + 1]["speaker"])
            gap_s = same_speaker_pause_s if next_speaker == str(turn["speaker"]) else switch_speaker_pause_s
        combined.extend([0] * int(gap_s * sample_rate))
        cursor += gap_s

    conditioned = condition_voice_pcm(combined, sr=sample_rate)
    encode_pcm_to_mp3_atomic(conditioned, sr=sample_rate, out_mp3=out_mp3)
    return round(cursor, 3), timed_turns
