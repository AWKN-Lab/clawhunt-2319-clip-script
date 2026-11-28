"""Prompt template loading for S5-IP-020 (prompt version ip.clips.v1).

The template lives in prompts/ip.clips.v1.md and carries 2 fictional
few-shot examples. Rendering substitutes the desensitized transcript,
the chapter list and the optional golden quotes.
"""
from __future__ import annotations

from pathlib import Path

PROMPT_VERSION = "ip.clips.v1"
ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = ROOT / "prompts" / "ip.clips.v1.md"


def load_template() -> str:
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    if PROMPT_VERSION not in text:
        raise ValueError("prompt template is missing version %s" % PROMPT_VERSION)
    return text


def count_few_shot_examples(template: str) -> int:
    """Few-shot examples are marked with '## Few-shot 示例' headings."""
    return sum(1 for line in template.splitlines() if line.startswith("## Few-shot 示例"))


def render(episode) -> str:
    """Render the prompt for one episode. The caller must desensitize first."""
    template = load_template()
    transcript_lines = []
    for seg in episode.segments:
        transcript_lines.append("[seq %d][%s] %s" % (seg.seq, seg.chapter, seg.text))
    transcript = "\n".join(transcript_lines)
    chapters = "、".join(episode.chapters)
    quotes = "；".join(episode.golden_quotes) if episode.golden_quotes else "无"
    rendered = template.replace("{transcript}", transcript)
    rendered = rendered.replace("{chapters}", chapters)
    rendered = rendered.replace("{golden_quotes}", quotes)
    rendered = rendered.replace("{episode_title}", episode.title)
    if "{transcript}" in rendered or "{chapters}" in rendered or "{golden_quotes}" in rendered:
        raise ValueError("prompt template still has unfilled placeholders")
    return rendered
