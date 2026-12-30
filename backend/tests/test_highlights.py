"""Automated tests for Phase 3 audio energy, scene change, overlap suppression, and clip CRUD."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend import database
from backend.config import settings as _global_settings
from backend.services.audio_energy_service import analyze_wav_chunk, summarize_window_audio
from backend.services.highlight_pipeline import (
    filter_engaging_clips,
    run_highlight_detection,
    suppress_overlapping_candidates,
)
from backend.services.scene_motion_service import detect_scene_changes
from backend.services.whisper_service import resolve_whisper_task_params


class HighlightTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self._orig_data_dir = _global_settings.data_dir
        self._orig_db_path = _global_settings.db_path
        self._orig_chunks_dir = _global_settings.chunks_dir

        object.__setattr__(_global_settings, "data_dir", self.tmp_path)
        object.__setattr__(_global_settings, "db_path", self.tmp_path / "test_p3.db")
        object.__setattr__(_global_settings, "chunks_dir", self.tmp_path / "chunks")
        _global_settings.ensure_directories()
        database.init_db()

    def tearDown(self) -> None:
        object.__setattr__(_global_settings, "data_dir", self._orig_data_dir)
        object.__setattr__(_global_settings, "db_path", self._orig_db_path)
        object.__setattr__(_global_settings, "chunks_dir", self._orig_chunks_dir)
        self._tmp.cleanup()

    def test_defaults_match_user_phase3_preferences(self) -> None:
        s = database.get_all_settings()
        self.assertEqual(s["hardware_mode"], "nvidia_cuda")
        self.assertEqual(s["content_style"], "talking_head")
        self.assertEqual(s["ollama_model"], "llama3.2:3b")
        self.assertEqual(s["max_clips_per_video"], 15)
        self.assertEqual(s["whisper_language"], "en")

    def test_whisper_english_uses_translate_task(self) -> None:
        lang, task, prompt = resolve_whisper_task_params("en")
        self.assertIsNone(lang)
        self.assertEqual(task, "translate")
        self.assertIsNone(prompt)

        lang_h, task_h, prompt_h = resolve_whisper_task_params("hinglish")
        self.assertIsNone(lang_h)
        self.assertEqual(task_h, "transcribe")
        self.assertIsNotNone(prompt_h)

    def test_filter_engaging_clips_drops_weak_and_sorts_sequentially(self) -> None:
        candidates = [
            {"start_seconds": 120.0, "end_seconds": 150.0, "engagement_score": 88.0, "score_breakdown": {"hook_strength": 85.0}},
            {"start_seconds": 30.0, "end_seconds": 60.0, "engagement_score": 76.0, "score_breakdown": {"hook_strength": 72.0}},
            {"start_seconds": 70.0, "end_seconds": 100.0, "engagement_score": 44.0, "score_breakdown": {"hook_strength": 40.0}},  # weak filler
        ]
        kept = filter_engaging_clips(candidates, ollama_used=True)
        self.assertEqual([c["start_seconds"] for c in kept], [30.0, 120.0])

        # Signal-only mode also drops weak tail and orders sequentially
        kept_sig = filter_engaging_clips(candidates, ollama_used=False)
        self.assertEqual([c["start_seconds"] for c in kept_sig], [30.0, 120.0])

    def test_job_and_clip_delete_helpers(self) -> None:
        video = database.create_video(
            source_type="local",
            title="Cleanup Test Video",
            duration_seconds=90.0,
            target_clip_duration=30,
        )
        j_done = database.create_job(video["id"], "ingest_local", stage="Done")
        database.update_job(j_done["id"], status="completed")
        j_active = database.create_job(video["id"], "render_clip", stage="Running")
        database.update_job(j_active["id"], status="running")

        removed_jobs = database.clear_finished_jobs()
        self.assertEqual(removed_jobs, 1)
        remaining_ids = [j["id"] for j in database.list_jobs()]
        self.assertIn(j_active["id"], remaining_ids)
        self.assertNotIn(j_done["id"], remaining_ids)
        self.assertTrue(database.delete_job(j_active["id"]))

        database.replace_video_clips(
            video["id"],
            [
                {"title": "Second", "start_seconds": 45.0, "end_seconds": 75.0, "duration_seconds": 30.0, "engagement_score": 90.0},
                {"title": "First", "start_seconds": 5.0, "end_seconds": 35.0, "duration_seconds": 30.0, "engagement_score": 78.0},
            ],
            analysis_engine="signal",
            content_style="talking_head",
            language_mode="en",
        )
        # Default list_clips sort is sequential timeline order
        ordered = database.list_clips(video_id=video["id"])
        self.assertEqual([c["title"] for c in ordered], ["First", "Second"])
        self.assertEqual(database.delete_clips_bulk(video_id=video["id"]), 2)
        self.assertEqual(database.list_clips(video_id=video["id"]), [])

    def test_suppress_overlapping_candidates_enforces_gap_and_limit(self) -> None:
        candidates = [
            {"start_seconds": 0.0, "end_seconds": 30.0, "engagement_score": 88.0},
            {"start_seconds": 10.0, "end_seconds": 40.0, "engagement_score": 95.0},  # highest, wins
            {"start_seconds": 25.0, "end_seconds": 55.0, "engagement_score": 84.0},  # overlaps winner
            {"start_seconds": 60.0, "end_seconds": 90.0, "engagement_score": 78.0},  # distinct
            {"start_seconds": 110.0, "end_seconds": 140.0, "engagement_score": 72.0},  # distinct
        ]
        selected = suppress_overlapping_candidates(candidates, max_clips=15, min_gap_seconds=2.5)
        self.assertEqual(len(selected), 3)
        self.assertEqual(selected[0]["start_seconds"], 10.0)
        self.assertEqual(selected[1]["start_seconds"], 60.0)
        self.assertEqual(selected[2]["start_seconds"], 110.0)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_audio_energy_and_pipeline_persist_clips(self) -> None:
        sample = self.tmp_path / "podcast_sample.mp4"
        wav = self.tmp_path / "chunk_001.wav"
        # 20s synthetic video with louder audio bursts so energy spikes register cleanly
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=20:size=320x180:rate=15",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=320:duration=20",
                "-af",
                "volume='if(between(t,4,8)+between(t,12,16),0.9,0.08)':eval=frame",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                "-shortest",
                str(sample),
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(sample),
                "-vn",
                "-acodec",
                "pcm_s16le",
                "-ar",
                "16000",
                "-ac",
                "1",
                str(wav),
            ],
            check=True,
            capture_output=True,
        )

        bins = analyze_wav_chunk(wav, offset_seconds=0.0)
        self.assertGreaterEqual(len(bins), 18)
        summary = summarize_window_audio(bins, 3.0, 9.0)
        self.assertGreater(summary["peak_energy"], 30.0)

        # Verify scene detector runs cleanly without throwing
        scenes = detect_scene_changes(sample, duration_seconds=20.0)
        self.assertIsInstance(scenes, list)

        video = database.create_video(
            source_type="local",
            title="Hinglish Podcast Test",
            file_path=str(sample),
            duration_seconds=20.0,
            target_clip_duration=15,
        )
        video["chunks_manifest"] = [
            {
                "index": 1,
                "start_seconds": 0.0,
                "end_seconds": 20.0,
                "duration_seconds": 20.0,
                "audio_ready": True,
                "audio_path": str(wav),
                "status": "ready",
            }
        ]

        res = run_highlight_detection(
            video=video,
            settings_dict=database.get_all_settings(),
        )
        self.assertGreaterEqual(len(res["clips"]), 1)

        saved = database.replace_video_clips(
            video["id"],
            res["clips"],
            analysis_engine=res["engine_label"],
            content_style=res["content_style"],
            language_mode=res["language_mode"],
        )
        self.assertEqual(len(saved), len(res["clips"]))

        edited = database.update_clip(
            saved[0]["id"],
            title="Updated Hinglish Hook",
            hashtags=["#hinglish", "#podcast"],
            status="approved",
        )
        self.assertEqual(edited["title"], "Updated Hinglish Hook")
        self.assertEqual(edited["status"], "approved")
        self.assertEqual(edited["hashtags"], ["#hinglish", "#podcast"])


if __name__ == "__main__":
    unittest.main()
