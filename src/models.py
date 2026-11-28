"""Data models for S5-IP-020: 30-60s clip script generation prompt.

All data is fictional. No real personal or company information.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Segment:
    seq: int
    chapter: str
    text: str
    duration_s: int
    sensitive: bool = False
    placeholder: bool = False

    @classmethod
    def from_dict(cls, raw: dict) -> "Segment":
        return cls(
            seq=int(raw["seq"]),
            chapter=str(raw["chapter"]),
            text=str(raw["text"]),
            duration_s=int(raw["duration_s"]),
            sensitive=bool(raw.get("sensitive", False)),
            placeholder=bool(raw.get("placeholder", False)),
        )


@dataclass
class Episode:
    episode_id: str
    title: str
    chapters: list
    segments: list
    scopes: list = field(default_factory=list)
    golden_quotes: list = field(default_factory=list)
    # M19: no authorization field lives on Episode. Authorization is
    # not transcript input: Episode.from_dict() drops any
    # "authorization" key in the input dict, and generate_clips()
    # fetches the record from the trusted lookup stub
    # (guard.get_authorization_record) instead. A forged record in
    # the input therefore never reaches the authorization check.

    @classmethod
    def from_dict(cls, raw: dict) -> "Episode":
        return cls(
            episode_id=str(raw["episode_id"]),
            title=str(raw["title"]),
            chapters=list(raw["chapters"]),
            segments=[Segment.from_dict(s) for s in raw["segments"]],
            scopes=list(raw.get("scopes", [])),
            golden_quotes=list(raw.get("golden_quotes", [])),
        )

    def transcript_text(self) -> str:
        return "".join(s.text for s in self.segments)

    def eligible_segments(self) -> list:
        """Segments usable for clips: no sensitive mark, no placeholder."""
        return [s for s in self.segments if not s.sensitive and not s.placeholder]


@dataclass
class Clip:
    title: str
    hook: str
    start_seq: int
    end_seq: int
    target_duration_s: int
    subtitle_lines: list
    cover_text: str
    why: str

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "hook": self.hook,
            "start_seq": self.start_seq,
            "end_seq": self.end_seq,
            "target_duration_s": self.target_duration_s,
            "subtitle_lines": list(self.subtitle_lines),
            "cover_text": self.cover_text,
            "why": self.why,
        }
