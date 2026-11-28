"""Clip generation for S5-IP-020: 30-60s slice script prompt.

Rules implemented here (from the platform task text):
- 3 clips per episode, from at least 2 different chapters.
- No segment with a sensitive mark or a desensitization placeholder.
- Clip boundaries sit on segment boundaries: segments are whole
  sentences, so a clip never starts or ends mid-sentence.
- target_duration_s is the sum of whole-segment durations, 30-60s.
- title <= 20 chars, hook <= 18 chars, subtitle line <= 16 chars and
  verbatim from the transcript, cover_text <= 12 chars, why <= 30 chars.
- Only runs when the authorized scopes contain "clips".
"""
from __future__ import annotations

from src.guard import ScopeGuard, check_duration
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


def generate_clips(episode: Episode) -> dict:
    """Generate the clips JSON for one episode (L1 draft, review queue)."""
    ScopeGuard.require_clips_scope(episode.scopes)
    eligible = episode.eligible_segments()
    by_chapter: dict = {}
    for seg in eligible:
        by_chapter.setdefault(seg.chapter, []).append(seg)
    clips = []
    used_chapters = []
    for chapter in episode.chapters:
        if len(clips) >= CLIPS_PER_EPISODE:
            break
        window = find_window(by_chapter.get(chapter, []))
        if window is None:
            continue
        clips.append(build_clip(window, chapter))
        used_chapters.append(chapter)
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
