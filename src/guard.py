"""Guards for S5-IP-020: duration guard, scope guard, desensitization entry.

The duration guard is the hard gate: a clip whose total duration falls
outside 30-60s is refused, never silently trimmed or stretched.
The scope guard refuses to run when the authorized scopes do not
contain "clips". The desensitization entry drops sensitive-marked and
placeholder segments before any prompt is rendered.
"""
from __future__ import annotations

MIN_DURATION_S = 30
MAX_DURATION_S = 60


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
