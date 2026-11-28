"""Mutation self-proof for S5-IP-020: each mutation must be caught.

Each mutation builds the exact bad artifact that the removed check
would have let through, then runs the real check on it. A mutation is
CAUGHT when the check rejects the bad artifact and MISSED when the bad
artifact still passes.

M1: duration guard removed -> a 75s clip; check_duration must refuse.
M2: subtitle length check removed -> an 18-char subtitle line; the
    validator must flag it (AC2).
M3: chapter diversity removed -> all 3 clips from one chapter; the
    validator must flag it (AC3).
M4: sensitive filter removed -> a clip range covering a sensitive-marked
    segment; the validator must flag it.
M5: placeholder filter removed -> a clip range covering a placeholder
    segment; the validator must flag it.
M6: sentence-boundary check removed -> a clip whose end_seq is not a
    real segment boundary; the validator must flag it.
M7: schema validation skipped -> an output with a wrong prompt_version
    and a missing hook; the validator must flag it (AC1).
M8: scope check removed -> generation for a project whose scopes lack
    "clips"; the scope guard must refuse.
M9 (M14): duplicate-range check removed -> A, A, B with the same
    (start_seq, end_seq) twice; the validator must flag the duplicate.
M10 (M15): window-based branch removed -> an episode whose third
    chapter exists but holds only 20s; generation must still yield 3
    legal clips from the first two chapters.
M11 (M16): schema fail-fast removed -> subtitle_lines given as an
    integer plus a raw placeholder; the validator must return schema
    errors only, without raising and without semantic follow-ons.
M12 (M17): authorization entry removed -> generation with no
    authorization record, and with a record for another project;
    both must be refused.

Run: python3 scripts/mutation_check.py
Exit 0 only if all 12 mutations are caught.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.clips import _generate_clips_inner, generate_clips  # noqa: E402
from src.guard import AuthorizationError, ScopeNotAuthorizedError, check_duration  # noqa: E402
from src.models import Episode, Segment  # noqa: E402
from src.validate import find_duplicate_clip_ranges, validate_output  # noqa: E402


def load_episodes() -> list:
    raw = json.loads((ROOT / "data" / "episodes.json").read_text(encoding="utf-8"))
    return [Episode.from_dict(e) for e in raw["episodes"]]


def main() -> int:
    episodes = load_episodes()
    by_id = {e.episode_id: e for e in episodes}
    clean_ep = by_id["ep05"]
    base = generate_clips(clean_ep)
    results = []

    def caught(name: str, bad_output, episode) -> None:
        errors = validate_output(bad_output, episode)
        results.append((name, bool(errors)))
        print("%s: %s (%s)" % (name, "CAUGHT" if errors else "MISSED", errors[:1]))

    # M1: 75s clip must be refused by the duration guard.
    try:
        check_duration(75)
        results.append(("M1", False))
        print("M1: MISSED (75s clip accepted by duration guard)")
    except ValueError:
        results.append(("M1", True))
        print("M1: CAUGHT (75s clip refused by duration guard)")

    # M2: 18-char subtitle line.
    bad = copy.deepcopy(base)
    bad["clips"][0]["subtitle_lines"] = ["这行字幕一共二十个字超过了十六字上限"]
    caught("M2", bad, clean_ep)

    # M3: all 3 clips from the first chapter only.
    bad = copy.deepcopy(base)
    for i in (1, 2):
        bad["clips"][i]["start_seq"] = base["clips"][0]["start_seq"]
        bad["clips"][i]["end_seq"] = base["clips"][0]["end_seq"]
        bad["clips"][i]["target_duration_s"] = base["clips"][0]["target_duration_s"]
        bad["clips"][i]["subtitle_lines"] = base["clips"][0]["subtitle_lines"]
    caught("M3", bad, clean_ep)

    # M4: clip range covering the sensitive segment of ep01 (seq 9).
    ep01 = by_id["ep01"]
    out01 = generate_clips(ep01)
    bad = copy.deepcopy(out01)
    bad["clips"][0]["start_seq"] = 7
    bad["clips"][0]["end_seq"] = 10
    bad["clips"][0]["target_duration_s"] = 40
    bad["clips"][0]["subtitle_lines"] = ["会员提出需求之后，我", "们先做一轮核对，确认真实"]
    caught("M4", bad, ep01)

    # M5: clip range covering the placeholder segment of ep02 (seq 5).
    ep02 = by_id["ep02"]
    out02 = generate_clips(ep02)
    bad = copy.deepcopy(out02)
    bad["clips"][0]["start_seq"] = 3
    bad["clips"][0]["end_seq"] = 6
    bad["clips"][0]["target_duration_s"] = 41
    bad["clips"][0]["subtitle_lines"] = ["标签打得越细，后面对接", "的命中率就越高。"]
    caught("M5", bad, ep02)

    # M6: end_seq that is not a real segment boundary.
    bad = copy.deepcopy(base)
    bad["clips"][0]["end_seq"] = 999
    bad["clips"][0]["target_duration_s"] = 40
    caught("M6", bad, clean_ep)

    # M7: wrong prompt version and a missing hook.
    bad = copy.deepcopy(base)
    bad["prompt_version"] = "ip.clips.v0"
    del bad["clips"][1]["hook"]
    caught("M7", bad, clean_ep)

    # M8: scopes without "clips" must be refused by the scope guard.
    ep_noscope = copy.deepcopy(clean_ep)
    ep_noscope.scopes = ["transcript"]
    try:
        generate_clips(ep_noscope)
        results.append(("M8", False))
        print("M8: MISSED (generation ran without clips scope)")
    except ScopeNotAuthorizedError:
        results.append(("M8", True))
        print("M8: CAUGHT (generation refused without clips scope)")

    # M9 (M14): A, A, B with a repeated (start_seq, end_seq) range.
    bad = copy.deepcopy(base)
    bad["clips"][1]["start_seq"] = base["clips"][0]["start_seq"]
    bad["clips"][1]["end_seq"] = base["clips"][0]["end_seq"]
    bad["clips"][1]["target_duration_s"] = base["clips"][0]["target_duration_s"]
    bad["clips"][1]["subtitle_lines"] = base["clips"][0]["subtitle_lines"]
    dupes = find_duplicate_clip_ranges(bad)
    errors = validate_output(bad, clean_ep)
    ok = bool(dupes) and any("duplicate" in e for e in errors)
    results.append(("M9", ok))
    print("M9: %s (duplicate range %s, validator errors %s)" % (
        "CAUGHT" if ok else "MISSED", dupes, errors[:1]))

    # M10 (M15): third chapter exists but holds only 20s (< 30s).
    segments = []
    for seq in range(1, 15):
        chapter = "第一章" if seq <= 6 else ("第二章" if seq <= 12 else "第三章")
        segments.append(Segment(seq=seq, chapter=chapter, text="第%d段讲一个完整的意思。" % seq, duration_s=10))
    ep_short = Episode(
        episode_id="ep-short-third",
        title="第三章不足30秒样例",
        chapters=["第一章", "第二章", "第三章"],
        segments=segments,
        scopes=["clips"],
        authorization={
            "source": "project_authorization_record",
            "granted_by": "核心团队",
            "scopes": ["clips"],
            "episode_id": "ep-short-third",
            "project": "S5-IP-020",
        },
    )
    try:
        out_short = generate_clips(ep_short)
        ok = len(out_short["clips"]) == 3 and validate_output(out_short, ep_short) == []
    except Exception as exc:  # noqa: BLE001 - a raise here is a miss
        ok = False
        print("M10: generation raised %r" % (exc,))
    results.append(("M10", ok))
    print("M10: %s (short third chapter still yields 3 legal clips)" % (
        "CAUGHT" if ok else "MISSED"))

    # M11 (M16): subtitle_lines as an integer, plus a raw placeholder
    # that semantic checks would also flag. Caught only when the
    # validator returns schema errors alone, without raising.
    bad = copy.deepcopy(base)
    bad["clips"][0]["subtitle_lines"] = 123
    bad["clips"][0]["why"] = "这段含[已脱敏]标记"
    try:
        errors = validate_output(bad, clean_ep)
        ok = bool(errors) and all(e.startswith("schema:") for e in errors)
    except Exception as exc:  # noqa: BLE001 - a raise here is a miss
        ok = False
        print("M11: validator raised %r" % (exc,))
    results.append(("M11", ok))
    print("M11: %s (schema failure returns schema-only errors)" % (
        "CAUGHT" if ok else "MISSED"))

    # M12 (M17): no authorization record, and a record for another
    # project; both must be refused, as must a direct internal call.
    ep_noauth = copy.deepcopy(clean_ep)
    ep_noauth.authorization = None
    wrong_project = {
        "source": "project_authorization_record",
        "granted_by": "核心团队",
        "scopes": ["clips"],
        "episode_id": clean_ep.episode_id,
        "project": "S5-IP-999",
    }
    refused = 0
    for attempt in (
        lambda: generate_clips(ep_noauth),
        lambda: generate_clips(clean_ep, authorization=wrong_project),
        lambda: _generate_clips_inner(clean_ep),
    ):
        try:
            attempt()
        except AuthorizationError:
            refused += 1
    ok = refused == 3
    results.append(("M12", ok))
    print("M12: %s (%d/3 unauthorized attempts refused)" % (
        "CAUGHT" if ok else "MISSED", refused))

    caught_count = sum(1 for _, ok in results if ok)
    print("MUTATION CHECK: %s (%d/%d caught)" % (
        "PASS" if caught_count == len(results) else "FAIL", caught_count, len(results)))
    return 0 if caught_count == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
