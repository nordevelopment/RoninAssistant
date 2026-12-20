"""Multi-speaker TTS package for RoninAssistant podcasts (Piper TTS)."""

from core.tts.audio import (
    TARGET_SAMPLE_RATE,
    apply_micro_fades,
    condition_voice_pcm,
    decode_wav_to_pcm_24k,
    encode_pcm_to_mp3_atomic,
    ffmpeg_path,
    master_podcast_turns,
    normalize_turn_rms,
    trim_silence,
    write_wav_atomic,
)
from core.tts.base import (
    HostVoiceConfig,
    TTSCancelledError,
    TTSError,
    TTSProvider,
    TurnSynthTask,
    VALID_TTS_PROVIDERS,
)
from core.tts.catalog import TTSCatalog
from core.tts.piper_provider import PiperTTSProvider

__all__ = [
    "HostVoiceConfig",
    "PiperTTSProvider",
    "TARGET_SAMPLE_RATE",
    "TTSCancelledError",
    "TTSCatalog",
    "TTSError",
    "TTSProvider",
    "TurnSynthTask",
    "VALID_TTS_PROVIDERS",
    "apply_micro_fades",
    "condition_voice_pcm",
    "decode_wav_to_pcm_24k",
    "encode_pcm_to_mp3_atomic",
    "ffmpeg_path",
    "master_podcast_turns",
    "normalize_turn_rms",
    "trim_silence",
    "write_wav_atomic",
]
