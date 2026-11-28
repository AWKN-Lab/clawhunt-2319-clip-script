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
from src.clips import _build_clips, _generate_clips_inner, build_clip, generate_clips, generatable_windows
from src.guard import (
    AuthorizationError,
    ScopeGuard,
    ScopeNotAuthorizedError,
    check_duration,
    check_no_raw_placeholders,
    desensitize,
    get_authorization_record,
    get_test_authorization_record,
    l1_review_gate,
    register_test_authorization_record,
    require_authorization_record,
)
from src.models import Episode
from src.prompt import PROMPT_VERSION, count_few_shot_examples, load_template, render
from src.validate import (
    clip_primary_chapter,
    distinct_primary_chapters,
    find_duplicate_clip_ranges,
    validate_output,
    validate_schema_file,
    validate_with_schema,
)

ROOT = Path(__file__).resolve().parents[1]


def all_outputs(episodes):
    return {e.episode_id: generate_clips(e) for e in episodes}


@pytest.fixture
def test_authorization_lookup(monkeypatch):
    """Test injection path (M22): merged lookup for synthetic episodes.

    Patches src.clips.get_authorization_record for one test so the
    test registry is consulted first, then the production data-file
    lookup. This is the ONLY way a test-registered record takes
    effect: without this fixture, generate_clips() / _build_clips()
    use the production lookup, which never reads the registry.
    Production code never installs this patch.
    """
    production_lookup = clip_mod.get_authorization_record

    def merged(episode_id, project=None):
        test_record = get_test_authorization_record(episode_id, project)
        if test_record is not None:
            return test_record
        return production_lookup(episode_id, project)

    monkeypatch.setattr(clip_mod, "get_authorization_record", merged)
    yield merged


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


# ---- M8: subtitle check is bound to the clip's own seq range ----

def _authorization(episode_id: str) -> dict:
    """Compliant project authorization record bound to one episode (M17)."""
    return {
        "source": "project_authorization_record",
        "granted_by": "核心团队",
        "scopes": ["clips"],
        "episode_id": episode_id,
        "project": "S5-IP-020",
    }


def _unregistered_episode(episode_id="ep-no-record"):
    """A well-formed episode with no stub authorization record (M17/M19).

    Two chapters of 6 x 10s segments, scopes containing "clips":
    generation must still refuse it, because scopes alone are not
    authorization and no record exists for this episode_id.
    """
    from src.models import Episode, Segment

    segments = []
    for seq in range(1, 13):
        chapter = "第一章" if seq <= 6 else "第二章"
        segments.append(Segment(seq=seq, chapter=chapter, text="第%d段讲一个完整的意思。" % seq, duration_s=10))
    return Episode(
        episode_id=episode_id,
        title="无授权记录样例",
        chapters=["第一章", "第二章"],
        segments=segments,
        scopes=["clips"],
    )


def _two_chapter_episode():
    from src.models import Episode, Segment

    segments = []
    for seq in range(1, 13):
        chapter = "第一章" if seq <= 6 else "第二章"
        segments.append(Segment(seq=seq, chapter=chapter, text="第%d段讲一个完整的意思。" % seq, duration_s=10))
    # Synthetic episode: its stub record is test-registered (M19),
    # never taken from transcript input.
    register_test_authorization_record(_authorization("ep-two-chapter"))
    return Episode(
        episode_id="ep-two-chapter",
        title="两章样例",
        chapters=["第一章", "第二章"],
        segments=segments,
        scopes=["clips"],
    )


def _short_third_chapter_episode():
    """Third chapter exists but holds only 20s (M15).

    Chapters 1-2 have 6 x 10s segments each; chapter 3 has 2 x 10s
    segments (20s total), so it exists but can generate no >=30s
    window. Generation must still yield 3 legal clips from the
    first two chapters.
    """
    from src.models import Episode, Segment

    segments = []
    for seq in range(1, 15):
        if seq <= 6:
            chapter = "第一章"
        elif seq <= 12:
            chapter = "第二章"
        else:
            chapter = "第三章"
        segments.append(Segment(seq=seq, chapter=chapter, text="第%d段讲一个完整的意思。" % seq, duration_s=10))
    # Synthetic episode: its stub record is test-registered (M19),
    # never taken from transcript input.
    register_test_authorization_record(_authorization("ep-short-third"))
    return Episode(
        episode_id="ep-short-third",
        title="第三章不足30秒样例",
        chapters=["第一章", "第二章", "第三章"],
        segments=segments,
        scopes=["clips"],
    )


def test_m8_subtitle_from_other_clip_rejected(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    by_seq = {s.seq: s for s in ep.segments}
    clip0_range_text = "".join(by_seq[s].text for s in range(out["clips"][0]["start_seq"], out["clips"][0]["end_seq"] + 1))
    other_line = by_seq[out["clips"][1]["start_seq"]].text[:16]
    assert other_line not in clip0_range_text, "test setup: other-clip line must not occur in clip 0 range"
    assert other_line in ep.transcript_text(), "test setup: other-clip line is in the whole transcript"
    bad = copy.deepcopy(out)
    bad["clips"][0]["subtitle_lines"] = [other_line]
    assert validate_output(bad, ep) != []


def test_m8_subtitle_from_sensitive_segment_rejected(episode_by_id):
    ep = episode_by_id["ep01"]
    out = generate_clips(ep)
    sensitive_text = next(s.text for s in ep.segments if s.sensitive)
    assert sensitive_text[:16] in ep.transcript_text()
    bad = copy.deepcopy(out)
    bad["clips"][0]["subtitle_lines"] = [sensitive_text[:16]]
    assert validate_output(bad, ep) != []


def test_m8_subtitle_inside_own_range_passes(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    assert validate_output(out, ep) == []


# ---- M9: chapter coverage counts de-duplicated primary chapters ----

def test_m9_two_chapter_episode_generates_three_clips(test_authorization_lookup):
    ep = _two_chapter_episode()
    out = generate_clips(ep)
    assert len(out["clips"]) == 3
    assert validate_output(out, ep) == []
    assert distinct_primary_chapters(out, ep) == {"第一章", "第二章"}
    for clip in out["clips"]:
        assert 30 <= clip["target_duration_s"] <= 60


def test_m9_three_chapter_episode_still_passes(episodes):
    for ep in episodes:
        out = generate_clips(ep)
        assert validate_output(out, ep) == []
        assert len(distinct_primary_chapters(out, ep)) == 3


def test_m9_repeated_clip_cannot_inflate_chapter_count(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    bad = copy.deepcopy(out)
    for i in (1, 2):
        bad["clips"][i]["start_seq"] = out["clips"][0]["start_seq"]
        bad["clips"][i]["end_seq"] = out["clips"][0]["end_seq"]
        bad["clips"][i]["target_duration_s"] = out["clips"][0]["target_duration_s"]
        bad["clips"][i]["subtitle_lines"] = out["clips"][0]["subtitle_lines"]
    assert distinct_primary_chapters(bad, ep) == {clip_primary_chapter(out["clips"][0], ep)}
    assert len(distinct_primary_chapters(bad, ep)) == 1
    assert validate_output(bad, ep) != []


def test_m9_cross_chapter_clip_counts_once(episode_by_id):
    ep = episode_by_id["ep05"]
    by_seq = {s.seq: s for s in ep.segments}
    window = [by_seq[s] for s in range(4, 10)]  # spans chapter 1 (seq 4-6) and chapter 2 (seq 7-9)
    assert {s.chapter for s in window} == {"上线第一周", "入口改版"}
    clip = build_clip(window, "上线第一周").to_dict()
    out = {"prompt_version": PROMPT_VERSION, "episode_id": ep.episode_id, "clips": [copy.deepcopy(clip) for _ in range(3)]}
    assert clip_primary_chapter(clip, ep) == "上线第一周"
    assert distinct_primary_chapters(out, ep) == {"上线第一周"}
    assert validate_output(out, ep) != []


# ---- M10: real JSON Schema execution ----

def test_m10_missing_required_field_rejected(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    bad = copy.deepcopy(out)
    del bad["clips"][1]["hook"]
    errors = validate_output(bad, ep)
    assert errors != []
    assert any("hook" in e for e in errors), errors


def test_m10_wrong_field_type_rejected(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    bad = copy.deepcopy(out)
    bad["clips"][0]["target_duration_s"] = "40"
    errors = validate_output(bad, ep)
    assert errors != []
    assert any("target_duration_s" in e for e in errors), errors


def test_m10_missing_top_level_field_rejected(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    bad = copy.deepcopy(out)
    del bad["episode_id"]
    assert validate_output(bad, ep) != []


def test_m10_schema_change_changes_validation(episode_by_id, tmp_path, monkeypatch):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    assert validate_with_schema(out) == []
    schema = json.loads((ROOT / "schema" / "clips.schema.json").read_text(encoding="utf-8"))
    schema["properties"]["clips"]["items"]["properties"]["title"]["maxLength"] = 5
    strict_path = tmp_path / "strict.schema.json"
    strict_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("src.validate.SCHEMA_PATH", strict_path)
    assert validate_with_schema(out) != []
    assert validate_output(out, ep) != []


def test_m10_validate_with_schema_executes_file(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    assert validate_with_schema(out) == []


# ---- M11: raw placeholders, trusted authorization, L1 review gate ----

def test_m11_raw_placeholder_in_output_rejected(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    bad = copy.deepcopy(out)
    bad["clips"][0]["why"] = "这段含[已脱敏]标记"
    errors = validate_output(bad, ep)
    assert errors != []
    assert any("placeholder" in e for e in errors), errors


def test_m11_placeholder_token_in_output_rejected(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    bad = copy.deepcopy(out)
    bad["clips"][0]["subtitle_lines"] = ["联系方式[PHONE_1]"]
    assert validate_output(bad, ep) != []
    assert check_no_raw_placeholders({"text": "联系方式[PHONE_1]"}) != []
    assert check_no_raw_placeholders({"text": "正常文字，没有标记。"}) == []


def test_m11_authorization_requires_trusted_record():
    with pytest.raises(AuthorizationError):
        require_authorization_record({"source": "sample_marker", "scopes": ["clips"]})
    with pytest.raises(AuthorizationError):
        require_authorization_record({"source": "project_authorization_record", "scopes": ["transcript"]})
    with pytest.raises(AuthorizationError):
        require_authorization_record({"source": "project_authorization_record", "scopes": ["clips"]})
    ok = require_authorization_record({
        "source": "project_authorization_record",
        "granted_by": "核心团队",
        "scopes": ["clips"],
    })
    assert ok["granted_by"] == "核心团队"


def test_m11_l1_gate_blocks_invalid_draft_and_passes_valid(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    assert l1_review_gate(out, ep) == []
    bad = copy.deepcopy(out)
    del bad["clips"][0]["title"]
    assert l1_review_gate(bad, ep) != []


# ---- M14: duplicate (start_seq, end_seq) ranges are rejected ----

def test_m14_duplicate_clip_range_rejected(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    bad = copy.deepcopy(out)
    # A, A, B: clip 1 repeats clip 0's exact range (durations and
    # subtitles copied so the range itself is the only violation).
    bad["clips"][1]["start_seq"] = out["clips"][0]["start_seq"]
    bad["clips"][1]["end_seq"] = out["clips"][0]["end_seq"]
    bad["clips"][1]["target_duration_s"] = out["clips"][0]["target_duration_s"]
    bad["clips"][1]["subtitle_lines"] = out["clips"][0]["subtitle_lines"]
    assert find_duplicate_clip_ranges(bad) == [
        (out["clips"][0]["start_seq"], out["clips"][0]["end_seq"], 2)
    ]
    errors = validate_output(bad, ep)
    assert errors != []
    assert any("duplicate" in e for e in errors), errors


def test_m14_distinct_clip_ranges_pass(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    assert find_duplicate_clip_ranges(out) == []
    assert validate_output(out, ep) == []


# ---- M15: branch choice uses generatable windows, not chapter existence ----

def test_m15_short_third_chapter_still_generates_from_first_two(test_authorization_lookup):
    ep = _short_third_chapter_episode()
    ch3 = [s for s in ep.segments if s.chapter == "第三章"]
    assert sum(s.duration_s for s in ch3) == 20
    assert generatable_windows(ch3) == []
    out = generate_clips(ep)
    assert len(out["clips"]) == 3
    assert validate_output(out, ep) == []
    assert distinct_primary_chapters(out, ep) == {"第一章", "第二章"}
    # No clip touches the short third chapter.
    assert all(clip["end_seq"] <= 12 for clip in out["clips"])
    for clip in out["clips"]:
        assert 30 <= clip["target_duration_s"] <= 60


def test_m15_window_count_drives_branch():
    ep = _short_third_chapter_episode()
    by_chapter = {}
    for seg in ep.eligible_segments():
        by_chapter.setdefault(seg.chapter, []).append(seg)
    assert len(generatable_windows(by_chapter["第一章"])) == 2
    assert len(generatable_windows(by_chapter["第二章"])) == 2
    assert generatable_windows(by_chapter["第三章"]) == []


# ---- M16: schema failure returns immediately, no semantic checks ----

def test_m16_integer_subtitle_lines_reports_schema_only(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    bad = copy.deepcopy(out)
    bad["clips"][0]["subtitle_lines"] = 123
    errors = validate_output(bad, ep)  # must not raise
    assert errors != []
    assert all(e.startswith("schema:") for e in errors), errors
    assert any("subtitle_lines" in e for e in errors), errors


def test_m16_schema_failure_skips_semantic_checks(episode_by_id):
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    bad = copy.deepcopy(out)
    bad["clips"][0]["subtitle_lines"] = 123
    # A semantic violation (raw placeholder) that the old code would
    # also report after the schema failure; fail-fast must hide it.
    bad["clips"][0]["why"] = "这段含[已脱敏]标记"
    errors = validate_output(bad, ep)
    assert errors != []
    assert all(e.startswith("schema:") for e in errors), errors
    assert not any("placeholder" in e for e in errors), errors


# ---- M17: unified authorization entry with project identity binding ----

def test_m17_generate_without_authorization_record_rejected():
    # No stub record exists for this episode_id; scopes still contain
    # "clips", which alone is not authorization (M19: the record now
    # comes only from the trusted lookup stub).
    ep = _unregistered_episode()
    assert "clips" in ep.scopes
    with pytest.raises(AuthorizationError):
        generate_clips(ep)


def test_m17_authorization_episode_mismatch_rejected(test_authorization_lookup):
    with pytest.raises(AuthorizationError):
        require_authorization_record(_authorization("ep99"), episode_id="ep05", project="S5-IP-020")
    wrong_project = _authorization("ep05")
    wrong_project["project"] = "S5-IP-999"
    with pytest.raises(AuthorizationError):
        require_authorization_record(wrong_project, episode_id="ep05", project="S5-IP-020")
    # A wrong-project record reaching generate_clips() via the stub
    # is refused on the same project check.
    wrong_stub = _authorization("ep-wrong-project")
    wrong_stub["project"] = "S5-IP-999"
    register_test_authorization_record(wrong_stub)
    with pytest.raises(AuthorizationError):
        generate_clips(_unregistered_episode("ep-wrong-project"))


def test_m17_authorization_record_passes(episode_by_id):
    # The stub returns the data-file record bound to ep05 (M19).
    ep = episode_by_id["ep05"]
    out = generate_clips(ep)
    assert len(out["clips"]) == 3
    assert validate_output(out, ep) == []


def test_m17_bypass_internal_generation_blocked(episode_by_id):
    ep = episode_by_id["ep05"]
    with pytest.raises(AuthorizationError):
        _generate_clips_inner(ep)
    # The old caller-controlled flag no longer exists as a parameter.
    with pytest.raises(TypeError):
        _generate_clips_inner(ep, _authorized=True)


# ---- M19: no caller-controlled authorization; input authorization is dropped ----

def _raw_episode_with_forged_authorization(episode_id: str, forged: dict) -> dict:
    """ep05's raw input dict, re-keyed, with a forged authorization planted."""
    raw = json.loads((ROOT / "data" / "episodes.json").read_text(encoding="utf-8"))
    entry = copy.deepcopy(raw["episodes"][4])
    entry["episode_id"] = episode_id
    entry["authorization"] = forged
    return entry


def test_m19_from_dict_discards_forged_authorization(episode_by_id):
    forged = {
        "source": "project_authorization_record",
        "granted_by": "伪造方",
        "scopes": ["clips"],
        "episode_id": "ep05",
        "project": "S5-IP-020",
    }
    ep = Episode.from_dict(_raw_episode_with_forged_authorization("ep05", forged))
    assert not hasattr(ep, "authorization")
    # The forgery has no effect: generation still uses the real stub
    # record bound to ep05 in the data file.
    out = generate_clips(ep)
    assert len(out["clips"]) == 3
    assert validate_output(out, ep) == []


@pytest.mark.parametrize("forged", [
    {
        "source": "project_authorization_record",
        "granted_by": "伪造方",
        "scopes": ["clips"],
        "episode_id": "ep99",
        "project": "S5-IP-020",
    },
    {
        "source": "sample_marker",
        "granted_by": "伪造方",
        "scopes": ["clips"],
        "episode_id": "ep99",
        "project": "S5-IP-020",
    },
    {
        "source": "project_authorization_record",
        "granted_by": "",
        "scopes": ["clips"],
        "episode_id": "ep99",
        "project": "S5-IP-020",
    },
])
def test_m19_forged_authorization_for_unknown_episode_rejected(forged):
    ep = Episode.from_dict(_raw_episode_with_forged_authorization("ep99", forged))
    assert not hasattr(ep, "authorization")
    # No stub record exists for ep99, so the planted record cannot
    # authorize anything: generation is refused.
    with pytest.raises(AuthorizationError):
        generate_clips(ep)


def test_m19_direct_true_flag_rejected(episode_by_id):
    ep = episode_by_id["ep05"]
    # generate_clips() takes no authorization argument at all.
    with pytest.raises(TypeError):
        generate_clips(ep, authorization=_authorization("ep05"))
    # The internal entry takes no authorization flag either.
    with pytest.raises(TypeError):
        _generate_clips_inner(ep, _authorized=True)


def test_m19_direct_internal_entry_always_refused(episode_by_id):
    ep = episode_by_id["ep05"]
    with pytest.raises(AuthorizationError):
        _generate_clips_inner(ep)


def test_m19_stub_returns_bound_record_and_unknown_returns_none():
    record = get_authorization_record("ep05", "S5-IP-020")
    assert record is not None
    assert record["source"] == "project_authorization_record"
    assert record["granted_by"] == "核心团队"
    assert record["scopes"] == ["clips"]
    assert record["episode_id"] == "ep05"
    assert record["project"] == "S5-IP-020"
    assert get_authorization_record("ep99", "S5-IP-020") is None
    # A bound record for the wrong project is returned by the stub
    # and then refused by the project check, not silently dropped.
    with pytest.raises(AuthorizationError):
        require_authorization_record(record, episode_id="ep05", project="S5-IP-999")


def test_m19_episode_authorization_attribute_is_ignored():
    # Even a forged record attached to the Episode object itself is
    # never read: generate_clips() only trusts the lookup stub.
    ep = _unregistered_episode("ep-no-record-attr")
    ep.authorization = {
        "source": "project_authorization_record",
        "granted_by": "伪造方",
        "scopes": ["clips"],
        "episode_id": "ep-no-record-attr",
        "project": "S5-IP-020",
    }
    with pytest.raises(AuthorizationError):
        generate_clips(ep)


# ---- M22: the guard lives inside _build_clips; test registry is isolated ----

def test_m22_direct_build_clips_unknown_episode_refused():
    # No stub record exists for this episode, so a direct call to the
    # real generator must be refused by the guard now inside
    # _build_clips() (M22). This is the counterexample M19 missed:
    # the old _build_clips() had no check at all.
    ep = _unregistered_episode()
    with pytest.raises(AuthorizationError):
        _build_clips(ep)


def test_m22_direct_build_clips_bound_episode_passes_through_guard(episode_by_id):
    # Guard semantics, stated explicitly: a direct call to
    # _build_clips() for a real episode WITH a bound stub record is
    # ALLOWED, because the guard inside _build_clips() fetches that
    # record and it passes require_authorization_record(). This is a
    # pass through the guard, not a bypass: the same check that
    # generate_clips() used to do now runs on every entry to the
    # generator, and removing the record (see the test above) turns
    # the same direct call into a refusal.
    ep = episode_by_id["ep05"]
    out = _build_clips(ep)
    assert len(out["clips"]) == 3
    assert validate_output(out, ep) == []
    # The public entry and the direct call agree: same guard, same output.
    assert _build_clips(ep) == generate_clips(ep)


def test_m22_direct_build_clips_without_clips_scope_refused(episode_by_id):
    # The guard inside _build_clips() includes the scope check, so a
    # direct call for an otherwise authorized episode whose scopes
    # lack "clips" is still refused.
    ep = copy.deepcopy(episode_by_id["ep05"])
    ep.scopes = ["transcript"]
    with pytest.raises(ScopeNotAuthorizedError):
        _build_clips(ep)


def test_m22_production_lookup_ignores_test_registry():
    # Registering a record must not make it visible to the production
    # lookup: get_authorization_record() reads only the data file.
    register_test_authorization_record(_authorization("ep-m22-registry"))
    assert get_authorization_record("ep-m22-registry", "S5-IP-020") is None
    # The same record IS visible through the test-only lookup, which
    # production code never calls.
    test_record = get_test_authorization_record("ep-m22-registry", "S5-IP-020")
    assert test_record is not None
    assert test_record["granted_by"] == "核心团队"
    assert test_record["episode_id"] == "ep-m22-registry"


def test_m22_production_entry_rejects_test_registry_record():
    # A test-registered record alone must not authorize a production
    # call: both production entries refuse the synthetic episode.
    register_test_authorization_record(_authorization("ep-m22-isolation"))
    ep = _unregistered_episode("ep-m22-isolation")
    with pytest.raises(AuthorizationError):
        generate_clips(ep)
    with pytest.raises(AuthorizationError):
        _build_clips(ep)


def test_m22_test_registry_works_only_via_test_injection(test_authorization_lookup):
    # With the test injection path installed (the fixture above), the
    # same test-registered record authorizes generation: this proves
    # the registry still works for tests, only through the explicit
    # test path, never through the production entry.
    register_test_authorization_record(_authorization("ep-m22-injection"))
    ep = _unregistered_episode("ep-m22-injection")
    out = generate_clips(ep)
    assert len(out["clips"]) == 3
    assert validate_output(out, ep) == []
    assert _build_clips(ep) == out
