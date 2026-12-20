"""Multi-speaker Piper TTS worker for RoninAssistant podcasts.

Loads each distinct Piper ONNX voice model once per job, synthesizes each
assigned turn into an individual mono WAV file, and emits JSON progress lines
to stdout so the parent process can stream progress and mix engines cleanly.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import wave

try:
    from piper_tts import PiperVoice, SynthesisConfig
except ImportError:
    from piper import PiperVoice, SynthesisConfig

SAMPLE_WIDTH = 2  # 16-bit signed PCM
CHANNELS = 1


def speed_to_length_scale(speed: float) -> float:
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or speed <= 0:
        raise ValueError(f"speed must be a positive number, got {speed!r}")
    return max(0.4, min(2.5, round(1.0 / float(speed), 4)))


def resolve_voice_path(voice: str, models_dir: Path) -> Path:
    candidate = Path(voice) if voice.lower().endswith(".onnx") else (models_dir / f"{voice}.onnx")
    if not candidate.is_file():
        raise FileNotFoundError(f"Piper voice model not found: {candidate}")
    return candidate


def write_wav_atomic(path: Path, pcm_bytes: bytes, sample_rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with wave.open(str(tmp), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    os.replace(tmp, path)


def run_job(job_path: Path, models_dir: Path) -> int:
    payload = json.loads(job_path.read_text(encoding="utf-8"))
    turns = payload.get("turns") or []
    if not isinstance(turns, list) or not turns:
        raise ValueError("Job has no turns to synthesize.")

    loaded_voices: dict[str, PiperVoice] = {}
    total = len(turns)

    for done_idx, turn in enumerate(turns, 1):
        turn_index = int(turn["index"])
        voice_name = str(turn["voice"]).strip()
        speed = float(turn.get("speed", 1.0))
        say = str(turn.get("say") or "").strip()
        out_wav = Path(str(turn["out_wav"]))

        if not say:
            raise ValueError(f"Turn {turn_index} has empty spoken text.")

        voice_obj = loaded_voices.get(voice_name)
        if voice_obj is None:
            model_path = resolve_voice_path(voice_name, models_dir)
            voice_obj = PiperVoice.load(str(model_path))
            loaded_voices[voice_name] = voice_obj

        syn_config = SynthesisConfig(length_scale=speed_to_length_scale(speed))
        sample_rate = int(voice_obj.config.sample_rate)
        raw_bytes = bytearray()
        for chunk in voice_obj.synthesize(say, syn_config=syn_config):
            raw_bytes.extend(chunk.audio_int16_bytes)

        usable = len(raw_bytes) - (len(raw_bytes) % SAMPLE_WIDTH)
        if usable <= 0:
            raise RuntimeError(f"Piper returned empty audio for turn {turn_index} ({voice_name}).")

        pcm_bytes = bytes(raw_bytes[:usable])
        write_wav_atomic(out_wav, pcm_bytes, sample_rate)
        duration_s = round((usable / SAMPLE_WIDTH) / sample_rate, 3)
        print(
            json.dumps(
                {
                    "type": "turn_done",
                    "index": turn_index,
                    "done": done_idx,
                    "total": total,
                    "duration_s": duration_s,
                    "sample_rate": sample_rate,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Multi-speaker Piper TTS podcast worker.")
    parser.add_argument("--job", required=True, help="Path to JSON job manifest")
    parser.add_argument("--models-dir", required=True, help="Directory with Piper .onnx voice models")
    args = parser.parse_args()

    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
    sys.stderr.reconfigure(line_buffering=True, encoding="utf-8")
    return run_job(Path(args.job), Path(args.models_dir))


if __name__ == "__main__":
    sys.exit(main())
