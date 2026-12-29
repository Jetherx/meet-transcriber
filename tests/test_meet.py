"""Unit tests for the pure helpers in the `meet` CLI.

`meet` has no .py extension, so it is loaded the same way as in CLAUDE.md:
SourceFileLoader + spec_from_loader. Run from the repo root:

    python3 -m unittest discover tests
"""

import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import random
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import unittest.mock
import wave
from pathlib import Path


MEET = Path(__file__).resolve().parent.parent / "meet"


def load_meet():
    loader = importlib.machinery.SourceFileLoader("meet", str(MEET))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("meet", loader))
    loader.exec_module(module)
    return module


meet = load_meet()


def seg(text, start=0.0, end=1.0, speaker="Me"):
    return {"text": text, "start": start, "end": end, "speaker": speaker}


def pcm_wav(payload, data_size=None, riff_size=None):
    """16 kHz mono 16-bit WAV. data_size/riff_size default to a consistent header."""
    if data_size is None:
        data_size = len(payload)
    fmt = struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16)
    body = b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", data_size) + payload
    if riff_size is None:
        riff_size = len(body)
    return b"RIFF" + struct.pack("<I", riff_size) + b"WAVE" + body


class ParseValueTests(unittest.TestCase):
    def test_quotes_are_kept_verbatim(self):
        self.assertEqual(meet.parse_value('"hello"'), "hello")
        self.assertEqual(meet.parse_value("'hello'"), "hello")
        self.assertEqual(meet.parse_value('"hello # not a comment"'), "hello # not a comment")
        self.assertEqual(meet.parse_value('"value with "inner" quote"'), 'value with "inner" quote')
        self.assertEqual(meet.parse_value("  'keep  spaces'  "), "keep  spaces")
        self.assertEqual(meet.parse_value('""'), "")
        self.assertEqual(meet.parse_value('"hello'), "hello")  # no closing quote

    def test_unquoted_value_stops_at_hash_comment(self):
        self.assertEqual(meet.parse_value("hello # comment"), "hello")
        self.assertEqual(meet.parse_value("hello#notcomment"), "hello#notcomment")
        self.assertEqual(meet.parse_value("  spaced  "), "spaced")
        self.assertEqual(meet.parse_value("0"), "0")
        self.assertEqual(meet.parse_value(""), "")

    def test_truthy(self):
        for value in ("1", "true", "YES", "on", " true ", 1, True):
            self.assertTrue(meet.truthy(value), repr(value))
        for value in ("0", "false", "no", "off", "", "2", None):
            self.assertFalse(meet.truthy(value), repr(value))


class SlugAndTagTests(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(meet.slugify("Pricing sync"), "pricing-sync")
        self.assertEqual(meet.slugify("Migração"), "migracao")
        self.assertEqual(meet.slugify("São Paulo Q&A 2026"), "sao-paulo-q-a-2026")
        self.assertEqual(meet.slugify("Hello!! World"), "hello-world")
        self.assertEqual(meet.slugify("  multiple   spaces  "), "multiple-spaces")
        self.assertEqual(meet.slugify("hello-world-this-is-a-very-long-title", 20), "hello-world-this-is")

    # Every name, typed or from the calendar: (name, slug).
    SLUG_CASES = [
        ("Q4 Review [Draft] | Ana #2", "q4-review-draft-ana-2"),
        ("1:1 Ana / João", "1-1-ana-joao"),
        ("Reunião: Planejamento ^v2", "reuniao-planejamento-v2"),
        ("WEEKLY SYNC", "weekly-sync"),
        ("ALL-HANDS: Q4 PLANNING", "all-hands-q4-planning"),
        ("🎉🚀", "meeting"),
        ("???", "meeting"),
        ("日本語の会議", "meeting"),
        ("", "meeting"),
        ("---", "meeting"),
        ("Weekly product and engineering planning sync with the extended leadership team and partners",
         "weekly-product-and-engineering-planning-sync-with-the"),
        ("a" * 80, "a" * 60),
        ("Ana's 1:1 — follow-up", "anas-1-1-follow-up"),
        ("Ana’s 1:1 — follow-up", "anas-1-1-follow-up"),
        ("Anaʼs sync", "anas-sync"),
        ("Straße Ærø", "strasse-aero"),
        ("Łódź Œuvre Þing", "lodz-oeuvre-thing"),
        ("Back\\slash: path/to C# [[link]]", "back-slash-path-to-c-link"),
        ("Planning 🎉 sync", "planning-sync"),
    ]

    def test_slugify_rules(self):
        for name, slug in self.SLUG_CASES:
            self.assertEqual(meet.slugify(name), slug, repr(name))
        self.assertEqual(meet.slugify(None), "meeting")

    def test_slug_is_always_obsidian_safe(self):
        started = dt.datetime(2026, 11, 9, 17, 0, 0)
        for name, _ in self.SLUG_CASES:
            slug = meet.slugify(name)
            self.assertRegex(slug, r"^[a-z0-9]+(-[a-z0-9]+)*$", repr(name))  # no edge or doubled hyphens
            self.assertLessEqual(len(slug), meet.SLUG_MAX)
            self.assertRegex(meet.output_name({"initiative": slug}, started) + ".md",
                             r"^\d{4}-\d{2}-\d{2}_\d{4}_[a-z0-9-]+\.md$")

    def test_long_slug_cuts_on_a_word_boundary(self):
        words = "alpha-bravo-charlie-delta-echo-foxtrot-golf-hotel-india-juliett"  # 63 chars
        self.assertEqual(meet.slugify(words), "alpha-bravo-charlie-delta-echo-foxtrot-golf-hotel-india")
        exact = "a" * 30 + "-" + "b" * 29  # exactly 60: kept whole
        self.assertEqual(meet.slugify(exact), exact)
        self.assertEqual(meet.slugify(exact + " c"), exact)  # boundary right at 60
        one_long_word = "x-" + "y" * 70  # only boundary is before 20 chars: hard cut
        self.assertEqual(meet.slugify(one_long_word), ("x-" + "y" * 70)[:60])

    def test_meeting_names(self):
        self.assertEqual(meet.meeting_names("  Weekly\n\t sync  "), ("Weekly sync", "weekly-sync"))
        self.assertEqual(meet.meeting_names(""), ("Meeting", "meeting"))
        self.assertEqual(meet.meeting_names("   "), ("Meeting", "meeting"))
        self.assertEqual(meet.meeting_names("🎉🚀"), ("🎉🚀", "meeting"))  # title kept, slug falls back
        self.assertEqual(meet.meeting_names("Q4 Review [Draft] | Ana #2"),
                         ("Q4 Review [Draft] | Ana #2", "q4-review-draft-ana-2"))

    def test_heading_text_strips_obsidian_markup(self):
        self.assertEqual(meet.heading_text("Q4 Review [Draft] | Ana #2"), "Q4 Review Draft Ana 2")
        self.assertEqual(meet.heading_text("Reunião: Planejamento ^v2"), "Reunião: Planejamento v2")
        self.assertEqual(meet.heading_text("1:1 Ana / João"), "1:1 Ana / João")
        self.assertEqual(meet.heading_text("Sync #infra [[Roadmap]]"), "Sync infra Roadmap")
        self.assertEqual(meet.heading_text("🎉🚀"), "🎉🚀")
        self.assertEqual(meet.heading_text("#^[]|"), "Meeting")
        self.assertEqual(meet.heading_text(""), "Meeting")

    def test_tagify_keeps_accents_and_drops_numeric(self):
        self.assertEqual(meet.tagify("Migração"), "migração")
        self.assertEqual(meet.tagify("team/q4"), "team/q4")
        self.assertEqual(meet.tagify("  hello world "), "hello-world")
        self.assertEqual(meet.tagify("Q4!"), "q4")
        self.assertEqual(meet.tagify("123"), "")
        self.assertEqual(meet.tagify("42-7"), "")
        self.assertEqual(meet.tagify("---"), "")

    def test_parse_tags(self):
        self.assertEqual(meet.parse_tags("pricing, q4"), ["pricing", "q4"])
        self.assertEqual(meet.parse_tags("#pricing #q4"), ["pricing", "q4"])
        self.assertEqual(meet.parse_tags("pricing, pricing, q4"), ["pricing", "q4"])
        self.assertEqual(meet.parse_tags("#Migração, 42"), ["migração"])
        self.assertEqual(meet.parse_tags("  #one,#two  three "), ["one", "two", "three"])
        self.assertEqual(meet.parse_tags(None), [])
        self.assertEqual(meet.parse_tags(""), [])


class TimeTests(unittest.TestCase):
    def test_hms(self):
        self.assertEqual(meet.hms(0), "00:00:00")
        self.assertEqual(meet.hms(61), "00:01:01")
        self.assertEqual(meet.hms(3661), "01:01:01")
        self.assertEqual(meet.hms(59.9), "00:00:59")
        self.assertEqual(meet.hms(-5), "00:00:00")

    def test_parse_time(self):
        self.assertIsNone(meet.parse_time(""))
        self.assertIsNone(meet.parse_time(None))
        naive = meet.parse_time("2026-10-16T14:30:00")
        self.assertEqual(naive, dt.datetime(2026, 10, 16, 14, 30, 0))
        self.assertIsNone(naive.tzinfo)
        offset = meet.parse_time("2026-10-16T11:30:00-03:00")
        self.assertEqual(offset, dt.datetime(2026, 10, 16, 11, 30, tzinfo=dt.timezone(dt.timedelta(hours=-3))))

    def test_parse_time_trailing_z(self):
        # Recorder timestamps at UTC+0 end in Z. Python 3.9 fromisoformat rejects that.
        got = meet.parse_time("2026-10-16T14:30:00Z")
        self.assertEqual(got, dt.datetime(2026, 10, 16, 14, 30, tzinfo=dt.timezone.utc))


class HallucinationTests(unittest.TestCase):
    def assert_junk(self, lines):
        for line in lines:
            with self.subTest(line=line):
                self.assertTrue(meet.is_hallucination(line))

    def assert_kept(self, lines):
        for line in lines:
            with self.subTest(line=line):
                self.assertFalse(meet.is_hallucination(line))

    def test_real_speech_that_mentions_an_outro_word_is_kept(self):
        self.assert_kept([
            "If customers subscribe annually we give 20% off.",
            "We should subscribe the team to the newsletter tomorrow.",
            "If they subscribe, we win.",
            "Thanks for watching the demo, the numbers are in.",
            "Thank you for watching the numbers with me.",
            "Obrigado por assistir a apresentação de hoje.",
            "As legendas pela comunidade estão erradas neste trecho.",
            "I found the file on amara.org yesterday.",
            "See you next time, subscribe",
            "subscribed",
            "Please unsubscribe from that list.",
            "hello [Music] there",
            "[Music] extra",
        ])

    def test_outro_junk_lines_are_dropped(self):
        self.assert_junk([
            "Thanks for watching",
            "Thanks for watching!",
            "thanks for watching.",
            "Thank you for watching",
            "Obrigado por assistir",
            "Obrigada por assistir.",
            "Please subscribe",
            "Subscribe",
            "Subscribe!",
            "Subscribe to my channel",
            "Don't forget to subscribe",
            "Like and subscribe",
            "Inscreva-se",
            "Inscreva-se no canal",
            "Por favor, inscreva-se",
            "Legendas pela comunidade",
            "Legendas pela comunidade Amara.org",
            "Subtitles by the Amara.org community",
            "www.amara.org",
            "amara.org",
            "Thanks for watching! Please subscribe",
        ])

    def test_noise_markers_are_dropped(self):
        self.assert_junk(["[Music]", "[BLANK_AUDIO]", "(música)", "[Applause]", " (music) "])


class CollapseRepeatsTests(unittest.TestCase):
    def texts(self, items):
        return [s["text"] for s in meet.collapse_repeats([seg(t, i, i + 0.5) for i, t in enumerate(items)])]

    def test_consecutive_duplicate_dropped_even_when_short(self):
        self.assertEqual(self.texts(["ok", "ok"]), ["ok"])
        self.assertEqual(self.texts(["Hello!", "hello"]), ["Hello!"])
        self.assertEqual(self.texts(["Yes.", "yes"]), ["Yes."])

    def test_short_line_can_repeat_later(self):
        self.assertEqual(self.texts(["ok", "other", "ok"]), ["ok", "other", "ok"])

    def test_long_line_dropped_on_third_occurrence(self):
        line = "one two three four"
        self.assertEqual(self.texts([line, "x", line, "y", line]), [line, "x", line, "y"])

    def test_consecutive_long_line_dropped_on_the_second(self):
        line = "same words here now"
        self.assertEqual(self.texts([line, line]), [line])


class BleedTests(unittest.TestCase):
    def test_long_echo_run_is_removed_and_the_rest_kept(self):
        text = meet.remove_echoed_words(
            "hello there can everyone hear me yes loud and clear",
            "yes loud and clear thanks",
        )
        self.assertEqual(text, "hello there can everyone hear me")

    def test_segment_that_is_only_an_echo_is_dropped(self):
        self.assertEqual(
            meet.remove_echoed_words(
                "yes loud and clear thanks so much",
                "yes loud and clear thanks so much everyone",
            ),
            "",
        )

    def test_mostly_echoed_segment_is_dropped(self):
        self.assertEqual(
            meet.remove_echoed_words("yes ok sure", "yes ok sure absolutely"),
            "",
        )
        self.assertEqual(
            meet.remove_echoed_words("alpha beta gamma delta epsilon", "gamma delta epsilon zeta"),
            "",
        )

    def test_different_words_and_reordered_words_stay(self):
        self.assertEqual(
            meet.remove_echoed_words("totally different words here", "nothing in common at all really"),
            "totally different words here",
        )
        self.assertEqual(
            meet.remove_echoed_words("can you hear me yes", "yes I can hear you"),
            "can you hear me yes",
        )

    def test_drop_bleed_removes_echo_and_quiet_overlap(self):
        me = [
            seg("I think we should start", 0, 2),
            seg("yes loud and clear thanks", 10, 12),
            seg("faint overlap words", 20, 22),
            seg("normal speech alone", 30, 32),
        ]
        them = [
            seg("yes loud and clear thanks everyone", 10, 12, "Them"),
            seg("they are talking over this", 20, 22, "Them"),
        ]
        levels = {0: 0.2, 10: 0.2, 20: 0.05, 30: 0.2}
        kept = meet.drop_bleed(me, them, lambda s: levels[s["start"]])
        self.assertEqual([s["text"] for s in kept], ["I think we should start", "normal speech alone"])

    def test_loud_overlap_that_is_not_an_echo_stays(self):
        me = [
            seg("my own words here", 0, 2),
            seg("loud overlap reply", 5, 7),
        ]
        them = [seg("they talk now please", 5, 7, "Them")]
        kept = meet.drop_bleed(me, them, lambda s: 0.2)
        self.assertEqual([s["text"] for s in kept], ["my own words here", "loud overlap reply"])

    def test_quiet_overlap_stays_when_there_is_no_clean_reference(self):
        me = [seg("this is my own sentence", 0, 1)]
        them = [seg("completely different words from them", 0, 1, "Them")]
        kept = meet.drop_bleed(me, them, lambda s: 0.01)
        self.assertEqual([s["text"] for s in kept], ["this is my own sentence"])

    def test_echo_near_the_segment_is_removed_and_far_echo_is_not(self):
        me = [seg("yes loud and clear thanks", 0, 1)]
        near = [seg("yes loud and clear thanks", 1.5, 3, "Them")]
        far = [seg("yes loud and clear thanks", 30, 32, "Them")]
        self.assertEqual(meet.drop_bleed(me, near, lambda s: 0.2), [])
        self.assertEqual(
            [s["text"] for s in meet.drop_bleed(list(me), far, lambda s: 0.2)],
            ["yes loud and clear thanks"],
        )


class LanguageTests(unittest.TestCase):
    def test_stopwords_and_whisper_langs(self):
        segs = [
            seg("não sei se você está bem"),
            seg("the meeting is about the budget and we will review it"),
            seg("we should talk about our plan"),
            seg("xyzzy plugh"),
        ]
        self.assertEqual(meet.detect_languages(segs, ["de", "en"]), ["en", "pt", "de"])

    def test_one_language_and_whisper_only(self):
        self.assertEqual(meet.detect_languages([seg("não sei se você está bem")], []), ["pt"])
        self.assertEqual(meet.detect_languages([], ["pt"]), ["pt"])
        self.assertEqual(meet.detect_languages([], [None, ""]), [])
        self.assertEqual(meet.detect_languages([], ["en", "en"]), ["en"])


class MarkdownTests(unittest.TestCase):
    def test_build_body_joins_sorts_and_marks_time(self):
        body = meet.build_body([
            seg("Later", 31, 32, "Me"),
            seg("Hello", 0, 1, "Me"),
            seg("there", 1.2, 2, "Me"),
            seg("Fine", 3, 4, "Them"),
        ])
        self.assertEqual(body, (
            "**[00:00:00]**\n"
            "\n"
            "**Me:** Hello there\n"
            "\n"
            "**Them:** Fine\n"
            "\n"
            "**[00:00:31]**\n"
            "\n"
            "**Me:** Later\n"
        ))

    def test_build_body_gap_and_marker_boundaries(self):
        joined = meet.build_body([seg("A", 0, 1, "Me"), seg("B", 2.9, 4, "Me")])
        split = meet.build_body([seg("A", 0, 1, "Me"), seg("B", 3.0, 4, "Me")])
        self.assertIn("**Me:** A B\n", joined)
        self.assertNotIn("**Me:** A B\n", split)
        same_block = meet.build_body([seg("A", 0, 1, "Me"), seg("B", 29.9, 31, "Them")])
        new_block = meet.build_body([seg("A", 0, 1, "Me"), seg("B", 30, 31, "Them")])
        self.assertNotIn("**[00:00:29]**", same_block)
        self.assertIn("**[00:00:30]**", new_block)
        self.assertEqual(meet.build_body([]), "_No speech detected._\n")

    def test_render_markdown_matches_the_transcript_shape(self):
        info = {"title": "Pricing sync", "initiative": "pricing-sync", "tags": ["pricing", "q4"]}
        started = dt.datetime(2026, 10, 16, 14, 30, 0)
        ended = dt.datetime(2026, 10, 16, 15, 2, 14)
        segs = [
            seg("Olá pessoal, can everyone hear me?", 0, 2, "Me"),
            seg("Yes, loud and clear.", 3, 5, "Them"),
        ]
        self.assertEqual(meet.render_markdown(info, started, ended, segs, ["pt", "en"]), (
            "---\n"
            'title: "Pricing sync"\n'
            "date: 2026-10-16\n"
            'start_time: "14:30"\n'
            'end_time: "15:02"\n'
            'duration: "00:32:14"\n'
            "initiative: pricing-sync\n"
            "language: [pt, en]\n"
            "tags: [pricing, q4]\n"
            "source: local-recording\n"
            "---\n"
            "\n"
            "# Pricing sync\n"
            "\n"
            "#pricing #q4\n"
            "\n"
            "**[00:00:00]**\n"
            "\n"
            "**Me:** Olá pessoal, can everyone hear me?\n"
            "\n"
            "**Them:** Yes, loud and clear.\n"
        ))
        self.assertEqual(meet.output_name(info, started), "2026-10-16_1430_pricing-sync")

    def test_render_markdown_variants(self):
        started = dt.datetime(2026, 10, 16, 14, 30, 0)
        ended = dt.datetime(2026, 10, 16, 15, 2, 14)
        empty = meet.render_markdown({"name": "Standup", "initiative": "standup"}, started, ended, [], [])
        self.assertIn('title: "Standup"\n', empty)
        self.assertIn("language: unknown\n", empty)
        self.assertIn("tags: []\n", empty)
        self.assertNotIn("#standup", empty)
        self.assertTrue(empty.endswith("_No speech detected._\n"))

        one = meet.render_markdown({"initiative": "x", "tags": ["a", "a", "b"]}, started, ended, [], ["en"])
        self.assertIn("language: en\n", one)
        self.assertIn("tags: [a, b]\n", one)
        self.assertIn("#a #b\n", one)

        quoted = meet.render_markdown({"title": 'Say "hi"', "initiative": "say-hi"}, started, ended, [], ["en"])
        self.assertIn('title: "Say \\"hi\\""\n', quoted)
        self.assertIn('# Say "hi"\n', quoted)

        # Frontmatter keeps the original title verbatim; only the heading drops # ^ [ ] |.
        marked = meet.render_markdown({"name": "Q4 Review [Draft] | Ana #2", "initiative": "q4-review-draft-ana-2"},
                                      started, ended, [], ["en"])
        self.assertIn('title: "Q4 Review [Draft] | Ana #2"\n', marked)
        self.assertIn("\n# Q4 Review Draft Ana 2\n", marked)
        caret = meet.render_markdown({"name": "Reunião: Planejamento ^v2", "initiative": "reuniao-planejamento-v2"},
                                     started, ended, [], ["pt"])
        self.assertIn('title: "Reunião: Planejamento ^v2"\n', caret)
        self.assertIn("\n# Reunião: Planejamento v2\n", caret)

    def test_same_name_same_minute_gets_a_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for second in (5, 40):
                started = dt.datetime(2026, 11, 9, 17, 0, second)
                title, slug = meet.meeting_names("Q4 Review [Draft] | Ana #2")
                info = {"name": title, "initiative": slug}
                name = meet.output_name(info, started)
                paths.append(meet.write_atomic(tmp, name, meet.render_markdown(info, started, started, [], [])))
            self.assertEqual([p.name for p in paths], ["2026-11-09_1700_q4-review-draft-ana-2.md",
                                                       "2026-11-09_1700_q4-review-draft-ana-2-2.md"])


class SetConfigTests(unittest.TestCase):
    def test_new_file_starts_from_the_example_with_no_inbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "conf" / "config"
            meet.set_config({"MEET_MIC": "C922"}, path)
            text = path.read_text()
            self.assertIn('MEET_INBOX=""\n', text)
            self.assertIn('MEET_MIC="C922"\n', text)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_replaces_active_then_commented_line_and_keeps_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config"
            path.write_text('# keep me\n# MEET_MIC="old"\nMEET_INBOX="/old"\nMEET_KEEP_AUDIO=1\n')
            meet.set_config({"MEET_INBOX": "/new/Meet Notes", "MEET_MIC": "C922", "MEET_PROMPT": 'Oi, "pessoal".'}, path)
            self.assertEqual(path.read_text(), '# keep me\nMEET_MIC="C922"\nMEET_INBOX="/new/Meet Notes"\n'
                                               'MEET_KEEP_AUDIO=1\nMEET_PROMPT="Oi, "pessoal"."\n')
            self.assertEqual(list(Path(tmp).glob(".*")), [])

    def test_rejects_newlines_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config"
            with self.assertRaises(ValueError):
                meet.set_config({"MEET_PROMPT": "a\nMEET_INBOX=/x"}, path)
            self.assertFalse(path.exists())
            target = Path(tmp) / "target"
            target.write_text("keep")
            path.symlink_to(target)
            with self.assertRaises(ValueError):
                meet.set_config({"MEET_MIC": "x"}, path)
            self.assertEqual(target.read_text(), "keep")


class WriteAtomicTests(unittest.TestCase):
    def test_writes_utf8_and_disambiguates_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "nested" / "inbox"
            first = meet.write_atomic(inbox, "note", "café — já\n")
            second = meet.write_atomic(inbox, "note", "second")
            third = meet.write_atomic(inbox, "note", "third")
            self.assertEqual([first.name, second.name, third.name], ["note.md", "note-2.md", "note-3.md"])
            self.assertEqual(first.read_text(encoding="utf-8"), "café — já\n")
            self.assertEqual(first.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(inbox.glob(".*")), [])
            self.assertTrue(inbox.is_dir())

    def test_does_not_follow_a_symlink_or_overwrite_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            secret = tmp / "secret"
            secret.write_text("keep")
            inbox = tmp / "inbox"
            inbox.mkdir()
            tmp_link = inbox / f".note.md.{os.getpid()}.tmp"
            tmp_link.symlink_to(secret)
            (inbox / "note.md").symlink_to(secret)
            written = meet.write_atomic(inbox, "note", "body\n")
            self.assertEqual(written.name, "note-2.md")
            self.assertEqual(written.read_text(encoding="utf-8"), "body\n")
            self.assertEqual(written.stat().st_mode & 0o777, 0o600)
            self.assertEqual(secret.read_text(encoding="utf-8"), "keep")
            self.assertFalse(tmp_link.exists())


class MicDeviceTests(unittest.TestCase):
    def test_last_mic_line_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = meet.Path(tmp)
            self.assertIsNone(meet.mic_device(d))  # no log yet
            (d / "capture.log").write_text(
                '10:00:00.000 mic: using "C922 Pro Stream Webcam"\n'
                '10:00:00.500 mic: recording at 16000 Hz, 2 ch\n'
                '10:05:00.000 mic: using "soundcore P40i"\n'
                '10:05:00.100 system: ok\n', encoding="utf-8")
            self.assertEqual(meet.mic_device(d), "soundcore P40i")

    def test_unknown_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = meet.Path(tmp)
            (d / "capture.log").write_text('10:00:00.000 mic: using "?"\n', encoding="utf-8")
            self.assertIsNone(meet.mic_device(d))


class InputTests(unittest.TestCase):
    LIST = "  soundcore P40i\n* C922 Pro Stream Webcam\n  MacBook Pro Microphone\n  meet-capture\n"

    def test_parse_skips_our_aggregate(self):
        self.assertEqual(meet.parse_inputs(self.LIST), [
            ("soundcore P40i", False), ("C922 Pro Stream Webcam", True), ("MacBook Pro Microphone", False)])

    def test_pick_like_the_recorder(self):
        inputs = meet.parse_inputs(self.LIST)
        self.assertEqual(meet.pick_input(inputs, ""), ("C922 Pro Stream Webcam", False))
        self.assertEqual(meet.pick_input(inputs, "macbook"), ("MacBook Pro Microphone", True))
        self.assertEqual(meet.pick_input(inputs, "AirPods"), ("C922 Pro Stream Webcam", False))
        self.assertEqual(meet.pick_input([], ""), (None, False))


class RepairWavTests(unittest.TestCase):
    def test_repairs_data_and_riff_sizes(self):
        payload = b"\x01\x00" * 100
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mic.wav"
            path.write_bytes(pcm_wav(payload, data_size=0, riff_size=0))
            meet.repair_wav(path)
            blob = path.read_bytes()
            self.assertEqual(struct.unpack_from("<I", blob, 40)[0], len(payload))
            self.assertEqual(struct.unpack_from("<I", blob, 4)[0], len(blob) - 8)
            with wave.open(str(path)) as handle:
                self.assertEqual(handle.getnframes(), 100)
                self.assertEqual(handle.readframes(100), payload)

    def test_leaves_a_consistent_or_non_wav_file_alone(self):
        payload = b"\x01\x00" * 10
        with tempfile.TemporaryDirectory() as tmp:
            ok = Path(tmp) / "ok.wav"
            raw = pcm_wav(payload)
            ok.write_bytes(raw)
            meet.repair_wav(ok)
            self.assertEqual(ok.read_bytes(), raw)

            riff_only = Path(tmp) / "riff.wav"
            raw_riff = pcm_wav(payload, riff_size=1)
            riff_only.write_bytes(raw_riff)
            meet.repair_wav(riff_only)
            self.assertEqual(riff_only.read_bytes(), raw_riff)

            other = Path(tmp) / "nope.bin"
            other.write_bytes(b"not a wav!!!!")
            meet.repair_wav(other)
            self.assertEqual(other.read_bytes(), b"not a wav!!!!")

            short = Path(tmp) / "short.bin"
            short.write_bytes(b"RIFF")
            meet.repair_wav(short)
            self.assertEqual(short.read_bytes(), b"RIFF")


class PrivacyTests(unittest.TestCase):
    def test_recorder_command_is_exact(self):
        binary = "/Users/me/meet.release/bin/meet-capture"
        self.assertTrue(meet.is_recorder_command(binary, binary))
        self.assertTrue(meet.is_recorder_command(binary + " /tmp/rec dir", binary))
        self.assertTrue(meet.is_recorder_command("  " + binary + "  ", binary))
        self.assertFalse(meet.is_recorder_command("vim " + binary, binary))
        self.assertFalse(meet.is_recorder_command("pgrep -f " + binary, binary))
        self.assertFalse(meet.is_recorder_command(binary + "-evil /tmp", binary))
        self.assertFalse(meet.is_recorder_command("", binary))

    def test_this_process_is_not_the_recorder(self):
        self.assertFalse(meet.is_our_recorder(os.getpid()))

    def test_recording_id_cannot_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            root = tmp / "recordings"
            root.mkdir()
            outside = tmp / "outside"
            outside.mkdir()
            (outside / "info.json").write_text("{}")
            good = root / "2026-10-16_120000_demo"
            good.mkdir()
            (good / "info.json").write_text("{}")
            (root / "linked").symlink_to(outside)
            old = meet.RECORDINGS
            meet.RECORDINGS = root
            try:
                self.assertEqual(meet.recording_from_id("2026-10-16_120000_demo"), good.resolve())
                self.assertEqual(meet.recording_from_id("missing"), (root / "missing").resolve())
                for bad in ("../outside", "..", ".", "/etc", "nested/id", "x/../../outside", "", "linked"):
                    self.assertIsNone(meet.recording_from_id(bad), bad)
                self.assertEqual(meet.recording_dirs(), [good.resolve()])
                self.assertIsNone(meet.resolve_recording(outside))
                self.assertIsNone(meet.resolve_recording(root))
            finally:
                meet.RECORDINGS = old


class RestartAudioTests(unittest.TestCase):
    def test_recorder_takes_the_request(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / meet.RESTART_FILE

            def recorder():  # what meet-capture does on its 2 s levels tick
                for _ in range(50):
                    if req.exists():
                        req.unlink()
                        return
                    threading.Event().wait(0.02)

            t = threading.Thread(target=recorder)
            t.start()
            self.assertTrue(meet.request_restart(tmp, wait=2))
            t.join()
            self.assertFalse(req.exists())

    def test_old_recorder_leaves_no_request_behind(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(meet.request_restart(tmp, wait=0.2))
            self.assertFalse((Path(tmp) / meet.RESTART_FILE).exists())


# ---------------------------------------------------------------- voices

LINE = re.compile(r"^\*\*(Me|Them):\*\*\s*(.*)$")  # what the user's downstream routine accepts


def voice(seed):
    """A made-up person's voice: random directions, so any two people are nearly orthogonal."""
    rng = random.Random(seed)
    return {m: [rng.gauss(0, 1) for _ in range(n)] for m, n in meet.VOICE_DIMS.items()}


def blend(x, y, share):
    """`share` of y in x."""
    return {m: [(1 - share) * p + share * q for p, q in zip(x[m], y[m])] for m in x}


def emb(v, noise=0.3, seed=0):
    rng = random.Random(seed)
    return meet.clean_embedding({m: [x + rng.gauss(0, noise) for x in v[m]] for m in v})


def piece(v, start, speaker="S1", length=4.0, noise=0.3):
    return dict(emb(v, noise, start), speaker=speaker, start=float(start), end=start + length)


def pieces(v, n=5, speaker="S1", at=0):
    return [piece(v, at + 5 * i, speaker) for i in range(n)]


def person(name, *voices):
    return {"name": name, "samples": [dict(emb(v, 0.1, 99), id="x", at="2026-12-01T10:00:00+00:00",
                                           recording="old", seconds=20.0) for v in voices]}


def spans_of(ps):
    return [{k: p[k] for k in ("speaker", "start", "end")} for p in ps]


def analysis_of(ps):
    return {"seconds": 100.0, "segments": spans_of(ps), "pieces": ps}


ARTHUR, ALINE, BRUNO = voice("arthur"), voice("aline"), voice("bruno")


class IdentifyTests(unittest.TestCase):
    people = [person("Arthur", ARTHUR), person("Aline", ALINE)]

    def test_known_voices_get_their_names_and_a_stranger_none(self):
        ps = pieces(ARTHUR) + pieces(ALINE, speaker="S2", at=100) + pieces(BRUNO, speaker="S3", at=200)
        self.assertEqual(meet.identify(ps, self.people, []), {"S1": "Arthur", "S2": "Aline"})
        self.assertEqual(meet.identify(ps, [], []), {})
        self.assertEqual(meet.identify([], self.people, []), {})
        self.assertEqual(meet.identify(ps, [{"name": "Empty", "samples": []}], []), {})

    def test_best_sample_counts(self):
        both = [person("Arthur", BRUNO, ARTHUR)]
        self.assertEqual(meet.identify(pieces(ARTHUR), both, []), {"S1": "Arthur"})

    def test_two_people_close_to_one_voice(self):
        close = [person("Arthur", blend(ARTHUR, ALINE, 0.02)), person("Twin", blend(ARTHUR, BRUNO, 0.02))]
        self.assertEqual(meet.identify(pieces(ARTHUR), close[:1], []), {"S1": "Arthur"})
        self.assertEqual(meet.identify(pieces(ARTHUR), close, []), {})

    def test_models_disagree(self):
        mixed = {"a": ARTHUR["a"], "b": ALINE["b"]}
        self.assertEqual(meet.identify(pieces(mixed), self.people, []), {})
        # Only one person known: b must recognize them too.
        self.assertEqual(meet.identify(pieces(mixed), self.people[:1], []), {})

    def test_too_little_speech(self):
        self.assertEqual(meet.identify(pieces(ARTHUR, 2), self.people, []), {})  # 2 pieces
        short = [piece(ARTHUR, 5 * i, length=2.0) for i in range(4)]             # 8 s
        self.assertEqual(meet.identify(short, self.people, []), {})
        long = [piece(ARTHUR, 10 * i, length=8.0) for i in range(2)]             # 16 s in 2 pieces
        self.assertEqual(meet.identify(long, self.people, []), {})

    def test_voice_with_mixed_pieces(self):
        mix = pieces(ARTHUR, 6) + pieces(ALINE, 4, at=100)
        self.assertEqual(meet.identify(mix, self.people, []), {})
        # The same with only Arthur known: the stranger's pieces are closest to him, but not close.
        mix = pieces(ARTHUR, 6) + pieces(BRUNO, 4, at=100)
        whole = meet.mean_voice(mix)
        self.assertGreater(meet.dot(whole["a"], self.people[0]["samples"][0]["a"]), meet.VOICE_MIN_A)
        self.assertEqual(meet.identify(mix, self.people[:1], []), {})

    def test_rejected_voice_is_matched_by_sound(self):
        lookalike = blend(ARTHUR, BRUNO, 0.45)  # ~0.77 similar: more than any two real people measured
        self.assertEqual(meet.identify(pieces(lookalike), self.people, []), {"S1": "Arthur"})
        rejects = [dict(meet.mean_voice(pieces(lookalike)), name="arthur")]
        ps = pieces(lookalike, speaker="S7", at=300) + pieces(ARTHUR, speaker="S1", at=400)
        self.assertEqual(meet.identify(ps, self.people, rejects), {"S1": "Arthur"})  # the real one keeps his name
        self.assertEqual(meet.identify(pieces(ALINE), self.people, rejects), {"S1": "Aline"})

    def test_consistent_pieces(self):
        self.assertEqual(len(meet.consistent_pieces(pieces(ARTHUR, 6))), 6)
        self.assertEqual(len(meet.consistent_pieces(pieces(ARTHUR, 6) + pieces(ALINE, 1, at=90))), 6)
        self.assertEqual(meet.consistent_pieces(pieces(ARTHUR, 6) + pieces(ALINE, 6, at=90)), [])
        self.assertEqual(meet.consistent_pieces(pieces(ARTHUR, 2)), [])
        self.assertEqual(meet.consistent_pieces([]), [])


class CleanAnalysisTests(unittest.TestCase):
    def test_malformed_vectors_are_left_out(self):
        good = piece(ARTHUR, 0)
        bad = [dict(good, a=good["a"][:-1]), dict(good, a=[float("nan")] + good["a"][1:]),
               dict(good, b=[float("inf")] + good["b"][1:]), dict(good, a=[0.0] * 256), dict(good, b=None),
               dict(good, a=["1"] + good["a"][1:]), dict(good, a=[True] + good["a"][1:]),
               dict(good, a=[10 ** 400] + good["a"][1:]), {k: v for k, v in good.items() if k != "b"}]
        out = meet.clean_analysis({"segments": [], "pieces": bad + [good]})
        self.assertEqual(len(out["pieces"]), 1)
        self.assertAlmostEqual(meet.dot(out["pieces"][0]["a"], out["pieces"][0]["a"]), 1, places=4)

    def test_malformed_shape_refuses_everything(self):
        for bad in (None, [], {}, {"segments": []}, {"segments": {}, "pieces": []},
                    {"segments": [{"speaker": "S1", "start": 0}], "pieces": []},
                    {"segments": [{"speaker": 1, "start": 0, "end": 1}], "pieces": []},
                    {"segments": [{"speaker": "S1", "start": float("nan"), "end": 1}], "pieces": []},
                    {"segments": [], "pieces": ["x"]}):
            with self.assertRaises(ValueError):
                meet.clean_analysis(bad)


class LabelTests(unittest.TestCase):
    people = [person("Arthur", ARTHUR), person("Aline", ALINE)]
    names = {"S1": "Arthur", "S2": "Aline"}

    def label(self, spans, start=10.0, end=20.0, ps=(), offset=0.0, names=None):
        analysis = {"segments": [{"speaker": s, "start": a, "end": b} for s, a, b in spans], "pieces": list(ps)}
        out = meet.label_segments([seg("oi", start, end, "Them")], analysis, names or self.names, offset, self.people)
        return out[0].get("name")

    def test_coverage(self):
        self.assertEqual(self.label([("S1", 10, 20)]), "Arthur")
        self.assertEqual(self.label([("S1", 9, 16.1)]), "Arthur")
        self.assertIsNone(self.label([("S1", 10, 15.5)]))
        self.assertIsNone(self.label([("S1", 10, 13), ("S1", 10, 13), ("S1", 11, 13)]))  # not counted twice
        self.assertIsNone(self.label([]))
        self.assertIsNone(self.label([("S1", 10, 20)], end=10.0))

    def test_segment_spanning_two_speakers(self):
        self.assertIsNone(self.label([("S1", 10, 18), ("S2", 18, 20)]))
        self.assertIsNone(self.label([("S1", 10, 20), ("S9", 12, 14)]))  # a stranger talking over
        self.assertIsNone(self.label([("S1", 10, 20), ("S8", 12, 13), ("S9", 14, 15)]))  # others add up
        self.assertEqual(self.label([("S1", 10, 19), ("S2", 19, 20)]), "Arthur")

    def test_one_person_split_in_two_voices(self):
        names = {"S1": "Arthur", "S4": "Arthur"}
        self.assertEqual(self.label([("S1", 10, 15), ("S4", 15, 20)], names=names), "Arthur")

    def test_contradicting_piece(self):
        self.assertEqual(self.label([("S1", 10, 20)], ps=[piece(ARTHUR, 12)]), "Arthur")
        self.assertIsNone(self.label([("S1", 10, 20)], ps=[piece(ARTHUR, 11), piece(ALINE, 15)]))
        self.assertIsNone(self.label([("S1", 10, 20)], ps=[piece(BRUNO, 12)]))
        self.assertEqual(self.label([("S1", 10, 20)], ps=[piece(ALINE, 30)]), "Arthur")  # elsewhere

    def test_offset(self):
        self.assertEqual(self.label([("S1", 10, 20)], start=12.5, end=22.5, offset=2.5), "Arthur")
        self.assertIsNone(self.label([("S1", 10, 20)], start=17.0, end=27.0))

    def test_segment_without_length(self):
        for end in (10.0, 9.0):
            self.assertIsNone(self.label([("S1", 5, 20)], start=10.0, end=end))

    def test_contradiction_ignores_a_person_rejected_for_the_voice(self):
        ps = pieces(ALINE, 5, "S1", at=10)
        people = [person("Arthur", ALINE), person("Aline", ALINE)]  # one voice saved under two names
        analysis = dict(analysis_of(ps), rejects=[dict(meet.mean_voice(ps), name="Arthur")])
        names = meet.identify(ps, people, analysis["rejects"])
        self.assertEqual(names, {"S1": "Aline"})
        out = meet.label_segments([seg("oi", 10, 14, "Them")], analysis, names, 0, people)
        self.assertEqual(out[0].get("name"), "Aline")

    def test_input_is_not_changed(self):
        segs = [seg("oi", 0, 1, "Them")]
        meet.label_segments(segs, {"segments": [{"speaker": "S1", "start": 0, "end": 1}], "pieces": []},
                            self.names, 0, self.people)
        self.assertNotIn("name", segs[0])


class VoiceMarkdownTests(unittest.TestCase):
    def test_different_people_are_not_joined(self):
        def them(text, start, name=None):
            return dict(seg(text, start, start + 1, "Them"), **({"name": name} if name else {}))
        body = meet.build_body([them("a", 0, "Arthur"), them("b", 1, "Arthur"), them("c", 2, "Aline"), them("d", 3),
                                them("e", 4), seg("f", 5, 6)])
        lines = [l for l in body.splitlines() if l and not l.startswith("**[")]
        self.assertEqual(lines, ["**Them:** [Arthur] a b", "**Them:** [Aline] c", "**Them:** d e", "**Me:** f"])
        self.assertTrue(all(LINE.match(l) for l in lines))

    def test_speakers_only_when_someone_was_named(self):
        when = dt.datetime(2026, 12, 1, 10, 0)
        info = {"initiative": "x", "name": "X"}
        segs = [dict(seg("b", 5, 6, "Them"), name="Aline"), dict(seg("a", 0, 1, "Them"), name='Ar"thur')]
        self.assertIn('\nspeakers: ["Ar\\"thur", "Aline"]\n', meet.render_markdown(info, when, when, segs, []))
        self.assertNotIn("speakers", meet.render_markdown(info, when, when, [seg("a", speaker="Them")], []))

    def test_clean_name(self):
        for raw, want in (("  Arthur   Silva ", "Arthur Silva"), ("[Ar]thur #1^|*_<>\\", "Arthur 1"),
                          ("Ana\nMaria", "Ana Maria"), ("Jose\u0301", "José"), ("A\u202eb\x00", "Ab"),
                          ("**", ""), (None, ""), ("x" * 80, "x" * 60), ("x" * 59 + " y", "x" * 59)):
            self.assertEqual(meet.clean_name(raw), want)


FAKE_HELPER = """#!/bin/sh
# Stands in for bin/meet-voices: logs its arguments, then does what mode.sh says.
here=$(dirname "$0")
echo "$@" >> "$here/calls"
. "$here/mode.sh"
"""
FAKE_WHISPER = """#!/bin/sh
while [ $# -gt 0 ]; do [ "$1" = -of ] && out=$2; shift; done
cp "$(dirname "$0")/$(basename "$out").json" "$out.json"
"""


class VoicesCase(unittest.TestCase):
    """A copy of `meet` with its own HOME, a fake helper, a fake whisper and a fake osascript."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin, self.home = self.tmp / "repo" / "bin", self.tmp / "home"
        self.bin.mkdir(parents=True)
        self.cli = self.tmp / "repo" / "meet"
        shutil.copy(MEET, self.cli)
        self.data = self.home / "Library" / "Application Support" / "meet"
        self.models = self.data / "models" / "voices"
        self.models.mkdir(parents=True)
        self.inbox = self.tmp / "inbox"
        for name, text in (("meet-voices", FAKE_HELPER), ("whisper-cli", FAKE_WHISPER),
                           ("osascript", "#!/bin/sh\nexit 0\n")):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "MEET_INBOX": str(self.inbox),
                    "MEET_WHISPER": str(self.bin / "whisper-cli"), "MEET_MODEL": str(self.cli),
                    "MEET_VAD_MODEL": str(self.cli), "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        # The same module, in process, on the same directories.
        self.m = load_meet()
        self.m.ROOT, self.m.VOICES_BIN, self.m.VOICES_MODELS = self.cli.parent, self.bin / "meet-voices", self.models
        self.m.DATA, self.m.RECORDINGS = self.data, self.data / "recordings"
        self.m.CURRENT, self.m.HISTORY, self.m.TAGS = (self.data / f"{n}.json" for n in ("current", "history", "tags"))
        self.m.VOICES, self.m.VOICES_LOCK = self.data / "voices.json", self.data / "voices.lock"
        self.m.LOG = self.home / "Library" / "Logs" / "meet" / "meet.log"
        self.m.CONFIG_FILE = self.home / ".config" / "meet" / "config"
        self.m.FIXES_FILE = self.m.CONFIG_FILE.with_name("fixes")
        self.m.notify = lambda *a: None
        patch = unittest.mock.patch.dict(os.environ, self.env)
        patch.start()
        self.addCleanup(patch.stop)
        self.helper_says(analysis_of([]))

    def helper(self, script):
        (self.bin / "mode.sh").write_text(script)

    def helper_says(self, obj):
        (self.bin / "out.json").write_text(json.dumps(obj))
        self.helper('echo "Core ML timings: 12 ms" >&2; cat "$here/out.json"')  # chatty even on success

    def calls(self):
        path = self.bin / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def recording(self, rec_id="2026-12-01_100000_x", status="recording", current=True, **info):
        rec = self.m.ensure_private_dir(self.m.RECORDINGS / rec_id)
        for track in ("mic", "system"):
            (rec / f"{track}.wav").write_bytes(pcm_wav(b"\x10\x00" * 16000 * 60))
        self.m.write_json(rec / "info.json", dict(
            {"id": rec_id, "initiative": "x", "name": "X", "status": status,
             "started_at": "2026-12-01T10:00:00+00:00"}, **info))
        self.m.write_json(rec / "capture.json", {
            "started_at": "2026-12-01T10:00:00+00:00", "ended_at": "2026-12-01T10:01:00+00:00",
            "tracks": {"mic": {"offset_sec": 0.0}, "system": {"offset_sec": 2.0}}})
        if current:
            self.m.write_json(self.m.CURRENT, {"id": rec_id, "dir": str(rec), "pid": os.getpid(), "initiative": "x",
                                               "started_at": "2026-12-01T10:00:00+00:00"})
        return rec

    def whisper_says(self, them, me=()):
        for track, lines in (("system", them), ("mic", me)):
            (self.bin / f"{track}.json").write_text(json.dumps({"result": {"language": "en"}, "transcription": [
                {"text": t, "offsets": {"from": int(a * 1000), "to": int(b * 1000)}} for t, a, b in lines]}))

    def run_cli(self, *args, code=0):
        p = subprocess.run(["/usr/bin/python3", str(self.cli), *args], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(p.returncode, code, p.stderr)
        return p

    def run_json(self, *args):
        return json.loads(self.run_cli(*args, "--json").stdout)

    def people(self):
        return {p["name"]: p["samples"] for p in self.m.load_people()[0]}

    def set_people(self, *people):
        self.m.write_json(self.m.VOICES, {"version": 1, "people": list(people)}, indent=None)

    def mode(self, path):
        return stat.S_IMODE(path.stat().st_mode)


class VoicesCliTests(VoicesCase):
    def test_scan_enroll_recognize_list_forget(self):
        rec = self.recording()
        self.helper_says(analysis_of(pieces(ARTHUR, 5) + pieces(ALINE, 2, "S2", at=100)))
        scan = self.run_json("voices", "scan")
        self.assertIn("--last 600", self.calls()[0])
        self.assertEqual({k: scan[k] for k in ("available", "recording", "final")},
                         {"available": True, "recording": rec.name, "final": False})
        self.assertEqual([(v["id"], v["name"], v["state"], v["seconds"], v["last_end"]) for v in scan["voices"]],
                         [("S1", None, "new", 20.0, 24.0), ("S2", None, "listening", 8.0, 109.0)])
        self.assertEqual(scan["voices"][0]["clip"], {"file": str(rec / "system.wav"), "start": 20.0, "end": 24.0})

        token = scan["token"]
        self.assertIn("Not enough", self.run_cli("voices", "name", "S2", f"--token={token}", "--name=Aline", code=1).stderr)
        self.run_cli("voices", "name", "S9", f"--token={token}", "--name=Aline", code=1)
        self.run_cli("voices", "name", "S1", f"--token={token}", "--name=[]", code=1)
        self.assertEqual(self.people(), {})
        self.assertEqual(self.run_json("voices", "name", "S1", f"--token={token}", "--name= Arthur ",
                                       f"--recording={rec.name}"), {"name": "Arthur", "samples": 1})
        self.assertEqual(self.run_json("voices", "name", "S1", f"--token={token}", "--name=aRTHUR"),
                         {"name": "Arthur", "samples": 2})
        sample = self.people()["Arthur"][0]
        self.assertEqual((sample["recording"], sample["seconds"]), (rec.name, 20.0))
        self.assertEqual(self.mode(self.m.VOICES), 0o600)
        self.assertEqual(self.mode(self.m.VOICES_LOCK), 0o600)
        self.assertEqual(self.mode(rec / "voices.json"), 0o600)

        scan = self.run_json("voices", "scan", rec.name, "--last", "30")
        self.assertIn("--last 30", self.calls()[1])
        self.assertEqual([(v["name"], v["state"]) for v in scan["voices"]], [("Arthur", "recognized"), (None, "listening")])
        listed = self.run_json("voices")
        self.assertEqual([(p["name"], p["samples"]) for p in listed["people"]], [("Arthur", 2)])
        self.assertEqual(self.run_json("status")["voices"], {"available": True, "people": ["Arthur"]})
        for args in (("voices",), ("voices", "scan")):
            self.assertIn("Arthur", self.run_cli(*args).stdout)
        self.assertEqual(json.loads(self.run_cli("voices", "forget", "--json", "--", "arthur").stdout), {"name": "Arthur"})
        self.run_cli("voices", "forget", "--", "arthur", code=1)
        self.assertEqual(self.run_json("status")["voices"]["people"], [])
        self.assertNotIn("Arthur", self.m.LOG.read_text() if self.m.LOG.exists() else "")

    def test_newest_samples_are_kept(self):
        self.recording()
        old = person("Arthur", *[ARTHUR] * 10)
        for i, s in enumerate(old["samples"]):
            s["id"] = str(i)
        self.set_people(old)
        self.helper_says(analysis_of(pieces(ARTHUR)))
        token = self.run_json("voices", "scan")["token"]
        self.run_cli("voices", "name", "S1", "--token", token, "--name", "Arthur")
        ids = [s["id"] for s in self.people()["Arthur"]]
        self.assertEqual((len(ids), ids[0]), (10, "1"))

    def test_old_token(self):
        rec = self.recording()
        self.helper_says(analysis_of(pieces(ARTHUR)))
        first = self.run_json("voices", "scan")["token"]
        self.helper_says(analysis_of(pieces(ALINE)))  # S1 is now someone else
        self.run_cli("voices", "scan")
        # A recent list still means what the user saw on it: S1 = Arthur's voice.
        self.run_cli("voices", "name", "S1", "--token", first, "--name", "Arthur")
        self.assertGreater(meet.dot(self.people()["Arthur"][0]["a"], emb(ARTHUR)["a"]), 0.9)
        for _ in range(2):
            self.run_cli("voices", "scan")
        for cmd in (("name", "S1", "--name", "Aline"), ("reject", "S1")):
            for token in (first, "", "nope"):
                err = self.run_cli("voices", *cmd, "--token", token, code=3).stderr
                self.assertIn("changed", err)
        self.assertEqual(list(self.people()), ["Arthur"])
        self.assertEqual(len(self.m.load_analysis(rec)["previous"]), 2)

    def test_rejection_survives_a_new_analysis_with_other_ids(self):
        rec = self.recording()
        lookalike = blend(ARTHUR, BRUNO, 0.45)  # ~0.77 similar: more than any two real people measured
        self.set_people(person("Arthur", ARTHUR))
        self.helper_says(analysis_of(pieces(lookalike)))
        scan = self.run_json("voices", "scan")
        self.assertEqual(scan["voices"][0]["name"], "Arthur")
        self.assertEqual(self.run_json("voices", "reject", "S1", "--token", scan["token"]), {"name": "Arthur"})
        self.run_cli("voices", "reject", "S1", "--token", scan["token"], code=1)  # no name any more
        self.helper_says(analysis_of(pieces(ARTHUR, speaker="S1") + pieces(lookalike, speaker="S2", at=200)))
        scan = self.run_json("voices", "scan")
        self.assertEqual({v["id"]: (v["name"], v["state"]) for v in scan["voices"]},
                         {"S1": ("Arthur", "recognized"), "S2": (None, "new")})
        self.assertEqual(len(self.people()["Arthur"]), 1)  # a sample from another meeting stays
        # Another recording isn't affected.
        other = self.recording("2026-12-02_100000_y")
        self.helper_says(analysis_of(pieces(lookalike)))
        self.assertEqual(self.run_json("voices", "scan", other.name)["voices"][0]["name"], "Arthur")
        # Naming the rejected voice Arthur after all undoes the rejection.
        self.run_cli("voices", "name", "S2", "--token", scan["token"], "--name", "Arthur", "--recording", rec.name)
        self.assertEqual(self.m.load_analysis(rec)["rejects"], [])

    def test_a_wrong_name_can_be_undone(self):
        self.recording()
        self.helper_says(analysis_of(pieces(BRUNO) + pieces(ALINE, speaker="S2", at=100)))
        token = self.run_json("voices", "scan")["token"]
        for voice_id, name in (("S1", "Arthur"), ("S2", "Aline")):
            self.run_cli("voices", "name", voice_id, "--token", token, "--name", name)
        self.run_cli("voices", "name", "S1", "--token", token, "--name", "Bruno")  # it was Bruno
        self.assertEqual({n: len(s) for n, s in self.people().items()}, {"Aline": 1, "Bruno": 1})
        self.run_cli("voices", "reject", "S1", "--token", token)
        self.assertEqual(list(self.people()), ["Aline"])

    def test_a_wrong_name_from_an_earlier_meeting_can_be_corrected(self):
        self.recording()
        self.set_people(person("Arthur", ARTHUR, ALINE), person("Bruno", BRUNO))  # Aline was saved as Arthur
        self.helper_says(analysis_of(pieces(ALINE)))
        scan = self.run_json("voices", "scan")
        self.assertEqual(scan["voices"][0]["name"], "Arthur")
        self.run_cli("voices", "reject", "S1", "--token", scan["token"])
        self.assertEqual(len(self.people()["Arthur"]), 2)  # not given a new name yet: may be only today
        self.run_cli("voices", "name", "S1", "--token", scan["token"], "--name", "Aline")
        left = self.people()
        self.assertEqual({n: len(s) for n, s in left.items()}, {"Arthur": 1, "Bruno": 1, "Aline": 1})
        self.assertGreater(meet.dot(left["Arthur"][0]["a"], emb(ARTHUR)["a"]), 0.9)  # his own voice stays
        self.recording("2026-12-09_100000_z")
        self.helper_says(analysis_of(pieces(ALINE) + pieces(ARTHUR, speaker="S2", at=100)))
        self.assertEqual({v["id"]: v["name"] for v in self.run_json("voices", "scan")["voices"]},
                         {"S1": "Aline", "S2": "Arthur"})

    def test_a_rejected_person_no_longer_blocks_the_right_one(self):
        self.recording()
        self.set_people(person("Arthur", ALINE), person("Aline", ALINE))
        self.helper_says(analysis_of(pieces(ALINE)))
        scan = self.run_json("voices", "scan")
        self.assertIsNone(scan["voices"][0]["name"])  # a tie
        self.run_cli("voices", "reject", "S1", "--token", scan["token"], code=1)  # whose name?
        self.run_cli("voices", "reject", "S1", "--token", scan["token"], "--name", "Nobody", code=1)
        self.assertEqual(self.run_json("voices", "reject", "S1", "--token", scan["token"], "--name=arthur"),
                         {"name": "Arthur"})
        self.assertEqual(self.run_json("voices", "scan")["voices"][0]["name"], "Aline")

    def test_a_slip_can_be_undone_when_two_people_tie(self):
        self.recording()
        self.set_people(person("Aline", ALINE))
        self.helper_says(analysis_of(pieces(ALINE)))
        token = self.run_json("voices", "scan")["token"]
        self.run_cli("voices", "name", "S1", "--token", token, "--name", "Bruno")
        self.assertIsNone(self.run_json("voices", "scan")["voices"][0]["name"])
        self.assertEqual(self.run_json("voices", "reject", "S1", "--token", token), {"name": "Bruno"})
        self.assertEqual(list(self.people()), ["Aline"])
        self.assertEqual(self.run_json("voices", "scan")["voices"][0]["name"], "Aline")

    def test_helper_time_limit(self):
        self.assertEqual([meet.voices_limit(s) for s in (0, 100, 2160, 6000, 10800)], [60, 63, 125, 240, 240])
        self.recording()  # 60 s of audio
        self.run_cli("voices", "scan")
        self.run_cli("voices", "scan", "--last", "1")
        self.assertIn("--timeout 62", self.calls()[0])
        self.assertIn("--timeout 61", self.calls()[1])

    def test_damaged_people_file(self):
        self.recording()
        self.helper_says(analysis_of(pieces(ARTHUR)))
        good, bad = person("Aline", ALINE), person("Bruno", BRUNO)
        bad["samples"][0]["a"] = [1.0]
        for i, (text, left) in enumerate((("{oops", []), ("[]", []), ('{"version": 1}', []),
                                          (json.dumps({"version": 1, "people": [good, bad, 3]}), ["Aline", "Bruno"]))):
            self.m.VOICES.write_text(text)
            self.assertEqual(self.run_json("status")["voices"]["people"], left)
            self.assertIn("damaged", self.run_cli("voices").stderr)
            token = self.run_json("voices", "scan")["token"]
            self.assertEqual(self.m.VOICES.read_text(), text)  # reading never changes it
            self.run_cli("voices", "name", "S1", "--token", token, "--name", "Arthur")
            self.assertEqual(sorted(self.people()), sorted(left + ["Arthur"]))
            kept = list(self.data.glob("voices.damaged-*"))
            self.assertEqual(len(kept), i + 1)
            self.assertIn(text, [k.read_text() for k in kept])
            self.assertEqual({self.mode(k) for k in kept}, {0o600})

    def test_file_from_a_newer_version_is_left_alone(self):
        self.recording()
        self.helper_says(analysis_of(pieces(ARTHUR)))
        token = self.run_json("voices", "scan")["token"]
        self.m.VOICES.write_text('{"version": 2, "people": {}}')
        self.run_cli("voices", "name", "S1", "--token", token, "--name", "Arthur", code=1)
        self.assertEqual(self.m.VOICES.read_text(), '{"version": 2, "people": {}}')
        self.assertEqual(self.run_json("status")["voices"]["people"], [])

    def test_concurrent_names(self):
        self.recording()
        self.helper_says(analysis_of(pieces(ARTHUR)))
        token = self.run_json("voices", "scan")["token"]
        # The same voice under several names would move the sample, so others come from other recordings.
        recs = []
        for i in range(8):
            rec = self.recording(f"2026-12-03_10000{i}_z")
            self.m.save_analysis(rec, self.m.clean_analysis(analysis_of(pieces(voice(i)))), final=False)
            recs.append((rec.name, self.m.load_analysis(rec)["token"]))
        procs = [subprocess.Popen(["/usr/bin/python3", str(self.cli), "voices", "name", "S1", "--token", token,
                                   "--name", name, "--recording", rec], stdout=subprocess.DEVNULL)
                 for i, (rec, token) in enumerate(recs) for name in (f"P{i}", f"P{i}")]
        self.assertEqual([p.wait() for p in procs], [0] * 16)
        self.assertEqual({n: len(s) for n, s in self.people().items()}, {f"P{i}": 2 for i in range(8)})

    def test_recording_ids_are_checked(self):
        self.recording()
        for bad in ("../../x", "..", "/etc", ""):
            self.assertIn("Invalid", self.run_cli("voices", "scan", bad, "--json", code=1).stderr)
            for cmd in (("name", "S1", "--name", "A"), ("reject", "S1")):
                self.assertIn("Invalid", self.run_cli("voices", *cmd, "--token", "t", "--recording", bad, code=1).stderr)
        self.assertFalse(self.run_json("voices", "scan", "missing")["available"])
        self.assertFalse((self.m.RECORDINGS / "missing").exists())
        self.run_cli("voices", "reject", "S1", "--token", "t", "--recording", "missing", code=1)
        self.assertEqual(self.calls(), [])

    def test_not_available(self):
        self.assertEqual(self.run_json("voices", "scan"), {"available": False, "reason": "Not recording."})
        self.recording()
        self.helper("echo boom >&2; exit 4")
        self.assertIn("boom", self.run_json("voices", "scan")["reason"])
        self.helper("echo garbage")
        self.assertIn("unusable", self.run_json("voices", "scan")["reason"])
        self.models.rmdir()
        self.assertFalse(self.run_json("voices", "scan")["available"])
        self.assertEqual(self.run_json("status")["voices"], {"available": False, "people": []})
        self.models.mkdir()
        (self.bin / "meet-voices").unlink()
        self.assertFalse(self.run_json("voices", "scan")["available"])

    def test_nothing_recorded_yet(self):
        rec = self.recording()
        (rec / "system.wav").unlink()
        self.assertEqual(self.run_json("voices", "scan"), {"available": True, "token": "", "recording": rec.name,
                                                          "final": False, "voices": []})


class CancelTests(VoicesCase):
    def recorder(self):
        """A process whose command line is this copy's recorder; reaped as soon as it ends."""
        (self.bin / "meet-capture").symlink_to("/bin/sleep")
        proc = subprocess.Popen([str(self.bin / "meet-capture"), "60"], start_new_session=True)
        threading.Thread(target=proc.wait, daemon=True).start()
        self.addCleanup(proc.kill)
        return proc

    def running(self, pid):
        rec = self.recording()
        cur = self.m.read_json(self.m.CURRENT)
        self.m.write_json(self.m.CURRENT, dict(cur, pid=pid))
        return rec

    def assert_gone(self, rec):
        self.assertFalse(rec.exists())
        self.assertFalse(self.m.CURRENT.exists())
        self.assertFalse(self.inbox.exists() and list(self.inbox.iterdir()))
        self.assertFalse(self.m.HISTORY.exists())
        status = self.run_json("status")
        self.assertIsNone(status["recording"])
        self.assertEqual(status["jobs"], [])

    def test_stops_the_recorder_and_deletes_everything(self):
        proc = self.recorder()
        rec = self.running(proc.pid)
        other = self.recording("2026-12-01_090000_y", status="failed", current=False)
        self.run_cli("cancel", "--yes", "--", rec.name)
        self.assertIsNotNone(proc.wait(5))
        self.assert_gone_except(rec, other)

    def assert_gone_except(self, rec, other):
        self.assertFalse(rec.exists())
        self.assertTrue((other / "system.wav").exists())
        self.assertFalse(self.m.CURRENT.exists())

    def test_needs_yes_without_a_terminal(self):
        rec = self.recording()
        self.assertIn("--yes", self.run_cli("cancel", code=1).stderr)
        self.assertTrue((rec / "system.wav").exists())
        self.assertTrue(self.m.CURRENT.exists())

    def test_another_recording_id_deletes_nothing(self):
        rec = self.recording()
        for other in ("2026-12-01_090000_y", ""):
            self.run_cli("cancel", "--yes", other, code=1)
        self.assertTrue((rec / "system.wav").exists())
        self.assertTrue(self.m.CURRENT.exists())

    def test_crashed_recording(self):
        proc = subprocess.Popen(["/usr/bin/true"])
        proc.wait()
        rec = self.running(proc.pid)
        self.run_cli("cancel", "--yes")
        self.assert_gone(rec)

    def test_nothing_running(self):
        self.recording(current=False, status="failed")
        self.assertIn("Not recording", self.run_cli("cancel", "--yes", code=1).stderr)
        self.assertEqual(len(self.m.recording_dirs()), 1)

    def test_never_deletes_outside_recordings(self):
        outside = self.tmp / "precious"
        outside.mkdir()
        proc = subprocess.Popen(["/usr/bin/true"])
        proc.wait()
        self.m.write_json(self.m.CURRENT, {"id": "x", "dir": str(outside), "pid": proc.pid, "initiative": "x",
                                           "started_at": "2026-12-01T10:00:00+00:00"})
        self.run_cli("cancel", "--yes", code=1)
        self.assertTrue(outside.exists())

    def test_during_a_voice_scan(self):
        rec = self.running(self.recorder().pid)
        self.helper(f'touch "$here/started"; sleep 1.5; cat "$here/out.json"')
        scan = subprocess.Popen(["/usr/bin/python3", str(self.cli), "voices", "scan", "--json"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(100):
            if (self.bin / "started").exists():
                break
            threading.Event().wait(0.05)
        self.run_cli("cancel", "--yes")
        err = scan.communicate(timeout=20)[1]
        self.assertNotIn("Traceback", err)
        self.assert_gone(rec)


class VoicesProcessTests(VoicesCase):
    """`process()` end to end. Text times are wav time; the system track starts 2 s late."""

    def setUp(self):
        super().setUp()
        self.whisper_says([("hello there my friends", 0, 14), ("and this is Aline speaking", 14, 28),
                           ("both of us at once", 30, 40), ("who could this one be", 50, 58)],
                          [("good morning to all", 42, 44)])
        self.stopped = dict(status="stopped", current=False, stopped_at="2026-12-01T10:01:00+00:00")
        self.analysis = analysis_of(pieces(ARTHUR, 3) + pieces(ALINE, 3, "S2", at=14)
                                    + pieces(BRUNO, 3, "S3", at=45))
        self.analysis["segments"] = [{"speaker": s, "start": a, "end": b} for s, a, b in (
            ("S1", 0, 14), ("S2", 14, 28), ("S1", 30, 35), ("S2", 35, 40), ("S3", 45, 59))]
        self.helper_says(self.analysis)

    def transcript(self, rec):
        path = self.m.process(rec)
        self.assertIsNotNone(path, self.m.LOG.read_text())
        return path.read_text(encoding="utf-8")

    def baseline(self):
        """Today's transcript: the feature isn't installed."""
        (self.bin / "meet-voices").rename(self.bin / "off")
        text = self.transcript(self.recording("2026-12-01_090000_x", **self.stopped))
        (self.bin / "off").rename(self.bin / "meet-voices")
        self.assertEqual(self.calls(), [])
        return text

    def test_names_in_the_transcript(self):
        self.set_people(person("Arthur", ARTHUR), person("Aline", ALINE))
        rec = self.recording(**self.stopped)
        text = self.transcript(rec)
        self.assertIn('\nspeakers: ["Arthur", "Aline"]\n', text)
        lines = [l for l in text.splitlines() if l.startswith("**") and not l.startswith("**[")]
        self.assertEqual(lines, ["**Them:** [Arthur] hello there my friends",
                                 "**Them:** [Aline] and this is Aline speaking", "**Them:** both of us at once",
                                 "**Me:** good morning to all", "**Them:** who could this one be"])
        self.assertTrue(all(LINE.match(l) for l in lines))
        self.assertFalse(rec.exists())
        self.assertNotIn("--last", self.calls()[0])
        self.assertNotIn("Arthur", self.m.LOG.read_text())
        self.assertNotIn("Core ML", self.m.LOG.read_text())
        # Nobody known: the same text as without the feature.
        self.m.VOICES.unlink()
        self.assertEqual(self.transcript(self.recording(**self.stopped)), self.baseline_without_calls())

    def baseline_without_calls(self):
        (self.bin / "calls").unlink()
        return self.baseline()

    def test_failures_leave_the_transcript_as_today(self):
        plain = self.baseline()
        self.set_people(person("Arthur", ARTHUR), person("Aline", ALINE))
        nan = json.dumps(self.analysis).replace('"start": 0', '"start": NaN')
        (self.bin / "nan.json").write_text(nan)
        self.m.VOICE_TIMEOUT, self.m.VOICE_TIMEOUT_RATE = 1, 0
        for mode in ("exit 1", "kill -SEGV $$", "echo '{\"segments\": ['", "echo '[]'", "true", "sleep 20",
                     'cat "$here/nan.json"', "head -c 100000 /dev/urandom", "python3 -c 'print(\"[\" * 200000)'"):
            self.helper(mode)
            with self.subTest(mode):
                self.assertEqual(self.transcript(self.recording(**self.stopped)), plain)
        self.models.rmdir()
        self.assertEqual(self.transcript(self.recording(**self.stopped)), plain)
        self.models.mkdir()
        self.helper_says(self.analysis)
        self.m.VOICES.write_text("{oops")
        self.assertEqual(self.transcript(self.recording(**self.stopped)), plain)
        self.assertEqual(self.m.VOICES.read_text(), "{oops")
        for broken in ("identify", "label_segments", "load_people", "load_analysis"):
            with self.subTest(broken), unittest.mock.patch.object(self.m, broken, side_effect=RuntimeError("x")):
                self.assertEqual(self.transcript(self.recording(**self.stopped)), plain)

    def test_name_entered_in_the_tags_step(self):
        now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        rec = self.recording(**dict(self.stopped, stopped_at=now), awaiting_tags=True)
        out = []
        t = threading.Thread(target=lambda: out.append(self.transcript(rec)))
        t.start()
        for _ in range(200):
            scan = self.run_json("voices", "scan", rec.name)
            if scan.get("final"):
                break
            time.sleep(0.05)
        self.assertEqual(self.run_json("voices", "scan", rec.name)["token"], scan["token"])
        self.assertEqual(len(self.calls()), 1)  # the scans reused the worker's analysis
        self.run_cli("voices", "name", "S1", "--token", scan["token"], "--name", "Arthur")
        self.run_cli("tag", rec.name, "--tags", "a")
        t.join(20)
        self.assertIn("**Them:** [Arthur] hello there my friends\n", out[0])
        self.assertIn("**Them:** and this is Aline speaking", out[0])

    def test_scan_during_and_after_the_worker(self):
        worker = dict(self.stopped, status="transcribing")
        rec = self.recording(**worker, worker_pid=os.getpid())
        self.assertEqual(self.run_json("voices", "scan", rec.name)["voices"], [])
        self.assertEqual(self.calls(), [])  # the worker is on it
        live = self.m.save_analysis(rec, self.m.clean_analysis(self.analysis), final=False)
        scan = self.run_json("voices", "scan", rec.name)
        self.assertEqual((scan["token"], scan["final"], len(scan["voices"])), (live["token"], False, 3))
        self.helper("exit 1")
        self.m.analyze_final(rec)  # it failed: nothing better is coming, the list stays usable
        scan = self.run_json("voices", "scan", rec.name)
        self.assertEqual((scan["token"], scan["final"], len(scan["voices"])), (live["token"], True, 3))
        self.helper_says(self.analysis)
        self.m.analyze_final(rec)  # a retry
        final = self.m.load_analysis(rec)
        self.assertEqual((final["final"], final["failed"]), (True, False))
        # A live scan that ends late doesn't replace it.
        late = self.m.save_analysis(rec, self.m.clean_analysis(analysis_of([])), final=False)
        self.assertEqual(late["token"], final["token"])
        self.assertEqual(self.run_json("voices", "scan", rec.name)["token"], final["token"])
        self.run_cli("voices", "name", "S1", "--token", live["token"], "--name", "Arthur", "--recording", rec.name)

    def test_failed_analysis_without_any_scan(self):
        rec = self.recording(**dict(self.stopped, status="transcribing"), worker_pid=os.getpid())
        self.helper("exit 1")
        self.m.analyze_final(rec)
        scan = self.run_json("voices", "scan", rec.name)
        self.assertEqual((scan["final"], scan["voices"]), (True, []))
        self.assertIs(self.m.name_segments(rec, segs := [seg("a", speaker="Them")], 0), segs)

    def test_scan_of_a_kept_recording_is_final(self):
        rec = self.recording(**dict(self.stopped, status="done"))
        first = self.run_json("voices", "scan", rec.name)
        self.assertTrue(first["final"])
        self.assertEqual(self.run_json("voices", "scan", rec.name)["token"], first["token"])
        self.assertEqual(len(self.calls()), 1)

    def test_scan_whose_recording_is_deleted_meanwhile(self):
        rec = self.recording()
        self.helper(f'rm -rf "{rec}"; cat "$here/out.json"')
        self.assertFalse(self.run_json("voices", "scan")["available"])
        self.assertFalse(rec.exists())

    def test_three_hour_meeting_is_fast(self):
        folks = [voice(i) for i in range(12)]
        self.set_people(*[person(f"P{i}", *[v] * 10) for i, v in enumerate(folks)])
        emb_of = [emb(v) for v in folks]
        ps = [dict(emb_of[i // 20 % 8], speaker=f"S{i // 20 % 8}", start=i * 5.0, end=i * 5.0 + 4) for i in range(2000)]
        rec = self.recording(**self.stopped)
        self.m.save_analysis(rec, self.m.clean_analysis(analysis_of(ps)), final=True)
        t0 = time.time()
        out = self.m.name_segments(rec, [seg("x", i * 5.0, i * 5.0 + 4, "Them") for i in range(2000)], 0)
        took = time.time() - t0
        self.assertEqual(sum("name" in s for s in out), 2000)
        self.assertLess(took, 30)
        t0 = time.time()
        self.m.voices_view(rec, self.m.load_analysis(rec), self.m.load_people()[0])
        print(f"\n[3 h meeting, 12 people x 10 samples: names {took:.1f}s, scan of the final {time.time() - t0:.1f}s]")


if __name__ == "__main__":
    unittest.main()
