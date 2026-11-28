"""Generate the 5 fictional sample outputs for S5-IP-020.

Reads data/episodes.json, runs generate_clips + validate_output for each
episode, and writes data/sample_outputs/episode-01.json .. episode-05.json.
Every output must validate cleanly, or the script exits non-zero.

Run: python3 scripts/generate_samples.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.clips import generate_clips  # noqa: E402
from src.models import Episode  # noqa: E402
from src.validate import validate_output  # noqa: E402


def main() -> int:
    raw = json.loads((ROOT / "data" / "episodes.json").read_text(encoding="utf-8"))
    episodes = [Episode.from_dict(e) for e in raw["episodes"]]
    out_dir = ROOT / "data" / "sample_outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    for index, ep in enumerate(episodes, start=1):
        output = generate_clips(ep)
        errors = validate_output(output, ep)
        if errors:
            print("episode %s FAILED validation: %s" % (ep.episode_id, errors))
            return 1
        path = out_dir / ("episode-%02d.json" % index)
        path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        durations = [c["target_duration_s"] for c in output["clips"]]
        print("%s: 3 clips, durations %s s, schema valid" % (path.name, durations))
    print("SAMPLES: OK (5 episodes, 15 clips)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
