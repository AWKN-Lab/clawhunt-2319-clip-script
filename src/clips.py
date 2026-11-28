"""Clip generation for S5-IP-020: 30-60s slice script prompt.

Rules implemented here (from the platform task text):
- 3 clips per episode, from at least 2 different chapters; chapters
  are counted by de-duplicated primary chapter (start_seq's chapter),
  and an episode with only 2 usable chapters is legal (small windows
  fill the third clip).
- No segment with a sensitive mark or a desensitization placeholder.
- Clip boundaries sit on segment boundaries: segments are whole
  sentences, so a clip never starts or ends mid-sentence.
- target_duration_s is the sum of whole-segment durations, 30-60s.
- title <= 20 chars, hook <= 18 chars, subtitle line <= 16 chars and
  verbatim from the transcript, cover_text <= 12 chars, why <= 30 chars.
- Only runs when the authorized scopes contain "clips".
- Only runs through the unified authorization entry (M17, M19, M22):
  the authorization guard lives inside _build_clips() itself: it
  fetches the authorization record from the trusted lookup stub
  (guard.get_authorization_record, bound to this episode and
  project) and validates it before episode.scopes is even read, so
  generate_clips() and a direct call to _build_clips() go through
  the same single guard. There is no unguarded path to generation:
  the old internal entry _generate_clips_inner() always refuses.
  No caller-controlled authorization flag exists: there is no
  authorization parameter on any entry point. The record never comes
  from transcript input (Episode.from_dict drops any "authorization"
  key). The test registry is isolated from production: the
  production lookup never reads it (M22).
- Branch choice uses chapters that can actually generate a >=30s
  window (M15), not chapters that merely exist.
"""
from __future__ import annotations

from src.guard import (
    PROJECT_CODE,
    AuthorizationError,
    ScopeGuard,
    check_duration,
    get_authorization_record,
    require_authorization_record,
)
from src.models import Clip, Episode
from src.prompt import PROMPT_VERSION

MIN_DURATION_S = 30
MAX_DURATION_S = 60
CLIPS_PER_EPISODE = 3
MIN_CHAPTERS_PER_EPISODE = 2
MAX_TITLE_LEN = 20
MAX_HOOK_LEN = 18
MAX_SUBTITLE_LINE_LEN = 16
MAX_COVER_LEN = 12
MAX_WHY_LEN = 30


def split_subtitle_lines(text: str, limit: int = MAX_SUBTITLE_LINE_LEN) -> list:
    """Split a segment into verbatim <=16-char lines (no rewriting)."""
    lines = []
    for start in range(0, len(text), limit):
        lines.append(text[start:start + limit])
    return lines


def find_window(segments: list) -> list | None:
    """First consecutive run of segments whose total duration is 30-60s.

    Segments must be consecutive in seq (no gaps): a skipped sensitive
    or placeholder segment breaks the run, so windows never span one.
    Prefer a 4-segment window (about 40s) so clips are not all exactly
    30s; fall back to 3-segment, then to any window that reaches 30s.
    """
    for want in (4, 3):
        for i in range(len(segments)):
            window = segments[i:i + want]
            if len(window) < want:
                continue
            if any(window[j + 1].seq != window[j].seq + 1 for j in range(len(window) - 1)):
                continue
            total = sum(s.duration_s for s in window)
            if MIN_DURATION_S <= total <= MAX_DURATION_S:
                return window
    for i in range(len(segments)):
        total = 0
        window = []
        for seg in segments[i:]:
            if window and seg.seq != window[-1].seq + 1:
                break
            total += seg.duration_s
            window.append(seg)
            if total > MAX_DURATION_S:
                break
            if total >= MIN_DURATION_S:
                return window
    return None


def build_clip(window: list, chapter: str) -> Clip:
    total = sum(s.duration_s for s in window)
    check_duration(total)
    first_text = window[0].text
    subtitle_lines = []
    for seg in window:
        subtitle_lines.extend(split_subtitle_lines(seg.text))
    why = "%s里的关键一段，值得单独成片。" % chapter
    return Clip(
        title=first_text[:MAX_TITLE_LEN],
        hook=first_text[:MAX_HOOK_LEN],
        start_seq=window[0].seq,
        end_seq=window[-1].seq,
        target_duration_s=total,
        subtitle_lines=subtitle_lines,
        cover_text=first_text[:MAX_COVER_LEN],
        why=why[:MAX_WHY_LEN],
    )


def _small_windows(segments: list) -> list:
    """Partition a chapter into 3-segment-first windows (M9 fill pass).

    Used only when an episode has just 2 usable chapters: 4-segment
    windows leave too little of a 6-segment chapter for a second clip,
    so this pass takes 3-segment windows (~30s each) and yields two
    non-overlapping clips per chapter. Windows never span a seq gap.
    """
    windows = []
    i = 0
    while i < len(segments):
        placed = False
        for want in (3, 4):
            window = segments[i:i + want]
            if len(window) < want:
                continue
            if any(window[j + 1].seq != window[j].seq + 1 for j in range(len(window) - 1)):
                continue
            total = sum(s.duration_s for s in window)
            if MIN_DURATION_S <= total <= MAX_DURATION_S:
                windows.append(window)
                i += want
                placed = True
                break
        if placed:
            continue
        total = 0
        window = []
        for seg in segments[i:]:
            if window and seg.seq != window[-1].seq + 1:
                break
            total += seg.duration_s
            window.append(seg)
            if total > MAX_DURATION_S:
                break
            if total >= MIN_DURATION_S:
                windows.append(window)
                i += len(window)
                placed = True
                break
        if not placed:
            i += 1
    return windows


def generatable_windows(segments: list) -> list:
    """Non-overlapping >=30s windows a chapter can actually yield (M15).

    A chapter that merely exists (has eligible segments) but cannot
    form even one 30-60s window yields an empty list: existence is not
    generatability, and the branch choice below must use this count.
    """
    return _small_windows(segments)


def generate_clips(episode: Episode) -> dict:
    """Generate the clips JSON for one episode (L1 draft, review queue).

    M17/M19/M22: the single authorized entry. It takes no authorization
    argument at all and adds no check of its own: the single guard
    lives inside _build_clips(), which fetches the record from the
    trusted lookup stub (get_authorization_record, bound to this
    episode and project) and must pass require_authorization_record()
    before episode.scopes is even read. Without a stub record, or with
    a record for another episode/project, generation is refused. There
    is no caller-controlled flag anywhere in this path, and no
    unguarded internal path to generation.
    """
    return _build_clips(episode)


def _generate_clips_inner(episode: Episode) -> dict:
    """Internal generation entry. Refuses every direct call (M17, M19).

    This name is kept only so the old bypass surface stays visibly
    refused: it takes no authorization flag and never generates. The
    real implementation is _build_clips(), whose own guard (M22)
    refuses any direct call that carries no bound authorization
    record.
    """
    raise AuthorizationError(
        "internal generation entry requires the unified authorization "
        "entry (generate_clips); calling it directly is refused"
    )


def _build_clips(episode: Episode) -> dict:
    """Internal generator, guarded (M22).

    The authorization guard lives here, not only in generate_clips():
    every caller, including a direct call to _build_clips(), must
    pass the same lookup + require_authorization_record() + clips
    scope check before any clip is built. A direct call for an
    episode with a bound stub record passes the guard and generates
    (the guard passed, not bypassed); a direct call with no record,
    a wrong-episode/project record, or scopes lacking "clips" is
    refused with AuthorizationError / ScopeNotAuthorizedError.
    There is no unguarded path to generation left in this module.
    """
    auth = get_authorization_record(episode.episode_id, PROJECT_CODE)
    require_authorization_record(auth, episode_id=episode.episode_id, project=PROJECT_CODE)
    ScopeGuard.require_clips_scope(episode.scopes)
    eligible = episode.eligible_segments()
    by_chapter: dict = {}
    for seg in eligible:
        by_chapter.setdefault(seg.chapter, []).append(seg)
    # M15: branch on chapters that can actually generate a window,
    # not on chapters that merely exist. A chapter with eligible
    # segments but no >=30s window (e.g. only 20s of segments) does
    # not count toward the one-clip-per-chapter branch.
    windows_per_chapter = {
        chapter: generatable_windows(by_chapter.get(chapter, []))
        for chapter in episode.chapters
    }
    window_chapters = [c for c in episode.chapters if windows_per_chapter.get(c)]
    clips = []
    used_chapters = []
    if len(window_chapters) >= 3:
        for chapter in episode.chapters:
            if len(clips) >= CLIPS_PER_EPISODE:
                break
            window = find_window(by_chapter.get(chapter, []))
            if window is None:
                continue
            clips.append(build_clip(window, chapter))
            used_chapters.append(chapter)
    else:
        # M9/M15: fewer than 3 window-bearing chapters is legal. Take
        # one small window from each window-bearing chapter first,
        # then a second window, round-robin, so the 3 clips still span
        # at least 2 different chapters. Chapters without a window
        # contribute nothing and are never waited on.
        per_chapter = {
            chapter: windows_per_chapter[chapter] for chapter in window_chapters
        }
        round_no = 0
        while len(clips) < CLIPS_PER_EPISODE:
            added = False
            for chapter in window_chapters:
                if len(clips) >= CLIPS_PER_EPISODE:
                    break
                windows = per_chapter.get(chapter, [])
                if round_no < len(windows):
                    clips.append(build_clip(windows[round_no], chapter))
                    used_chapters.append(chapter)
                    added = True
            round_no += 1
            if not added:
                break
    if len(clips) != CLIPS_PER_EPISODE:
        raise ValueError(
            "episode %s produced %d clips, expected %d"
            % (episode.episode_id, len(clips), CLIPS_PER_EPISODE)
        )
    if len(set(used_chapters)) < MIN_CHAPTERS_PER_EPISODE:
        raise ValueError(
            "episode %s clips cover %d chapters, need at least %d"
            % (episode.episode_id, len(set(used_chapters)), MIN_CHAPTERS_PER_EPISODE)
        )
    return {
        "prompt_version": PROMPT_VERSION,
        "episode_id": episode.episode_id,
        "clips": [c.to_dict() for c in clips],
    }
