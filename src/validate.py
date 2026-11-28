"""Validation for S5-IP-020 outputs: real JSON Schema execution + cross-checks.

Checks (each returns an error string; empty list means valid):
- JSON Schema: validate_output() actually loads and executes
  schema/clips.schema.json on every call (jsonschema library when
  available, otherwise a stdlib fallback that parses and enforces the
  same schema file). Changing the schema file changes validation
  behaviour: required fields, types, lengths and ranges all come from
  the file, not from hand-written copies of its rules.
- shape: prompt_version == ip.clips.v1, exactly 3 clips.
- per-clip limits: title <= 20, hook <= 18, target_duration_s 30-60,
  subtitle line <= 16, cover_text <= 12, why <= 30, start_seq <= end_seq.
- subtitle lines are verbatim substrings of the CURRENT clip's own
  seq range only (M8): text from another clip, or from a sensitive
  segment elsewhere in the episode, must not pass.
- clips cover at least 2 different chapters, counted by de-duplicated
  primary chapter (M9): each clip counts once, under the chapter of
  its start_seq; repeating one clip, or one cross-chapter clip, cannot
  inflate the count.
- no clip range contains a sensitive-marked or placeholder segment.
- no two clips share the same start/end seq range (M14): repeating
  one clip cannot pass as two clips.
- Schema failure returns immediately (M16): when the schema check
  fails, no semantic check runs afterwards, so a malformed field
  (e.g. subtitle_lines as an integer) can never crash the validator.
- clip boundaries sit on segment boundaries (start/end seqs exist).
- no raw desensitization placeholder survives into the output (M11):
  output fields are scanned for raw placeholder markers before
  acceptance; a hit blocks the output.
The JSON Schema file (schema/clips.schema.json) states the same limits;
validate_schema_file() confirms the file parses and carries them.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from src.clips import (
    MAX_COVER_LEN,
    MAX_HOOK_LEN,
    MAX_SUBTITLE_LINE_LEN,
    MAX_TITLE_LEN,
    MAX_WHY_LEN,
)
from src.guard import find_raw_placeholders
from src.prompt import PROMPT_VERSION

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schema" / "clips.schema.json"


def load_schema() -> dict:
    """Load the delivered schema file; the caller decides how to run it."""
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def validate_with_schema(output: dict, schema: dict | None = None) -> list:
    """Execute the schema file against the output; returns error strings.

    Uses the jsonschema library when installed. Without it, a stdlib
    fallback enforces the same schema keywords (type, required,
    additionalProperties, properties, items, minItems/maxItems,
    minLength/maxLength, minimum/maximum, const) by parsing the schema
    file, so the schema file still drives the behaviour either way.
    """
    if schema is None:
        try:
            schema = load_schema()
        except Exception as exc:  # noqa: BLE001 - report, do not crash the caller
            return ["schema file unreadable: %s" % exc]
    try:
        import jsonschema  # type: ignore

        validator = jsonschema.Draft202012Validator(schema)
        return [
            "%s: %s" % (".".join(str(p) for p in err.absolute_path) or "$", err.message)
            for err in sorted(validator.iter_errors(output), key=lambda e: list(e.absolute_path))
        ]
    except ImportError:
        return _validate_with_stdlib(output, schema)


def _check_type(value, want: str) -> bool:
    if want == "object":
        return isinstance(value, dict)
    if want == "array":
        return isinstance(value, list)
    if want == "string":
        return isinstance(value, str)
    if want == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if want == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if want == "boolean":
        return isinstance(value, bool)
    return True


def _validate_with_stdlib(output, schema: dict, path: str = "$") -> list:
    """Minimal schema executor (stdlib only), driven by the schema file."""
    errors = []
    want = schema.get("type")
    if want and not _check_type(output, want):
        return ["%s: expected type %s" % (path, want)]
    if "const" in schema and output != schema["const"]:
        errors.append("%s: expected const %r" % (path, schema["const"]))
    if isinstance(output, dict):
        for key in schema.get("required", []):
            if key not in output:
                errors.append("%s: missing required field %r" % (path, key))
        props = schema.get("properties", {})
        for key, value in output.items():
            if key in props:
                errors.extend(_validate_with_stdlib(value, props[key], "%s.%s" % (path, key)))
            elif schema.get("additionalProperties") is False:
                errors.append("%s: additional property %r not allowed" % (path, key))
    if isinstance(output, list):
        if "minItems" in schema and len(output) < schema["minItems"]:
            errors.append("%s: too few items (%d < %d)" % (path, len(output), schema["minItems"]))
        if "maxItems" in schema and len(output) > schema["maxItems"]:
            errors.append("%s: too many items (%d > %d)" % (path, len(output), schema["maxItems"]))
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for i, item in enumerate(output):
                errors.extend(_validate_with_stdlib(item, item_schema, "%s[%d]" % (path, i)))
    if isinstance(output, str):
        if "minLength" in schema and len(output) < schema["minLength"]:
            errors.append("%s: string too short (%d < %d)" % (path, len(output), schema["minLength"]))
        if "maxLength" in schema and len(output) > schema["maxLength"]:
            errors.append("%s: string too long (%d > %d)" % (path, len(output), schema["maxLength"]))
    if isinstance(output, (int, float)) and not isinstance(output, bool):
        if "minimum" in schema and output < schema["minimum"]:
            errors.append("%s: %r is below minimum %r" % (path, output, schema["minimum"]))
        if "maximum" in schema and output > schema["maximum"]:
            errors.append("%s: %r is above maximum %r" % (path, output, schema["maximum"]))
    return errors


def validate_schema_file() -> list:
    errors = []
    try:
        schema = load_schema()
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


def clip_primary_chapter(clip: dict, episode) -> str | None:
    """The single chapter a clip counts under: its start_seq's chapter.

    A clip that spans chapters counts once, under its start chapter;
    it never counts for both sides of the boundary (M9).
    """
    by_seq = {s.seq: s for s in episode.segments}
    start = clip.get("start_seq")
    seg = by_seq.get(start) if isinstance(start, int) else None
    return seg.chapter if seg is not None else None


def distinct_primary_chapters(output: dict, episode) -> set:
    """De-duplicated primary chapters across clips (M9)."""
    chapters = set()
    clips = output.get("clips")
    if isinstance(clips, list):
        for clip in clips:
            if isinstance(clip, dict):
                chapter = clip_primary_chapter(clip, episode)
                if chapter is not None:
                    chapters.add(chapter)
    return chapters


def find_duplicate_clip_ranges(output: dict) -> list:
    """Repeated (start_seq, end_seq) ranges across clips (M14).

    Returns a list of (start, end, count) for ranges that appear more
    than once. A, A, B is not two chapters' worth of clips: the
    repeated A counts once, so the output must be rejected.
    """
    counts: dict = {}
    clips = output.get("clips")
    if isinstance(clips, list):
        for clip in clips:
            if not isinstance(clip, dict):
                continue
            start, end = clip.get("start_seq"), clip.get("end_seq")
            if (
                isinstance(start, int) and not isinstance(start, bool)
                and isinstance(end, int) and not isinstance(end, bool)
            ):
                key = (start, end)
                counts[key] = counts.get(key, 0) + 1
    return [(s, e, n) for (s, e), n in sorted(counts.items()) if n > 1]


def validate_output(output: dict, episode) -> list:
    errors = []
    # M10: the schema file is actually executed on every call.
    # M16: fail fast. A non-empty schema error list is returned at
    # once; no semantic check runs afterwards, so a malformed field
    # (e.g. subtitle_lines given as an integer) cannot crash the
    # validator or leak confusing follow-on errors.
    schema_errors = validate_with_schema(output)
    if schema_errors:
        return ["schema: " + e for e in schema_errors]
    # M11: raw placeholder markers must not survive into the output.
    for field, marker in find_raw_placeholders(output):
        errors.append("output field %s contains raw placeholder %r" % (field, marker))
    if output.get("prompt_version") != PROMPT_VERSION:
        errors.append("prompt_version is %r, expected %r" % (output.get("prompt_version"), PROMPT_VERSION))
    clips = output.get("clips")
    if not isinstance(clips, list) or len(clips) != 3:
        errors.append("clips must be a list of exactly 3 items, got %r" % (len(clips) if isinstance(clips, list) else clips,))
        return errors
    # M14: the same (start_seq, end_seq) range twice is a failure,
    # even when the two copies sit in different chapters on paper:
    # A, A, B is one repeated clip plus one clip, not three clips.
    for start, end, count in find_duplicate_clip_ranges(output):
        errors.append("duplicate clip range %r-%r appears %d times" % (start, end, count))
    by_seq = {s.seq: s for s in episode.segments}
    for idx, clip in enumerate(clips):
        tag = "clips[%d]" % idx
        if not isinstance(clip, dict):
            errors.append("%s is not an object" % tag)
            continue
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
        if not isinstance(start, int) or isinstance(start, bool) or not isinstance(end, int) or isinstance(end, bool) or start > end:
            errors.append("%s start_seq/end_seq invalid: %r/%r" % (tag, start, end))
            continue
        if start not in by_seq or end not in by_seq:
            errors.append("%s seq range %r-%r is not on segment boundaries" % (tag, start, end))
            continue
        ranged = [s for s in episode.segments if start <= s.seq <= end]
        if [s.seq for s in ranged] != list(range(start, end + 1)):
            errors.append("%s range %r-%r has gaps, not consecutive segments" % (tag, start, end))
        for s in ranged:
            if s.sensitive:
                errors.append("%s range includes sensitive-marked seq %d" % (tag, s.seq))
            if s.placeholder:
                errors.append("%s range includes placeholder seq %d" % (tag, s.seq))
        if isinstance(dur, int) and not isinstance(dur, bool):
            actual = sum(s.duration_s for s in ranged)
            if actual != dur:
                errors.append("%s target_duration_s %d != sum of segment durations %d" % (tag, dur, actual))
        # M8: subtitle lines must be verbatim inside THIS clip's own
        # seq range, never anywhere else in the episode transcript.
        ranged_text = "".join(s.text for s in ranged)
        for line in clip.get("subtitle_lines", []) or []:
            if not isinstance(line, str):
                errors.append("%s subtitle line is not a string: %r" % (tag, line))
                continue
            if len(line) > MAX_SUBTITLE_LINE_LEN:
                errors.append("%s subtitle line exceeds 16 chars: %r" % (tag, line))
            if line not in ranged_text:
                errors.append("%s subtitle line not found in its own clip range %r-%r: %r" % (tag, start, end, line))
    # M9: count de-duplicated primary chapters, not spanned intervals.
    chapters = distinct_primary_chapters(output, episode)
    if len(chapters) < 2:
        errors.append("clips cover %d distinct primary chapters, need at least 2" % len(chapters))
    return errors
