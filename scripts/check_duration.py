"""Duration guard script for S5-IP-020.

Reads the generated sample outputs in data/sample_outputs/*.json and
checks every clip with the duration guard (30-60s). Prints one line per
episode and exits non-zero on any violation.

Run: python3 scripts/check_duration.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.guard import check_duration  # noqa: E402


def main() -> int:
    out_dir = ROOT / "data" / "sample_outputs"
    files = sorted(out_dir.glob("episode-*.json"))
    if not files:
        print("DURATION CHECK: FAIL (no sample outputs in %s)" % out_dir)
        return 1
    total_clips = 0
    for path in files:
        output = json.loads(path.read_text(encoding="utf-8"))
        clips = output.get("clips", [])
        if len(clips) != 3:
            print("DURATION CHECK: FAIL (%s has %d clips, expected 3)" % (path.name, len(clips)))
            return 1
        durations = []
        for clip in clips:
            try:
                check_duration(clip["target_duration_s"])
            except ValueError as exc:
                print("DURATION CHECK: FAIL (%s clip %r: %s)" % (path.name, clip.get("title"), exc))
                return 1
            durations.append(clip["target_duration_s"])
        total_clips += len(clips)
        print("%s: 3 clips, durations %s s, all in 30-60s" % (path.name, durations))
    print("DURATION CHECK: PASS (%d clips in %d episodes, all 30-60s)" % (total_clips, len(files)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
