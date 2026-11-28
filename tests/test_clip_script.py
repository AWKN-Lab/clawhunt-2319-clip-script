"""Tests for S5-IP-020: 30-60s clip script generation prompt.

AC mapping (verbatim from the platform):
- AC1: 5 episodes x 3 clips each, all pass JSON Schema validation.
- AC2: subtitle_lines each <= 16 chars, every line found in the transcript.
- AC3: each episode's 3 clips come from at least 2 different chapters.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from src import clips as clip_mod
from src.clips import generate_clips
from src.guard import ScopeGuard, ScopeNotAuthorizedError, check_duration, desensitize
from src.models import Episode
from src.prompt import PROMPT_VERSION, count_few_shot_examples, load_template, render
from src.validate import validate_output, validate_schema_file

ROOT = Path(__file__).resolve().parents[1]


def all_outputs(episodes):
    return {e.episode_id: generate_clips(e) for e in episodes}


# ---- AC1: 5 episodes, 3 clips each, schema-valid ----

def test_ac1_five_episodes_three_clips_each(episodes):
    assert len(episodes) == 5
    for ep in episodes:
        out = generate_clips(ep)
        assert len(out["clips"]) == 3, ep.episode_id


def test_ac1_all_outputs_pass_schema_validation(episodes):
    assert validate_schema_file() == []
    for ep in episodes:
        out = generate_clips(ep)
        assert validate_output(out, ep) == [], ep.episode_id


def test_ac1_schema_file_limits_match_code():
    schema = json.loads((ROOT / "schema" / "clips.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["prompt_version"]["const"] == "ip.clips.v1"
    assert schema["properties"]["clips"]["minItems"] == 3
    assert schema["properties"]["clips"]["maxItems"] == 3


def test_ac1_prompt_version_is_ip_clips_v1(episodes):
    for ep in episodes:
        out = generate_clips(ep)
        assert out["prompt_version"] == "ip.clips.v1"


# ---- AC2: subtitle lines <= 16 chars and verbatim from transcript ----

def test_ac2_subtitle_lines_max_16_chars(episodes):
    for ep in episodes:
        out = generate_clips(ep)
        for clip in out["clips"]:
            for line in clip["subtitle_lines"]:
                assert len(line) <= 16, (ep.episode_id, line)


def test_ac2_subtitle_lines_found_in_transcript(episodes):
    for ep in episodes:
        out = generate_clips(ep)
        transcript = ep.transcript_text()
        for clip in out["clips"]:
            for line in clip["subtitle_lines"]:
                assert line in transcript, (ep.episode_id, line)


def test_ac2_subtitle_lines_cover_clip_text(episodes):
    # Every segment inside a clip range contributes its text to subtitles.
    for ep in episodes:
        out = generate_clips(ep)
        by_seq = {s.seq: s for s in ep.segments}
        for clip in out["clips"]:
            joined = "".join(clip["subtitle_lines"])
            for seq in range(clip["start_seq"], clip["end_seq"] + 1):
                assert by_seq[seq].text in joined or by_seq[seq].text[:16] in joined


# ---- AC3: 3 clips from at least 2 different chapters ----

def test_ac3_each_episode_at_least_two_chapters(episodes):
    for ep in episodes:
        out = generate_clips(ep)
        by_seq = {s.seq: s for s in ep.segments}
        chapters = set()
        for clip in out["clips"]:
            for seq in range(clip["start_seq"], clip["end_seq"] + 1):
                chapters.add(by_seq[seq].chapter)
        assert len(chapters) >= 2, (ep.episode_id, chapters)


def test_ac3_clips_span_three_chapters_when_possible(episodes):
    # All 5 sample episodes have 3 usable chapters, so all 3 are covered.
    for ep in episodes:
        out = generate_clips(ep)
        by_seq = {s.seq: s for s in ep.segments}
        chapters = {by_seq[s].chapter for clip in out["clips"] for s in range(clip["start_seq"], clip["end_seq"] + 1)}
        assert len(chapters) == 3, (ep.episode_id, chapters)


# ---- Field limits from the task text ----

def test_limits_title_hook_cover_why(episodes):
    for ep in episodes:
        out = generate_clips(ep)
        for clip in out["clips"]:
            assert 1 <= len(clip["title"]) <= 20
            assert 1 <= len(clip["hook"]) <= 18
            assert 1 <= len(clip["cover_text"]) <= 12
            assert 1 <= len(clip["why"]) <= 30


def test_duration_each_clip_30_to_60_seconds(episodes):
    for ep in episodes:
        out = generate_clips(ep)
        for clip in out["clips"]:
            assert 30 <= clip["target_duration_s"] <= 60


def test_duration_equals_sum_of_segment_durations(episodes):
    for ep in episodes:
        out = generate_clips(ep)
        by_seq = {s.seq: s for s in ep.segments}
        for clip in out["clips"]:
            total = sum(by_seq[s].duration_s for s in range(clip["start_seq"], clip["end_seq"] + 1))
            assert clip["target_duration_s"] == total


# ---- Boundaries, sensitive marks, placeholders, scopes ----

def test_boundaries_are_whole_segments_never_mid_sentence(episodes):
    for ep in episodes:
        out = generate_clips(ep)
        seqs = {s.seq for s in ep.segments}
        for clip in out["clips"]:
            assert clip["start_seq"] in seqs and clip["end_seq"] in seqs
            assert clip["start_seq"] <= clip["end_seq"]


def test_no_clip_uses_sensitive_or_placeholder_segments(episodes):
    for ep in episodes:
        out = generate_clips(ep)
        by_seq = {s.seq: s for s in ep.segments}
        for clip in out["clips"]:
            for seq in range(clip["start_seq"], clip["end_seq"] + 1):
                assert not by_seq[seq].sensitive, (ep.episode_id, seq)
                assert not by_seq[seq].placeholder, (ep.episode_id, seq)


def test_scope_guard_refuses_project_without_clips_scope(episode_by_id):
    ep = copy.deepcopy(episode_by_id["ep05"])
    ep.scopes = ["transcript"]
    with pytest.raises(ScopeNotAuthorizedError):
        generate_clips(ep)


def test_duration_guard_refuses_out_of_range():
    with pytest.raises(ValueError):
        check_duration(29)
    with pytest.raises(ValueError):
        check_duration(61)
    assert check_duration(30) == 30
    assert check_duration(60) == 60


def test_desensitize_entry_drops_flagged_segments(episode_by_id):
    ep = desensitize(episode_by_id["ep01"])
    assert all(not s.sensitive and not s.placeholder for s in ep.segments)
    assert len(ep.segments) == 17
    # The original episode is not mutated.
    assert len(episode_by_id["ep01"].segments) == 18


# ---- Prompt template ----

def test_prompt_template_version_and_two_few_shot_examples():
    template = load_template()
    assert PROMPT_VERSION in template
    assert count_few_shot_examples(template) == 2


def test_prompt_renders_with_transcript_chapters_quotes(episode_by_id):
    rendered = render(episode_by_id["ep01"])
    assert "{transcript}" not in rendered
    assert "{chapters}" not in rendered
    assert "{golden_quotes}" not in rendered
    assert "开场白" in rendered
    assert "ip.clips.v1" in rendered


def test_prompt_render_includes_golden_quote_when_present(episode_by_id):
    rendered = render(episode_by_id["ep01"])
    assert episode_by_id["ep01"].golden_quotes[0] in rendered


# ---- Validator catches bad outputs (negative controls) ----

def test_validator_rejects_long_subtitle_line(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    out["clips"][0]["subtitle_lines"] = ["这行字幕一共超过了十六个字肯定不行"]
    assert validate_output(out, ep) != []


def test_validator_rejects_single_chapter_clips(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    out["clips"][1]["start_seq"] = out["clips"][0]["start_seq"]
    out["clips"][1]["end_seq"] = out["clips"][0]["end_seq"]
    out["clips"][1]["target_duration_s"] = out["clips"][0]["target_duration_s"]
    out["clips"][1]["subtitle_lines"] = out["clips"][0]["subtitle_lines"]
    out["clips"][2]["start_seq"] = out["clips"][0]["start_seq"]
    out["clips"][2]["end_seq"] = out["clips"][0]["end_seq"]
    out["clips"][2]["target_duration_s"] = out["clips"][0]["target_duration_s"]
    out["clips"][2]["subtitle_lines"] = out["clips"][0]["subtitle_lines"]
    assert validate_output(out, ep) != []


def test_generation_is_deterministic(episodes):
    first = all_outputs(episodes)
    second = all_outputs(episodes)
    assert first == second
