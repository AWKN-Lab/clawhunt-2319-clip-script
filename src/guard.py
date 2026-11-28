"""Guards for S5-IP-020: duration guard, scope guard, desensitization entry.

The duration guard is the hard gate: a clip whose total duration falls
outside 30-60s is refused, never silently trimmed or stretched.
The scope guard refuses to run when the authorized scopes do not
contain "clips". The desensitization entry drops sensitive-marked and
placeholder segments before any prompt is rendered. The raw-placeholder
check (M11) scans an output for un-desensitized markers before
acceptance, the authorization check accepts only a trusted project
authorization record (sample markers are not authorization), and the
L1 review gate blocks any draft that fails full validation.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

MIN_DURATION_S = 30
MAX_DURATION_S = 60

# Project identity bound into authorization records (M17). The
# authorization record must name this project and the episode it
# covers; a record for another project or episode is refused.
PROJECT_CODE = "S5-IP-020"

# Authorization lookup stub (M19, M22). The trusted authorization query
# reads only the sample authorization records bound in
# data/episodes.json (one per episode, M17), never transcript input: a caller
# cannot authorize itself by stuffing an "authorization" field into
# the episode dict (Episode.from_dict drops that field) or by passing
# a boolean flag (no such parameter exists anywhere in the call path).
# The in-process test registry (register_test_authorization_record)
# is isolated from production: get_authorization_record() never reads
# it; test records take effect only when test code explicitly injects
# a merged lookup (get_test_authorization_record) into src.clips.
# Production replaces this stub with a real authorization-service
# call; the interface (episode_id, project) -> record or None and the
# downstream require_authorization_record() check stay the same, and
# that swap is still pending production integration.
_EPISODES_DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "episodes.json"
_TEST_AUTHORIZATION_RECORDS: dict = {}


def register_test_authorization_record(record: dict) -> dict:
    """Test-only seam: register a stub record for a synthetic episode.

    Only test code calls this, in-process; it never reads caller input
    or transcript data. Production records come from the data file (or,
    after integration, the real authorization service).
    M22 isolation: the production lookup get_authorization_record()
    never reads this registry. A test-registered record takes effect
    only through the test injection path: test code patches
    src.clips.get_authorization_record with a merged lookup that
    consults get_test_authorization_record() first (see the
    test_authorization_lookup fixture in tests/test_clip_script.py).
    Calling generate_clips() / _build_clips() without that patch
    ignores the registry entirely.
    """
    key = (record.get("episode_id"), record.get("project"))
    _TEST_AUTHORIZATION_RECORDS[key] = copy.deepcopy(record)
    return _TEST_AUTHORIZATION_RECORDS[key]


def clear_test_authorization_records() -> None:
    """Drop all test-registered stub records (test isolation)."""
    _TEST_AUTHORIZATION_RECORDS.clear()


def get_test_authorization_record(episode_id, project=None) -> dict | None:
    """Test-only lookup: read ONLY the test registry (M22).

    Only test code calls this, via the test injection path (a merged
    lookup patched into src.clips). The production entry
    get_authorization_record() never calls this and never reads the
    registry, so a test-registered record cannot authorize a
    production call. The project argument is accepted for symmetry
    with get_authorization_record(); project binding is enforced by
    require_authorization_record(), not by this lookup.
    """
    for (reg_episode, _reg_project), reg_record in _TEST_AUTHORIZATION_RECORDS.items():
        if reg_episode == episode_id:
            return copy.deepcopy(reg_record)
    return None


def get_authorization_record(episode_id, project=None) -> dict | None:
    """Trusted authorization lookup stub (M19, M22).

    Production entry: reads ONLY the bound records in
    data/episodes.json. It never reads the test registry
    (_TEST_AUTHORIZATION_RECORDS): a record registered by
    register_test_authorization_record() is invisible here, so test
    data cannot authorize a production call. Test records take
    effect only through the separate test injection path
    (get_test_authorization_record() merged into a patched lookup
    by test code). Returns the authorization record bound to this
    episode_id, or None when no record exists for it. The record is
    looked up by episode_id only; project binding is enforced by
    require_authorization_record(), not by this lookup, so a record
    for the wrong project is returned and then refused there with a
    project-mismatch error instead of silently vanishing.
    """
    record = None
    try:
        raw = json.loads(_EPISODES_DATA_PATH.read_text(encoding="utf-8"))
        for entry in raw.get("episodes", []):
            if entry.get("episode_id") == episode_id:
                record = entry.get("authorization")
                break
    except (OSError, ValueError):
        record = None
    return copy.deepcopy(record) if isinstance(record, dict) else None

# Raw desensitization placeholder markers (M11). These are the literal
# strings that appear in a raw transcript before desensitization; they
# must never survive into an output. The list is deliberately narrow:
# bracketed tokens such as [已脱敏] or [PHONE_1]. A sample marker in
# test data is NOT an authorization: it only marks text to be dropped.
RAW_PLACEHOLDER_PATTERNS = [
    re.compile(r"\[已脱敏[^\]]*\]"),
    re.compile(r"\[[A-Z]+_\d+\]"),
    re.compile(r"\[(?:PHONE|EMAIL|NAME|ADDRESS|ID|PHONE_NUMBER)[^\]]*\]"),
    re.compile(r"\[.*?占位[^\]]*\]"),
]

# Trusted authorization entry (M11). Authorization is a project
# authorization record held by the core team: it must name the project,
# the granting party and the granted scopes. A sample-data scopes field
# or a "[已脱敏]" marker in the transcript is not an authorization
# record and can never satisfy this check on its own.
TRUSTED_AUTHORIZATION_SOURCES = ("project_authorization_record",)


def find_raw_placeholders(output) -> list:
    """Scan every string field of an output for raw placeholder markers.

    Returns a list of (field_path, matched_marker) pairs; empty means
    no raw placeholder survives. Runs before acceptance (M11).
    """
    hits = []

    def scan(value, path: str) -> None:
        if isinstance(value, str):
            for pattern in RAW_PLACEHOLDER_PATTERNS:
                for match in pattern.finditer(value):
                    hits.append((path, match.group(0)))
        elif isinstance(value, dict):
            for key, item in value.items():
                scan(item, "%s.%s" % (path, key))
        elif isinstance(value, list):
            for i, item in enumerate(value):
                scan(item, "%s[%d]" % (path, i))

    scan(output, "$")
    return hits


def check_no_raw_placeholders(output) -> list:
    """Return error strings for any raw placeholder found in the output."""
    return [
        "output field %s contains raw placeholder %r" % (field, marker)
        for field, marker in find_raw_placeholders(output)
    ]


class AuthorizationError(ValueError):
    pass


def require_authorization_record(authorization, episode_id=None, project=None) -> dict:
    """Accept only a trusted project authorization record (M11, M17).

    The record must come from the trusted entry
    ("project_authorization_record"), name the granting party, and
    grant the "clips" scope. A sample scopes field or a sample marker
    alone is rejected: it is data, not authorization.
    M17: when the caller supplies the expected episode_id and/or
    project, the record must bind that identity: its episode_id and
    project fields must match exactly, and a record that names no
    episode or project (or names a different one) is refused.
    """
    if not isinstance(authorization, dict):
        raise AuthorizationError("authorization must be a project authorization record, got %r" % (authorization,))
    source = authorization.get("source")
    if source not in TRUSTED_AUTHORIZATION_SOURCES:
        raise AuthorizationError(
            "authorization source %r is not a trusted entry %r; sample markers and sample scopes are not authorization"
            % (source, TRUSTED_AUTHORIZATION_SOURCES)
        )
    if not authorization.get("granted_by"):
        raise AuthorizationError("authorization record names no granting party")
    scopes = authorization.get("scopes") or []
    if "clips" not in list(scopes):
        raise AuthorizationError("authorization record does not grant the 'clips' scope: %r" % (scopes,))
    if episode_id is not None and authorization.get("episode_id") != episode_id:
        raise AuthorizationError(
            "authorization record episode_id %r does not match episode %r"
            % (authorization.get("episode_id"), episode_id)
        )
    if project is not None and authorization.get("project") != project:
        raise AuthorizationError(
            "authorization record project %r does not match project %r"
            % (authorization.get("project"), project)
        )
    return authorization


def l1_review_gate(output, episode) -> list:
    """L1 draft review gate (M11): a draft enters the next stage only
    after passing full validation (schema + seq-scoped subtitles +
    chapter counting + placeholder scan). Returns the error list; a
    non-empty list means the draft is blocked and must not be passed on.
    """
    from src.validate import validate_output

    return validate_output(output, episode)



class DurationOutOfRangeError(ValueError):
    pass


class ScopeNotAuthorizedError(ValueError):
    pass


def check_duration(total_s: int) -> int:
    """Refuse any clip total outside the 30-60s interval."""
    if not isinstance(total_s, int) or isinstance(total_s, bool):
        raise DurationOutOfRangeError("target_duration_s must be an integer number of seconds")
    if total_s < MIN_DURATION_S or total_s > MAX_DURATION_S:
        raise DurationOutOfRangeError(
            "clip duration %ds is outside the allowed 30-60s interval" % total_s
        )
    return total_s


class ScopeGuard:
    @staticmethod
    def require_clips_scope(scopes) -> None:
        if not scopes or "clips" not in list(scopes):
            raise ScopeNotAuthorizedError(
                "project scopes %r do not contain 'clips'; refusing to run" % (scopes,)
            )


def desensitize(episode):
    """Unified desensitization entry (stub): drop sensitive/placeholder segments.

    Returns a shallow copy of the episode with only usable segments.
    The original episode object is not mutated.
    """
    import copy

    clean = copy.copy(episode)
    clean.segments = [s for s in episode.segments if not s.sensitive and not s.placeholder]
    return clean
