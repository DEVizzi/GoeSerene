import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import natGeo_bot
from scripts import schedule_prerender


class TestGeoSereneUpgrades(unittest.TestCase):
    def test_clean_text_for_tts_preserves_natural_commas(self):
        raw = "Wait, did you know #orca can hunt? Visit https://example.com @user!"
        cleaned = natGeo_bot.clean_text_for_tts(raw)
        self.assertIn(",", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertNotIn("#orca", cleaned)
        self.assertNotIn("@user", cleaned)

    def test_generate_ass_subtitles_creates_valid_dialogue_lines(self):
        events = [
            {"text": "This", "start": 0.1, "end": 0.3},
            {"text": "tiny", "start": 0.3, "end": 0.6},
            {"text": "cold-blooded", "start": 0.65, "end": 1.1},
            {"text": "killer", "start": 1.12, "end": 1.4},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            ass_path = os.path.join(tmpdir, "test.ass")
            out = natGeo_bot.generate_ass_subtitles(events, ass_path, words_per_chunk=2)
            self.assertTrue(os.path.exists(out))
            with open(out, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("WrapStyle: 0", content)
            self.assertIn("THIS TINY", content)
            self.assertIn("COLD-BLOODED\n", content)
            self.assertIn("KILLER\n", content)

    def test_ensure_complete_sentences_strips_ellipses_and_fragments(self):
        raw = "Why is it warm inside? Three hundred teeth wait to strike, proving that predators need..."
        cleaned = natGeo_bot._ensure_complete_sentences(raw)
        self.assertNotIn("...", cleaned)
        self.assertTrue(cleaned.endswith("."))

    @patch("natGeo_bot.requests.get")
    def test_fetch_wildlife_fact_success(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "title": "Mantis shrimp",
            "description": "Order of marine crustaceans",
            "extract": "Mantis shrimp strike with the acceleration of a .22 caliber bullet.",
        }
        mock_get.return_value = mock_resp

        fact = natGeo_bot.fetch_wildlife_fact("mantis shrimp")
        self.assertEqual(fact["title"], "Mantis shrimp")
        self.assertIn("bullet", fact["extract"])

    @patch("natGeo_bot.requests.get")
    def test_fetch_nasa_videos_parses_mp4(self, mock_get):
        search_resp = MagicMock(status_code=200)
        search_resp.json.return_value = {
            "collection": {"items": [{"data": [{"nasa_id": "GSFC_123", "title": "Aurora"}]}]}
        }
        asset_resp = MagicMock(status_code=200)
        asset_resp.json.return_value = {
            "collection": {"items": [{"href": "https://images-assets.nasa.gov/video/GSFC_123/orig.mp4"}]}
        }
        mock_get.side_effect = [search_resp, asset_resp]

        with patch("natGeo_bot.is_duplicate_video", return_value=False):
            results = natGeo_bot.fetch_nasa_videos("aurora", max_results=1)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0][0].endswith(".mp4"))
        self.assertEqual(results[0][1]["source"], "nasa")

    @patch("natGeo_bot.requests.get")
    def test_fetch_wikimedia_videos_parses_file_url_and_filters_nc_license(self, mock_get):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {
            "query": {
                "pages": {
                    "1": {
                        "title": "File:Orca_breach.webm",
                        "imageinfo": [{
                            "url": "https://upload.wikimedia.org/orca.webm",
                            "size": 5000000,
                            "extmetadata": {"LicenseShortName": {"value": "CC BY 4.0"}},
                        }],
                    },
                    "2": {
                        "title": "File:Orca_noncommercial.webm",
                        "imageinfo": [{
                            "url": "https://upload.wikimedia.org/orca_nc.webm",
                            "size": 5000000,
                            "extmetadata": {"LicenseShortName": {"value": "CC BY-NC-ND 4.0"}},
                        }],
                    },
                }
            }
        }
        mock_get.return_value = mock_resp

        with patch("natGeo_bot.is_duplicate_video", return_value=False):
            results = natGeo_bot.fetch_wikimedia_videos("orca", max_results=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0][0], "https://upload.wikimedia.org/orca.webm")
        self.assertEqual(results[0][1]["source"], "wikimedia")

    def test_generate_tweet_from_video_respects_280_chars(self):
        long_poem = "A" * 400
        tweet = natGeo_bot.generate_tweet_from_video(
            long_poem, "https://youtu.be/abc", "https://www.instagram.com/p/xyz/"
        )
        self.assertLessEqual(len(tweet), 280)

    def test_video_matches_topic_rejects_mismatched_animals(self):
        duck_meta = {"title": "ducks swimming in pond", "tags": ["duck", "bird", "water"], "original_url": ""}
        self.assertFalse(natGeo_bot._video_matches_topic("platypus", duck_meta))

        brown_bear_meta = {"title": "brown bear in forest", "tags": ["bear", "wildlife"], "original_url": ""}
        self.assertFalse(natGeo_bot._video_matches_topic("polar bear", brown_bear_meta))

        polar_bear_meta = {"title": "two polar bears walking on ice", "tags": ["arctic"], "original_url": ""}
        self.assertTrue(natGeo_bot._video_matches_topic("polar bear", polar_bear_meta))

        poet_meta = {"title": "NVTV - Roberto Tinoco Duran -The Jaguar Poet-", "tags": ["wikimedia"], "original_url": ""}
        self.assertFalse(natGeo_bot._video_matches_topic("jaguar", poet_meta))

        car_meta = {"title": "Jaguar XJ luxury sedan highway drive", "tags": ["car"], "original_url": ""}
        self.assertFalse(natGeo_bot._video_matches_topic("jaguar", car_meta))

    def test_free_commercial_license_allow_and_deny_rules(self):
        # Allowed commercial-safe free licenses
        self.assertTrue(natGeo_bot.is_free_commercial_license("Public Domain"))
        self.assertTrue(natGeo_bot.is_free_commercial_license("https://creativecommons.org/publicdomain/zero/1.0/"))
        self.assertTrue(natGeo_bot.is_free_commercial_license("CC BY 4.0"))
        self.assertTrue(natGeo_bot.is_free_commercial_license("CC-BY-SA 3.0"))
        self.assertTrue(natGeo_bot.is_free_commercial_license("NASA Public Domain"))
        self.assertTrue(natGeo_bot.is_free_commercial_license("Pexels Free License"))
        self.assertTrue(natGeo_bot.is_free_commercial_license("Coverr Free Commercial License"))

        # Rejected restricted / unknown licenses
        self.assertFalse(natGeo_bot.is_free_commercial_license("CC BY-NC 4.0"))
        self.assertFalse(natGeo_bot.is_free_commercial_license("CC BY-ND 4.0"))
        self.assertFalse(natGeo_bot.is_free_commercial_license("All Rights Reserved"))
        self.assertFalse(natGeo_bot.is_free_commercial_license("Fair Use"))
        self.assertFalse(natGeo_bot.is_free_commercial_license(""))

    def test_verify_long_horizontal_video_quality_enforces_orientation_duration_and_motion(self):
        frame_a = bytes((i * 17) % 220 + 20 for i in range(160 * 90))
        frame_b = bytes((i * 31 + 40) % 220 + 20 for i in range(160 * 90))
        frame_c = bytes((i * 53 + 80) % 220 + 20 for i in range(160 * 90))

        # 1) Reject vertical video even if >8 mins
        with patch("natGeo_bot.probe_video_file", return_value={
            "width": 1080, "height": 1920, "duration": 620.0, "fps": 30.0, "bit_rate": 4_000_000,
        }):
            ok, reason, _ = natGeo_bot.verify_long_horizontal_video_quality(os.path.join(tempfile.gettempdir(), "v.mp4"))
            self.assertFalse(ok)
            self.assertIn("vertical", reason)

        # 2) Reject horizontal video <= 8 mins (e.g. 420s = 7 mins)
        with patch("natGeo_bot.probe_video_file", return_value={
            "width": 1920, "height": 1080, "duration": 420.0, "fps": 30.0, "bit_rate": 4_000_000,
        }):
            ok, reason, _ = natGeo_bot.verify_long_horizontal_video_quality(os.path.join(tempfile.gettempdir(), "v.mp4"))
            self.assertFalse(ok)
            self.assertIn("8 minutes", reason)

        # 3) Reject static/frozen horizontal >8m video
        with patch("natGeo_bot.probe_video_file", return_value={
            "width": 1920, "height": 1080, "duration": 600.0, "fps": 30.0, "bit_rate": 3_000_000,
        }), patch("natGeo_bot._sample_frame_stats", side_effect=[
            (frame_a, 110.0, 42.0),
            (frame_a, 110.0, 42.0),
            (frame_a, 110.0, 42.0),
        ]):
            ok, reason, _ = natGeo_bot.verify_long_horizontal_video_quality(os.path.join(tempfile.gettempdir(), "v.mp4"))
            self.assertFalse(ok)
            self.assertIn("static", reason)

        # 4) Accept crisp 1920x1080 horizontal >8m film with good visual detail and motion
        with patch("natGeo_bot.probe_video_file", return_value={
            "width": 1920, "height": 1080, "duration": 640.0, "fps": 30.0, "bit_rate": 4_500_000,
        }), patch("natGeo_bot._sample_frame_stats", side_effect=[
            (frame_a, 115.0, 44.0),
            (frame_b, 122.0, 48.0),
            (frame_c, 108.0, 41.0),
        ]):
            ok, reason, _ = natGeo_bot.verify_long_horizontal_video_quality(os.path.join(tempfile.gettempdir(), "v.mp4"))
            self.assertTrue(ok)
            self.assertEqual(reason, "ok")

    @patch("natGeo_bot.requests.get")
    def test_fetch_internet_archive_horizontal_long_filters_over_8_mins(self, mock_get):
        search_resp = MagicMock(status_code=200)
        search_resp.json.return_value = {
            "response": {
                "docs": [{
                    "identifier": "usfws_yellowstone_hd",
                    "title": "Yellowstone Wildlife Documentary",
                    "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/",
                }]
            }
        }
        meta_resp = MagicMock(status_code=200)
        meta_resp.json.return_value = {
            "files": [
                {"name": "short_clip.mp4", "size": "15000000", "length": "45", "width": "1920", "height": "1080"},
                {"name": "vertical_long.mp4", "size": "85000000", "length": "540", "width": "1080", "height": "1920"},
                {"name": "yellowstone_full_1080p.mp4", "size": "240000000", "length": "12:30", "width": "1920", "height": "1080"},
            ]
        }
        mock_get.side_effect = [search_resp, meta_resp]

        with patch("natGeo_bot.is_duplicate_video", return_value=False):
            out = natGeo_bot.fetch_internet_archive_videos(
                "yellowstone wildlife",
                max_results=2,
                min_duration=natGeo_bot.LONG_VIDEO_MIN_SECONDS,
                horizontal_only=True,
            )
        self.assertEqual(len(out), 1)
        self.assertIn("yellowstone_full_1080p.mp4", out[0][0])
        self.assertEqual(out[0][1]["duration"], 750.0)
        self.assertEqual(out[0][1]["width"], 1920)
        self.assertEqual(out[0][1]["height"], 1080)

    @patch("natGeo_bot.requests.get")
    def test_fetch_loc_public_domain_videos_parses_open_mp4(self, mock_get):
        loc_resp = MagicMock(status_code=200)
        loc_resp.json.return_value = {
            "results": [{
                "title": "Glacier National Park Wildlife Film",
                "access_restricted": False,
                "id": "https://www.loc.gov/item/glacier123/",
                "resources": [{"files": [[{"url": "https://tile.loc.gov/storage-services/glacier.mp4"}]]}],
            }]
        }
        mock_get.return_value = loc_resp
        with patch("natGeo_bot.is_duplicate_video", return_value=False):
            out = natGeo_bot.fetch_loc_public_domain_videos("glacier national park", max_results=1, horizontal_only=True)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][1]["source"], "library_of_congress")

    def test_main_fails_loudly_and_queues_backfill_when_youtube_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "state.json")
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump({"pending_youtube_reels": [], "recent_reels": [], "long_videos": []}, f)

            fake_reel = {
                "topic": "orca",
                "title": "Why Orcas Rule the Ocean",
                "instagram_ok": True,
                "instagram_url": "https://www.instagram.com/reel/abc/",
                "youtube_short_ok": False,
                "youtube_short_url": "",
                "youtube_error": "invalid_grant: Token has been expired or revoked.",
                "instagram_error": "",
            }
            with patch("natGeo_bot.load_publish_state", return_value={"pending_youtube_reels": [], "recent_reels": [], "long_videos": []}), \
                 patch("natGeo_bot.run_reel_pipeline", return_value=fake_reel):
                rc = natGeo_bot.main(["--mode", "reel"])
            self.assertEqual(rc, 2)

    def test_validate_remote_media_url_blocks_non_https_and_loopback(self):
        with self.assertRaises(ValueError):
            natGeo_bot._validate_remote_media_url("http://example.com/v.mp4")
        with self.assertRaises(ValueError):
            natGeo_bot._validate_remote_media_url("file:///etc/passwd")
        with self.assertRaises(ValueError):
            natGeo_bot._validate_remote_media_url("https://127.0.0.1/v.mp4")
        self.assertTrue(natGeo_bot._validate_remote_media_url("https://archive.org/download/a/b.mp4"))
        self.assertTrue(natGeo_bot.is_free_commercial_license("Pixabay Content License"))

    def test_youtube_reauth_pkce_and_csrf_state_validation(self):
        import importlib.util
        reauth_path = os.path.join(natGeo_bot.BASE_DIR, "scripts", "youtube_reauth.py")
        spec = importlib.util.spec_from_file_location("youtube_reauth", reauth_path)
        reauth = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reauth)

        verifier, challenge = reauth.pkce_pair()
        self.assertGreaterEqual(len(verifier), 43)
        url = reauth.build_auth_url("123.apps.googleusercontent.com", "http://127.0.0.1:8080/", "st_ok", challenge)
        self.assertIn("code_challenge_method=S256", url)
        self.assertEqual(reauth.parse_callback("/?code=authcode123&state=st_ok", "st_ok"), "authcode123")
        with self.assertRaises(ValueError):
            reauth.parse_callback("/?code=authcode123&state=wrong_state", "st_ok")

    def test_clean_text_for_tts_expands_percent_units_and_prevents_word_fusion(self):
        raw = "Narrator: A jellyfish’s body is 95% water—gliding at 12 km/h & thriving at 4°C!"
        cleaned = natGeo_bot.clean_text_for_tts(raw)
        self.assertNotIn("Narrator", cleaned)
        self.assertIn("jellyfish's", cleaned)
        self.assertIn("95 percent", cleaned)
        self.assertIn("water, gliding", cleaned)
        self.assertIn("kilometers per hour", cleaned)
        self.assertIn("degrees Celsius", cleaned)

    def test_ensure_complete_sentences_preserves_full_script_without_final_period(self):
        raw = (
            "Did you know the giant manta ray has the largest brain of any fish in the sea? "
            "Its twenty-foot wingspan lets this gentle filter feeder glide effortlessly across open oceans without a single biting tooth"
        )
        cleaned = natGeo_bot._ensure_complete_sentences(raw)
        self.assertIn("twenty-foot wingspan", cleaned)
        self.assertIn("filter feeder", cleaned)
        self.assertTrue(cleaned.endswith("."))

    def test_gemini_invoke_concatenates_multipart_and_skips_thought_parts(self):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {
            "candidates": [{
                "finishReason": "STOP",
                "content": {
                    "parts": [
                        {"thought": True, "text": "Internal reasoning draft..."},
                        {"text": "First half of script. "},
                        {"text": "Second half of script."},
                    ]
                },
            }]
        }
        with patch.dict(os.environ, {"GOOGLE_API_KEY": "test_key_123456"}), \
             patch("natGeo_bot.requests.post", return_value=mock_resp):
            client = natGeo_bot.ChatGoogleGenerativeAI()
            out = client.invoke([natGeo_bot.HumanMessage("hello")])
        self.assertEqual(out.content, "First half of script. Second half of script.")

    def test_narration_validation_rejects_short_fragment_and_retries_or_falls_back(self):
        short_bad = natGeo_bot._GeminiResponse("Think you know this animal?")
        good_script = natGeo_bot._GeminiResponse(
            "Giant manta rays possess the largest brain-to-body ratio of any cold-blooded fish in the ocean. "
            "Stretching over twenty feet from wingtip to wingtip, these peaceful filter feeders never bite prey at all. "
            "Instead, specialized gill plates strain millions of microscopic plankton from tropical currents every single hour. "
            "Even more remarkably, manta rays recognize their own reflections in underwater mirrors. "
            "Every ocean crossing proves true intelligence thrives beneath the waves."
        )
        with patch.object(natGeo_bot.llm, "invoke", side_effect=[short_bad, good_script]):
            narration = natGeo_bot.generate_video_narration(
                "manta ray",
                "https://example.com/manta.mp4",
                {"title": "majestic manta ray gliding", "tags": ["ocean", "manta"]},
                fact_context={"extract": "Manta rays are large eagle rays that filter feed on plankton."},
            )
        words = natGeo_bot.re.findall(r"[A-Za-z0-9']+", narration)
        self.assertGreaterEqual(len(words), 45)
        self.assertIn("manta", narration.lower())

        # Also verify deterministic Wikipedia science fallback if LLM fails all 3 attempts
        with patch.object(natGeo_bot.llm, "invoke", side_effect=RuntimeError("API down")):
            fb = natGeo_bot.generate_video_narration(
                "manta ray",
                "https://example.com/manta.mp4",
                {"title": "manta ray"},
                fact_context={
                    "extract": (
                        "Manta rays are large rays belonging to the genus Mobula. "
                        "They are filter feeders and eat large quantities of zooplankton in the open ocean."
                    )
                },
            )
        fb_words = natGeo_bot.re.findall(r"[A-Za-z0-9']+", fb)
        self.assertGreaterEqual(len(fb_words), 42)
        self.assertIn("manta ray", fb.lower())

    def test_get_audio_duration_reads_exact_wav_pcm_frames(self):
        import wave as _wave
        with tempfile.TemporaryDirectory() as tmpdir:
            wav_path = os.path.join(tmpdir, "exact_test.wav")
            sample_rate = 44100
            target_seconds = 18.5
            num_frames = int(sample_rate * target_seconds)
            with _wave.open(wav_path, "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(b"\x00\x00\x00\x00" * num_frames)
            measured = natGeo_bot.get_audio_duration(wav_path)
            self.assertAlmostEqual(measured, target_seconds, places=3)

    def test_synthesize_text_retries_when_edge_tts_truncates_stream_early(self):
        script = (
            "Snow leopards rule the frozen Himalayan cliffs with unmatched stealth and balance. "
            "Their thick furred tails measure nearly a meter long, acting as both a rudder mid-leap and a warm blanket in blizzards. "
            "Wide nasal cavities warm freezing mountain air before it ever reaches their lungs."
        )
        words_list = natGeo_bot.re.findall(r"[A-Za-z0-9']+", script)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_mp3 = os.path.join(tmpdir, "vo.mp3")
            out_ass = os.path.join(tmpdir, "sub.ass")

            call_count = {"n": 0}

            async def fake_edge(clean_txt, voice, path):
                call_count["n"] += 1
                with open(path, "wb") as f:
                    f.write(b"X" * (1000 if call_count["n"] == 1 else 48_000))
                if call_count["n"] == 1:
                    # Simulate truncated 2-word WebSocket drop
                    return [{"text": "Snow", "start": 0.2, "end": 0.5}, {"text": "leopards", "start": 0.5, "end": 0.9}]
                return [
                    {"text": w, "start": 0.2 + idx * 0.35, "end": 0.5 + idx * 0.35}
                    for idx, w in enumerate(words_list)
                ]

            with patch.object(natGeo_bot, "edge_tts", MagicMock()), \
                 patch("natGeo_bot._synthesize_edge_with_subtitles", side_effect=fake_edge), \
                 patch("natGeo_bot.get_audio_duration", return_value=19.5), \
                 patch("natGeo_bot.time.sleep"):
                vo_res, sub_res = natGeo_bot.synthesize_text(script, output_path=out_mp3, subtitle_path=out_ass)

            self.assertEqual(call_count["n"], 2)
            self.assertEqual(vo_res, os.path.realpath(out_mp3))
            self.assertTrue(os.path.exists(sub_res))

    def test_daily_one_video_per_channel_guard_blocks_same_day_duplicates(self):
        today = natGeo_bot._today_utc()
        already_posted_state = {
            "pending_youtube_reels": [],
            "recent_reels": [{
                "date": today,
                "ts": f"{today}T13:20:00+00:00",
                "topic": "orca",
                "instagram_url": "https://www.instagram.com/reel/today1/",
                "youtube_short_url": "https://youtu.be/today1",
            }],
            "long_videos": [],
        }
        with patch("natGeo_bot.load_publish_state", return_value=already_posted_state), \
             patch("natGeo_bot.run_reel_pipeline") as mock_reel:
            rc = natGeo_bot.main(["--mode", "auto"])
            self.assertEqual(rc, 0)
            mock_reel.assert_not_called()

    def test_reel_qa_blocks_ogv_scientific_supplements_and_low_res_crops(self):
        bad_url = (
            "https://upload.wikimedia.org/wikipedia/commons/9/9b/"
            "Great-hammerhead-sharks-swim-on-their-side-to-reduce-transport-costs-ncomms12289-s2.ogv"
        )
        ok, reason, _ = natGeo_bot.verify_reel_video_quality(
            os.path.join(tempfile.gettempdir(), "x.ogv"),
            topic="hammerhead shark",
            video_url=bad_url,
            use_vision=False,
        )
        self.assertFalse(ok)
        self.assertIn("blocked", reason)

        # Reject 720p landscape clip (crops down to blurry 405x720 on 9:16 Reels)
        with patch("natGeo_bot.probe_video_file", return_value={
            "width": 1280, "height": 720, "duration": 15.0, "fps": 30.0, "bit_rate": 3_000_000,
        }):
            ok_ls, reason_ls, _ = natGeo_bot.verify_reel_video_quality(
                os.path.join(tempfile.gettempdir(), "ls.mp4"), use_vision=False,
            )
            self.assertFalse(ok_ls)
            self.assertIn("1080p", reason_ls)

        # Reject low-bitrate compressed clip
        with patch("natGeo_bot.probe_video_file", return_value={
            "width": 1080, "height": 1920, "duration": 15.0, "fps": 30.0, "bit_rate": 450_000,
        }):
            ok_br, reason_br, _ = natGeo_bot.verify_reel_video_quality(
                os.path.join(tempfile.gettempdir(), "br.mp4"), use_vision=False,
            )
            self.assertFalse(ok_br)
            self.assertIn("bitrate", reason_br)

    def test_reel_qa_detects_blurry_frames_black_bars_and_accepts_sharp_hd(self):
        w, h = 160, 90
        # Smooth blurred ramp: high std_luma, tiny neighbor gradient
        blurry = bytes(int(30 + (x / w) * 180) for _ in range(h) for x in range(w))
        sharp_val, bars = natGeo_bot._compute_frame_sharpness_and_bars(blurry, w, h)
        self.assertLess(sharp_val, natGeo_bot.REEL_MIN_SHARPNESS)
        self.assertFalse(bars)

        # Letterboxed frame: top & bottom 10% solid black, bright textured middle
        lb_rows = []
        for y in range(h):
            for x in range(w):
                if y < 10 or y >= h - 10:
                    lb_rows.append(0)
                else:
                    lb_rows.append(180 if (x + y) % 2 == 0 else 80)
        _, has_lb = natGeo_bot._compute_frame_sharpness_and_bars(bytes(lb_rows), w, h)
        self.assertTrue(has_lb)

        # Sharp textured moving frames pass full technical QA
        fa = bytes(40 + ((x * 29 + y * 17) % 180) for y in range(h) for x in range(w))
        fb = bytes(40 + ((x * 37 + y * 23 + 60) % 180) for y in range(h) for x in range(w))
        fc = bytes(40 + ((x * 43 + y * 31 + 120) % 180) for y in range(h) for x in range(w))
        with patch("natGeo_bot.probe_video_file", return_value={
            "width": 1080, "height": 1920, "duration": 14.0, "fps": 30.0, "bit_rate": 4_500_000,
        }), patch("natGeo_bot._sample_frame_stats", side_effect=[
            (fa, 128.0, 52.0), (fb, 130.0, 51.0), (fc, 126.0, 53.0),
        ]):
            ok, reason, rep = natGeo_bot.verify_reel_video_quality(
                os.path.join(tempfile.gettempdir(), "good.mp4"), topic="orca", use_vision=False,
            )
            self.assertTrue(ok, reason)
            self.assertGreaterEqual(rep["avg_sharpness"], natGeo_bot.REEL_MIN_SHARPNESS)
            self.assertGreaterEqual(rep["motion"], natGeo_bot.REEL_MIN_MOTION)

    def test_check_platform_tokens_fails_closed_when_ig_token_invalid(self):
        fake_dbg = MagicMock()
        fake_dbg.json.return_value = {"data": {"is_valid": False, "error": {"message": "Session invalidated"}}}
        fake_yt = MagicMock()
        fake_yt.channels.return_value.list.return_value.execute.return_value = {
            "items": [{"snippet": {"title": "Geo Serene"}}]
        }
        buf = io.StringIO()
        with patch.object(natGeo_bot, "IG_ACCESS_TOKEN", "EAA_expired_token"), \
             patch.object(natGeo_bot, "IG_USER_ID", "17841400000000000"), \
             patch("natGeo_bot.requests.get", return_value=fake_dbg), \
             patch("natGeo_bot.authenticate_youtube", return_value=fake_yt), \
             contextlib.redirect_stdout(buf):
            rc = natGeo_bot.check_platform_tokens()
        self.assertEqual(rc, 1)
        self.assertIn("INVALID", buf.getvalue())

    def test_generate_viral_reel_package_produces_platform_native_copy(self):
        payload = json.dumps({
            "narration": (
                "An orca's brain weighs up to fifteen pounds, nearly four times heavier than a human brain. "
                "Each pod even speaks its own ocean dialect passed down for generations. "
                "When hunting great white sharks, orcas flip them upside down to trigger instant paralysis. "
                "No other marine predator on Earth comes close. "
                "Would you ever kayak beside a wild pod?"
            ),
            "hook_banner": "4X BIGGER THAN YOUR BRAIN",
            "title": "Why Even Great Whites Fear The Orca",
            "ig_hook": "Great white sharks flee for months when this hunter arrives 🦈",
            "share_prompt": "Send this to the friend who says sharks rule the ocean 😂",
            "first_comment": "Honest answer: would you kayak next to a wild orca? YES or NO 👇",
            "niche_tags": ["oceanlife", "killerwhale"],
            "yt_tags": ["orca vs great white", "killer whale facts", "ocean predators"],
        })
        with patch.object(natGeo_bot.llm, "invoke", return_value=natGeo_bot._GeminiResponse(payload)):
            pkg = natGeo_bot.generate_viral_reel_package(
                "orca", "https://example.com/orca.mp4", {"source": "pexels"},
                visual_hook="A pod of orcas slicing through icy blue water",
                credit_line="Footage: Pexels Free License",
            )
        self.assertEqual(pkg["hook_banner"], "4X BIGGER THAN YOUR BRAIN")
        self.assertNotIn("#shorts", pkg["title"].lower())
        ig_tags = [w for w in pkg["ig_caption"].split() if w.startswith("#")]
        self.assertEqual(len(ig_tags), 5, ig_tags)
        self.assertIn("Send this to", pkg["ig_caption"])
        self.assertNotIn("#reels", pkg["yt_description"].lower())
        self.assertIn("Footage: Pexels Free License", pkg["yt_description"])
        self.assertIn("YES or NO", pkg["first_comment"])

    def test_loc_fetcher_handles_non_list_resource_entries_safely(self):
        loc_resp = MagicMock(status_code=200)
        loc_resp.json.return_value = {
            "results": [{
                "title": "Yellowstone Grizzly Bear Wildlife",
                "access_restricted": False,
                "resources": [{"files": 42}, "bad_entry"],
            }]
        }
        with patch("natGeo_bot.requests.get", return_value=loc_resp):
            out = natGeo_bot.fetch_loc_public_domain_videos("grizzly bear", max_results=2)
        self.assertEqual(out, [])

    def test_verify_rendered_reel_quality_checks_audio_and_frames(self):
        probe_ok = {
            "width": 1080, "height": 1920, "duration": 18.0, "fps": 30.0,
            "bit_rate": 5_000_000, "has_audio": True,
        }
        frame = bytes(120 if i % 2 == 0 else 60 for i in range(160 * 90))
        with patch("natGeo_bot.probe_video_file", return_value=probe_ok), \
             patch("natGeo_bot._has_audible_audio", return_value=True) as mock_aud, \
             patch("natGeo_bot._sample_frame_stats", return_value=(frame, 90.0, 30.0)):
            ok, reason, rep = natGeo_bot.verify_rendered_reel_quality(
                os.path.join(tempfile.gettempdir(), "final.mp4"), min_duration_s=10.0,
            )
        self.assertTrue(ok, reason)
        self.assertEqual(rep["width"], 1080)
        mock_aud.assert_called_once_with(os.path.join(tempfile.gettempdir(), "final.mp4"), probe_ok)

    def test_schedule_ist_window_and_next_prerender_date(self):
        # 2:00 AM IST -> too_early for 18:30 IST (window opens at 14:15 IST)
        t_2am = dt.datetime(2026, 12, 2, 2, 0, tzinfo=schedule_prerender.IST)
        status, _, _ = schedule_prerender.evaluate_publish_window("18:30", now=t_2am)
        self.assertEqual(status, "too_early")
        self.assertEqual(schedule_prerender.next_prerender_date_ist("18:30", now=t_2am), "2026-12-02")

        # 15:00 IST -> inside hold window ("wait")
        t_3pm = dt.datetime(2026, 12, 2, 15, 0, tzinfo=schedule_prerender.IST)
        status, _, delta = schedule_prerender.evaluate_publish_window("18:30", now=t_3pm)
        self.assertEqual(status, "wait")
        self.assertEqual(int(delta), 210 * 60)

        # 18:45 IST -> live window ("now")
        t_645pm = dt.datetime(2026, 12, 2, 18, 45, tzinfo=schedule_prerender.IST)
        status, _, _ = schedule_prerender.evaluate_publish_window("18:30", now=t_645pm)
        self.assertEqual(status, "now")
        self.assertIsNone(schedule_prerender.next_youtube_publish_at("18:30", now=t_645pm))

        # 20:00 IST -> too_late (cutoff 19:30 IST), pre-render rolls to next IST day
        t_8pm = dt.datetime(2026, 12, 2, 20, 0, tzinfo=schedule_prerender.IST)
        status, _, _ = schedule_prerender.evaluate_publish_window("18:30", now=t_8pm)
        self.assertEqual(status, "too_late")
        self.assertEqual(schedule_prerender.next_prerender_date_ist("18:30", now=t_8pm), "2026-12-03")
        self.assertEqual(
            schedule_prerender.next_youtube_publish_at("18:30", now=t_8pm),
            "2026-12-03T13:00:00Z",
        )

        # Tag validation blocks shell/path traversal characters
        self.assertEqual(schedule_prerender.validate_tag("prerender-2026-12-02"), "prerender-2026-12-02")
        with self.assertRaises(ValueError):
            schedule_prerender.validate_tag("prerender-2026-12-02;rm -rf /")

    def test_verify_staged_reel_bundle_detects_checksum_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "reel.mp4"
            meta = Path(tmp) / "reel.json"
            mp4.write_bytes(b"fake-mp4-stream-bytes")
            manifest = {
                "topic": "snow leopard",
                "title": "The Ghost Cat Of The Himalayas",
                "narration": "Snow leopards leap fifty feet in a single bound.",
                "ig_caption": "Caption text #snowleopard",
                "yt_description": "YT description text",
                "mp4_sha256": schedule_prerender.file_sha256(mp4),
            }
            meta.write_text(json.dumps(manifest), encoding="utf-8")
            ok, reason, loaded = schedule_prerender.verify_staged_reel_bundle(mp4)
            self.assertTrue(ok, reason)
            self.assertEqual(loaded["topic"], "snow leopard")

            mp4.write_bytes(b"tampered-mp4-bytes")
            ok2, reason2, _ = schedule_prerender.verify_staged_reel_bundle(mp4)
            self.assertFalse(ok2)
            self.assertIn("SHA-256", reason2)

    def test_upload_video_to_youtube_sets_private_publish_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = os.path.join(tmp, "doc.mp4")
            with open(mp4, "wb") as fh:
                fh.write(b"0" * 32)
            fake_req = MagicMock()
            fake_req.next_chunk.return_value = (None, {"id": "yt123"})
            fake_yt = MagicMock()
            fake_yt.videos.return_value.insert.return_value = fake_req
            with patch("natGeo_bot.authenticate_youtube", return_value=fake_yt), \
                 patch("natGeo_bot.MediaFileUpload", return_value=MagicMock()):
                vid = natGeo_bot.upload_video_to_youtube(
                    mp4, "Title", "Desc", publish_at="2026-12-06T13:00:00Z",
                )
            self.assertEqual(vid, "yt123")
            sent_body = fake_yt.videos.return_value.insert.call_args.kwargs["body"]
            self.assertEqual(sent_body["status"]["privacyStatus"], "private")
            self.assertEqual(sent_body["status"]["publishAt"], "2026-12-06T13:00:00Z")

            with self.assertRaises(ValueError):
                natGeo_bot.upload_video_to_youtube(
                    mp4, "Title", "Desc", privacy_status="unlisted", publish_at="2026-12-06T13:00:00Z",
                )

    def test_run_reel_pipeline_reuses_staged_bundle_and_holds_for_630pm_ist(self):
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "reel.mp4"
            meta = Path(tmp) / "reel.json"
            mp4.write_bytes(b"staged-reel-bytes")
            manifest = {
                "topic": "orca",
                "title": "Why Even Great Whites Fear The Orca",
                "hook_banner": "4X BIGGER BRAIN",
                "hook_style": "shock_stat",
                "narration": "Orcas hunt great whites with precision.",
                "ig_caption": "Great whites vanish for months.",
                "yt_description": "Orca biology facts.",
                "yt_tags": ["orca", "wildlife"],
                "first_comment": "YES or NO?",
                "primary_url": "https://cdn.example.com/orca1.mp4",
                "video_urls": ["https://cdn.example.com/orca1.mp4", "https://cdn.example.com/orca2.mp4"],
                "source": "pexels",
                "clip_count": 2,
                "top_vision_score": 9,
                "rendered_info": {"duration": 18.0},
                "qa_summary": "2 clip(s), vision=9/10",
                "mp4_sha256": schedule_prerender.file_sha256(mp4),
            }
            meta.write_text(json.dumps(manifest), encoding="utf-8")
            state = {}
            target_dt = dt.datetime(2026, 12, 2, 18, 30, tzinfo=schedule_prerender.IST)
            with patch("natGeo_bot.fetch_and_download_reel_clips") as mock_fetch, \
                 patch("natGeo_bot.ensure_long_lived_ig_token"), \
                 patch("natGeo_bot.init_reel_upload", return_value=("cid_99", "https://rupload.facebook.com/x")), \
                 patch("natGeo_bot.upload_reel_video"), \
                 patch("natGeo_bot.wait_for_media_container") as mock_wait_ig, \
                 patch("natGeo_bot.publish_media_container", return_value={"id": "ig_55"}) as mock_pub_ig, \
                 patch("natGeo_bot.get_media_permalink", return_value="https://www.instagram.com/reel/abc/"), \
                 patch("natGeo_bot.post_instagram_comment"), \
                 patch("natGeo_bot.upload_video_to_youtube", return_value="yt_77"), \
                 patch("natGeo_bot.post_youtube_comment"), \
                 patch("natGeo_bot.save_video_to_history") as mock_hist, \
                 patch("natGeo_bot.save_reel_qa_bundle"), \
                 patch("natGeo_bot.generate_tweet_from_video", return_value="tweet"), \
                 patch("natGeo_bot.post_to_twitter_text_only"), \
                 patch("natGeo_bot.save_publish_state"), \
                 patch.object(schedule_prerender, "evaluate_publish_window", return_value=("wait", target_dt, 180.0)), \
                 patch.object(schedule_prerender, "sleep_until", return_value=175.0) as mock_sleep, \
                 patch.object(schedule_prerender, "delete_prerender_release", return_value=True) as mock_del, \
                 contextlib.redirect_stdout(io.StringIO()):
                res = natGeo_bot.run_reel_pipeline(
                    state,
                    staged_mp4=str(mp4),
                    prerender_tag="prerender-2026-12-02",
                    target_ist="18:30",
                )
            mock_fetch.assert_not_called()
            mock_wait_ig.assert_called_once_with("cid_99")
            mock_sleep.assert_called_once()
            mock_pub_ig.assert_called_once_with("cid_99")
            self.assertEqual(mock_hist.call_count, 2)
            mock_del.assert_called_once_with("prerender-2026-12-02")
            self.assertTrue(res["from_staged"])
            self.assertTrue(res["instagram_ok"])
            self.assertTrue(res["youtube_short_ok"])

    def test_main_enforce_window_exits_cleanly_off_hours(self):
        t_2am = dt.datetime(2026, 12, 2, 18, 30, tzinfo=schedule_prerender.IST)
        with patch("natGeo_bot.load_publish_state", return_value={}), \
             patch("natGeo_bot.run_reel_pipeline") as mock_run, \
             patch("natGeo_bot._write_step_summary"), \
             patch.object(schedule_prerender, "evaluate_publish_window", return_value=("too_early", t_2am, 59400.0)), \
             contextlib.redirect_stdout(io.StringIO()):
            rc = natGeo_bot.main(["--mode", "auto", "--target-ist", "18:30", "--enforce-window"])
        self.assertEqual(rc, 0)
        mock_run.assert_not_called()

    def test_base_hashtags_swap_for_earth_weather_topics(self):
        for geo in ("volcano lava", "aurora borealis", "lightning storm", "glacier", "waterfall", "sandstorm", "bioluminescent waves"):
            self.assertEqual(natGeo_bot._base_topic_hashtags(geo), ["#nature", "#earthfacts"], geo)
        for animal in ("orca", "bengal tiger", "coral reef", "snow leopard", "clouded leopard"):
            self.assertEqual(natGeo_bot._base_topic_hashtags(animal), ["#wildlife", "#animalfacts"], animal)

        ig_geo = natGeo_bot._build_default_ig_caption("volcano lava", "Molten River")
        self.assertIn("#nature #earthfacts", ig_geo)
        self.assertNotIn("#animalfacts", ig_geo)
        yt_geo = natGeo_bot._build_default_yt_description("lightning storm", "Sky Bolt", "Fast plasma bolt.")
        self.assertIn("#nature #earthfacts", yt_geo)
        self.assertNotIn("#animalfacts", yt_geo)


if __name__ == "__main__":
    unittest.main()
