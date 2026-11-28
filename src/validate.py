"""Validation for S5-IP-020 outputs: JSON Schema limits + cross-checks.

Checks (each returns an error string; empty list means valid):
- shape: prompt_version == ip.clips.v1, exactly 3 clips.
- per-clip limits: title <= 20, hook <= 18, target_duration_s 30-60,
  subtitle line <= 16, cover_text <= 12, why <= 30, start_seq <= end_seq.
- subtitle lines are verbatim substrings of the transcript.
- clips cover at least 2 different chapters.
- no clip range contains a sensitive-marked or placeholder segment.
- clip boundaries sit on segment boundaries (start/end seqs exist).
The JSON Schema file (schema/clips.schema.json) states the same limits;
validate_schema_file() confirms the file parses and carries them.
"""
from __future__ import annotations

import json
from pathlib import Path

from src.clips import (
    MAX_COVER_LEN,
    MAX_HOOK_LEN,
    MAX_SUBTITLE_LINE_LEN,
    MAX_TITLE_LEN,
    MAX_WHY_LEN,
)
from src.prompt import PROMPT_VERSION

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schema" / "clips.schema.json"


def validate_schema_file() -> list:
    errors = []
    try:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - report, do not crash the caller
        return ["schema file unreadable: %s" % exc]
    clips = schema.get("properties", {}).get("clips", {})
    if clips.get("minItems") != 3 or clips.get("maxItems") != 3:
        errors.append("schema clips must be exactly 3 items")
    item = clips.get("items", {}).get("properties", {})
    checks = [
        ("title", "maxLength", MAX_TITLE_LEN),
        ("hook", "maxLength", MAX_HOOK_LEN),
        ("target_duration_s", "maximum", 60),
        ("cover_text", "maxLength", MAX_COVER_LEN),
        ("why", "maxLength", MAX_WHY_LEN),
    ]
    for name, key, want in checks:
        got = item.get(name, {}).get(key)
        if got != want:
            errors.append("schema %s.%s is %r, expected %r" % (name, key, got, want))
    subtitle = item.get("subtitle_lines", {}).get("items", {})
    if subtitle.get("maxLength") != MAX_SUBTITLE_LINE_LEN:
        errors.append("schema subtitle_lines items maxLength is %r, expected 16" % subtitle.get("maxLength"))
    if item.get("target_duration_s", {}).get("minimum") != 30:
        errors.append("schema target_duration_s minimum is not 30")
    return errors


def validate_output(output: dict, episode) -> list:
    errors = []
    if output.get("prompt_version") != PROMPT_VERSION:
        errors.append("prompt_version is %r, expected %r" % (output.get("prompt_version"), PROMPT_VERSION))
    clips = output.get("clips")
    if not isinstance(clips, list) or len(clips) != 3:
        errors.append("clips must be a list of exactly 3 items, got %r" % (len(clips) if isinstance(clips, list) else clips,))
        return errors
    transcript = episode.transcript_text()
    by_seq = {s.seq: s for s in episode.segments}
    chapters_seen = set()
    for idx, clip in enumerate(clips):
        tag = "clips[%d]" % idx
        if len(str(clip.get("title", ""))) > MAX_TITLE_LEN:
            errors.append("%s title exceeds 20 chars" % tag)
        if len(str(clip.get("hook", ""))) > MAX_HOOK_LEN:
            errors.append("%s hook exceeds 18 chars" % tag)
        dur = clip.get("target_duration_s")
        if not isinstance(dur, int) or isinstance(dur, bool) or dur < 30 or dur > 60:
            errors.append("%s target_duration_s %r is outside 30-60" % (tag, dur))
        if len(str(clip.get("cover_text", ""))) > MAX_COVER_LEN:
            errors.append("%s cover_text exceeds 12 chars" % tag)
        if len(str(clip.get("why", ""))) > MAX_WHY_LEN:
            errors.append("%s why exceeds 30 chars" % tag)
        start, end = clip.get("start_seq"), clip.get("end_seq")
        if not isinstance(start, int) or not isinstance(end, int) or start > end:
            errors.append("%s start_seq/end_seq invalid: %r/%r" % (tag, start, end))
            continue
        if start not in by_seq or end not in by_seq:
            errors.append("%s seq range %r-%r is not on segment boundaries" % (tag, start, end))
            continue
        ranged = [s for s in episode.segments if start <= s.seq <= end]
        if [s.seq for s in ranged] != list(range(start, end + 1)):
            errors.append("%s range %r-%r has gaps, not consecutive segments" % (tag, start, end))
        for s in ranged:
            chapters_seen.add(s.chapter)
            if s.sensitive:
                errors.append("%s range includes sensitive-marked seq %d" % (tag, s.seq))
            if s.placeholder:
                errors.append("%s range includes placeholder seq %d" % (tag, s.seq))
        if isinstance(dur, int) and not isinstance(dur, bool):
            actual = sum(s.duration_s for s in ranged)
            if actual != dur:
                errors.append("%s target_duration_s %d != sum of segment durations %d" % (tag, dur, actual))
        for line in clip.get("subtitle_lines", []) or []:
            if len(line) > MAX_SUBTITLE_LINE_LEN:
                errors.append("%s subtitle line exceeds 16 chars: %r" % (tag, line))
            if line not in transcript:
                errors.append("%s subtitle line not found in transcript: %r" % (tag, line))
    if len(chapters_seen) < 2:
        errors.append("clips cover %d chapters, need at least 2" % len(chapters_seen))
    return errors
