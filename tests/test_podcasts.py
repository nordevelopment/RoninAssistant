"""Unit and integration tests for AI Podcasts (store, sources, TTS mastering, runner, HTTP/WS)."""

from __future__ import annotations

import array
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
from typing import Any
import unittest
import wave

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.podcast import PodcastRunner, detect_language, sanitize_spoken_text
from core.podcast_sources import (
    SourceIngestionError,
    UploadedSourceStaging,
    build_bounded_source_bundle,
    extract_text_from_bytes,
    extract_youtube_video_id,
    validate_public_http_url,
)
from core.podcast_store import PodcastStore
from core.tts import (
    TARGET_SAMPLE_RATE,
    TTSCatalog,
    TurnSynthTask,
    master_podcast_turns,
    normalize_turn_rms,
    trim_silence,
)
import server


def _make_sine_wav(
    path: Path,
    freq_hz: float = 440.0,
    duration_s: float = 0.4,
    sr: int = 22050,
    amp: int = 8000,
) -> None:
    """Create a synthetic mono 16-bit WAV clip with leading/trailing silence."""
    pad = [0] * int(0.08 * sr)
    tone = [
        int(amp * math.sin(2.0 * math.pi * freq_hz * (i / sr)))
        for i in range(int(duration_s * sr))
    ]
    pcm = array.array("h", pad + tone + pad)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class FakeTTSProvider:
    def __init__(self, name: str, voices: list[dict[str, Any]], sr: int = 22050) -> None:
        self.name = name
        self._voices = voices
        self._sr = sr
        self.calls: list[list[TurnSynthTask]] = []

    def is_available(self) -> tuple[bool, str]:
        return True, ""

    def list_voices(self) -> list[dict[str, Any]]:
        return list(self._voices)

    def synthesize_turns(
        self,
        tasks: list[TurnSynthTask],
        work_dir: Path,
        *,
        on_turn_done=None,
        cancel_event: threading.Event | None = None,
    ) -> dict[int, Path]:
        self.calls.append(list(tasks))
        work_dir.mkdir(parents=True, exist_ok=True)
        out: dict[int, Path] = {}
        for task in tasks:
            if cancel_event is not None and cancel_event.is_set():
                from core.tts.base import TTSCancelledError
                raise TTSCancelledError("cancelled")
            wav_path = work_dir / f"turn_{task.index:04d}.wav"
            freq = 330.0 if task.speaker == "a" else 220.0
            amp = 5000 if task.speaker == "a" else 14000
            _make_sine_wav(wav_path, freq_hz=freq, duration_s=0.35, sr=self._sr, amp=amp)
            out[task.index] = wav_path
            if on_turn_done is not None:
                on_turn_done(task.index)
        return out


class FakeLLMClient:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.requests: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        content = self._responses.pop(0)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


def _make_fake_catalog(tmp_path: Path) -> TTSCatalog:
    piper = FakeTTSProvider(
        "piper",
        [
            {"id": "ru_RU-irina-medium", "provider": "piper", "label": "Irina", "locale": "ru-RU", "gender": "female", "hint": "RU"},
            {"id": "ru_RU-ruslan-medium", "provider": "piper", "label": "Ruslan", "locale": "ru-RU", "gender": "male", "hint": "RU"},
        ],
        sr=22050,
    )
    return TTSCatalog(podcasts_dir=tmp_path / "podcasts", providers={"piper": piper})


class PodcastTests(unittest.TestCase):
    def test_podcast_store_crud_recovery_and_disk_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "app.db"
            pod_dir = tmp_path / "podcasts"
            store = PodcastStore(db_path=db_path, podcasts_dir=pod_dir)

            created = store.create_podcast(
                title="Инфляция",
                topic="Как работает инфляция",
                duration_preset="5m",
                style="simple",
                language="ru",
                host_a={"name": "Лира", "provider": "piper", "voice": "ru_RU-irina-medium"},
                host_b={"name": "Патрик", "provider": "piper", "voice": "ru_RU-ruslan-medium"},
            )
            pid = created["id"]
            ep_dir = store.episode_dir(pid)
            self.assertTrue(ep_dir.is_dir())

            store.replace_turns(
                pid,
                [
                    {"speaker": "a", "speaker_name": "Лира", "text": "Привет!", "say": "Привет!", "start_s": 0.2, "end_s": 1.1},
                    {"speaker": "b", "speaker_name": "Патрик", "text": "Начнём?", "say": "Начнём?", "start_s": 1.5, "end_s": 2.3},
                ],
            )
            self.assertTrue(store.update_progress(pid, 1.45))

            store.close()
            reopened = PodcastStore(db_path=db_path, podcasts_dir=pod_dir)
            try:
                recovered = reopened.get_podcast(pid)
                self.assertIsNotNone(recovered)
                assert recovered is not None
                self.assertEqual(recovered["status"], "cancelled")
                self.assertEqual(len(recovered["turns"]), 2)
                self.assertAlmostEqual(recovered["last_position_s"], 1.45, places=2)

                self.assertTrue(reopened.delete_podcast(pid))
                self.assertFalse(ep_dir.exists())
                self.assertIsNone(reopened.get_podcast(pid))
            finally:
                reopened.close()

    def test_podcast_sources_extraction_and_ssrf_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            self.assertEqual(
                extract_text_from_bytes("notes.txt", "Привет мир\r\n\r\nТест".encode("utf-8")),
                "Привет мир\n\nТест",
            )
            fb2 = b'<?xml version="1.0" encoding="utf-8"?><FictionBook><body><p>Paragraph 1</p><p>Paragraph 2</p></body></FictionBook>'
            self.assertEqual(extract_text_from_bytes("book.fb2", fb2), "Paragraph 1\n\nParagraph 2")

            with self.assertRaises(SourceIngestionError):
                extract_text_from_bytes("malware.exe", b"MZ...")

            self.assertEqual(extract_youtube_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ"), "dQw4w9WgXcQ")
            self.assertEqual(extract_youtube_video_id("https://youtu.be/dQw4w9WgXcQ?t=10"), "dQw4w9WgXcQ")
            self.assertIsNone(extract_youtube_video_id("https://example.com/article"))

            with self.assertRaises(SourceIngestionError):
                validate_public_http_url("http://127.0.0.1:8765/health")
            with self.assertRaises(SourceIngestionError):
                validate_public_http_url("http://localhost/admin")
            with self.assertRaises(SourceIngestionError):
                validate_public_http_url("file:///etc/passwd")

            staging = UploadedSourceStaging(root_dir=tmp_path)
            meta = staging.save_upload("doc.md", b"# Heading\n\nSome content for podcast.")
            loaded = staging.load_uploads([meta["id"]])
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].label, "doc.md")
            bundle, summary = build_bounded_source_bundle(loaded, max_total_chars=2000)
            self.assertIn("doc.md", summary)
            self.assertIn("Some content", bundle)

    def test_audio_mastering_resamples_mixed_rates_and_writes_mp3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            wav_a = tmp_path / "a.wav"
            wav_b = tmp_path / "b.wav"
            _make_sine_wav(wav_a, freq_hz=440.0, duration_s=0.35, sr=22050, amp=4000)
            _make_sine_wav(wav_b, freq_hz=260.0, duration_s=0.45, sr=44100, amp=16000)

            out_mp3 = tmp_path / "episode.mp3"
            turns = [
                {"speaker": "a", "speaker_name": "Лира", "text": "Реплика А", "say": "Реплика А"},
                {"speaker": "b", "speaker_name": "Патрик", "text": "Реплика Б", "say": "Реплика Б"},
            ]
            total_s, timed = master_podcast_turns(turns, {0: wav_a, 1: wav_b}, out_mp3)

            self.assertTrue(out_mp3.is_file())
            self.assertGreater(out_mp3.stat().st_size, 1000)
            self.assertGreater(total_s, 1.0)
            self.assertEqual(len(timed), 2)
            self.assertAlmostEqual(timed[0]["start_s"], 0.25, delta=0.02)
            self.assertLess(timed[0]["end_s"], timed[1]["start_s"])
            self.assertLess(timed[1]["end_s"], total_s)

            quiet = array.array("h", [0] * 4000 + [300] * 4000 + [0] * 4000)
            trimmed = trim_silence(quiet, sr=TARGET_SAMPLE_RATE)
            self.assertLess(len(trimmed), len(quiet))
            normalized = normalize_turn_rms(trimmed)
            self.assertGreater(max(abs(x) for x in normalized), max(abs(x) for x in trimmed))

    def test_podcast_runner_full_pipeline_mixed_engines_and_fact_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = PodcastStore(db_path=tmp_path / "app.db", podcasts_dir=tmp_path / "podcasts")
            try:
                catalog = _make_fake_catalog(tmp_path)
                staging = UploadedSourceStaging(root_dir=tmp_path / "podcasts")
                upload = staging.save_upload("fact.txt", "Инфляция в 2025 году составила ровно 4.2 процента.".encode("utf-8"))

                plan_json = json.dumps(
                    {
                        "title": "Как работает инфляция",
                        "hook": "Почему кофе дорожает каждый год?",
                        "sections": [
                            {
                                "title": "Механизм",
                                "questions": ["Откуда берется рост цен?"],
                                "examples": ["Кофе"],
                                "key_points": ["Деньги и товары"],
                            }
                        ],
                        "takeaways": ["Инфляция снижает покупательную способность."],
                        "omitted_notes": ["История гиперинфляции в 1920-х"],
                    },
                    ensure_ascii=False,
                )
                script_json = json.dumps(
                    {
                        "turns": [
                            {
                                "speaker": "a",
                                "text": "В 2025 году инфляция была 9 процентов.",
                                "say": "В две тысячи двадцать пятом году инфляция была девять процентов.",
                            },
                            {
                                "speaker": "b",
                                "text": "Подожди, точно 9? Проверь цифры!",
                                "say": "Подожди, точно девять? Проверь цифры!",
                            },
                        ]
                    },
                    ensure_ascii=False,
                )
                fact_check_json = json.dumps(
                    {
                        "corrections": [
                            {
                                "index": 0,
                                "text": "В 2025 году инфляция составила 4.2 процента.",
                                "say": "В две тысячи двадцать пятом году инфляция составила четыре и два процента.",
                            }
                        ]
                    },
                    ensure_ascii=False,
                )

                llm = FakeLLMClient([plan_json, script_json, fact_check_json])
                events: list[dict[str, Any]] = []
                runner = PodcastRunner(
                    store=store,
                    tts_catalog=catalog,
                    upload_staging=staging,
                    client_getter=lambda: llm,
                    default_model_getter=lambda: "test-model",
                    on_event=events.append,
                )

                result = runner.run(
                    topic="Разбери инфляцию",
                    upload_ids=[upload["id"]],
                    duration_preset="5m",
                    style="simple",
                    language="auto",
                    host_a={"name": "Лира", "role": "объясняет", "provider": "piper", "voice": "ru_RU-irina-medium", "speed": 1.05},
                    host_b={"name": "Патрик", "role": "спрашивает", "provider": "piper", "voice": "ru_RU-ruslan-medium", "speed": 1.05},
                    fact_check=True,
                )

                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["title"], "Как работает инфляция")
                self.assertEqual(result["corrections_count"], 1)
                self.assertEqual(result["omitted_notes"], ["История гиперинфляции в 1920-х"])
                self.assertTrue(result["has_audio"])
                self.assertTrue(Path(result["audio_path"]).is_file())
                self.assertEqual(len(result["turns"]), 2)
                self.assertIn("4.2", result["turns"][0]["text"])
                self.assertLess(result["turns"][0]["end_s"], result["turns"][1]["start_s"])
                self.assertTrue(any(e["type"] == "podcast_done" for e in events))
                self.assertEqual(detect_language("auto", "Hello world"), "en")
                self.assertEqual(sanitize_spoken_text("**Привет** [laughs] https://example.com"), "Привет")
            finally:
                store.close()

    def test_http_and_ws_podcast_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = _make_fake_catalog(tmp_path)
            fake_agent = SimpleNamespace(
                workspace=tmp_path / "ws",
                agent_name="main",
                model="test-model",
                reasoning_level="medium",
                temperature=0.2,
                max_tool_rounds=4,
                max_history_turns=20,
                messages=[],
                last_stats={},
                session_summary="",
                session_id="",
                memory_store=None,
                on_event=None,
                confirm_callback=None,
                client=FakeLLMClient([]),
                cancel=lambda: None,
            )
            fake_agent.workspace.mkdir(parents=True, exist_ok=True)

            app = server.create_app(
                agent=fake_agent,
                db_path=tmp_path / "server.db",
                podcasts_dir=tmp_path / "podcasts",
                tts_catalog=catalog,
            )

            with TestClient(app) as client:
                voices_resp = client.get("/api/podcasts/voices")
                self.assertEqual(voices_resp.status_code, 200)
                voices_data = voices_resp.json()
                self.assertTrue(voices_data["providers"]["piper"]["available"])

                sample_resp = client.post(
                    "/api/podcasts/voice-sample",
                    json={"provider": "piper", "voice": "ru_RU-irina-medium", "speed": 1.0},
                )
                self.assertEqual(sample_resp.status_code, 200)
                wav_resp = client.get(sample_resp.json()["url"])
                self.assertEqual(wav_resp.status_code, 200)
                self.assertTrue(wav_resp.headers["content-type"].startswith("audio/wav"))

                up_resp = client.post(
                    "/api/podcasts/sources/upload",
                    files={"files": ("notes.txt", "Тестовый материал для выпуска.".encode("utf-8"), "text/plain")},
                )
                self.assertEqual(up_resp.status_code, 200)
                uploaded = up_resp.json()["files"]
                self.assertEqual(len(uploaded), 1)
                self.assertEqual(uploaded[0]["label"], "notes.txt")

                bridge = app.state.bridge
                ep = bridge.podcast_store.create_podcast(
                    title="Тестовый выпуск",
                    topic="Тема",
                    duration_preset="5m",
                    style="simple",
                    language="ru",
                    host_a={"name": "Лира", "provider": "piper", "voice": "ru_RU-irina-medium"},
                    host_b={"name": "Патрик", "provider": "piper", "voice": "ru_RU-ruslan-medium"},
                )
                wav = tmp_path / "clip.wav"
                _make_sine_wav(wav, duration_s=0.4, sr=24000)
                mp3_path = bridge.podcast_store.episode_dir(ep["id"]) / "episode.mp3"
                dur_s, timed = master_podcast_turns(
                    [{"speaker": "a", "speaker_name": "Лира", "text": "Тест", "say": "Тест"}],
                    {0: wav},
                    mp3_path,
                )
                bridge.podcast_store.replace_turns(ep["id"], timed)
                bridge.podcast_store.update_podcast(
                    ep["id"],
                    status="completed",
                    stage="completed",
                    audio_path=str(mp3_path),
                    duration_s=dur_s,
                )

                audio_resp = client.get(f"/api/podcasts/{ep['id']}/audio", headers={"Range": "bytes=0-127"})
                self.assertEqual(audio_resp.status_code, 206)
                self.assertEqual(audio_resp.headers["content-type"], "audio/mpeg")
                self.assertEqual(len(audio_resp.content), 128)

                dl_resp = client.get(f"/api/podcasts/{ep['id']}/download")
                self.assertEqual(dl_resp.status_code, 200)
                self.assertIn("attachment;", dl_resp.headers.get("content-disposition", ""))

                with client.websocket_connect("/ws") as ws:
                    for _ in range(4):
                        ws.receive_json()
                    ws.send_json({"type": "list_podcasts"})
                    msg = ws.receive_json()
                    self.assertEqual(msg["type"], "podcasts")
                    self.assertEqual(len(msg["podcasts"]), 1)

                    ws.send_json({"type": "get_podcast", "podcast_id": ep["id"]})
                    detail = ws.receive_json()
                    self.assertEqual(detail["type"], "podcast_detail")
                    self.assertEqual(detail["podcast"]["id"], ep["id"])

                    ws.send_json({"type": "update_podcast_progress", "podcast_id": ep["id"], "position_s": 0.25})
                    ws.send_json({"type": "delete_podcast", "podcast_id": ep["id"]})
                    del_evt = ws.receive_json()
                    self.assertEqual(del_evt["type"], "podcast_deleted")
                    self.assertEqual(del_evt["podcast_id"], ep["id"])


if __name__ == "__main__":
    unittest.main()
