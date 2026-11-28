# Fictional sample data for S5-IP-020

`data/episodes.json` holds 5 fictional episodes. Each episode has 3
chapters and 18 transcript segments (whole sentences, each with a
fixed duration in seconds). All sentences are invented for this sample.

Deliberate edge cases (to prove the exclusion logic works):

- ep01: chapter 2 ("转型思路") segment seq 9 carries a sensitive mark.
- ep02: chapter 1 ("需求来了") segment seq 5 contains a desensitization
  placeholder marker `[已脱敏]`.
- ep03: chapter 3 ("晚上清工单") segment seq 14 carries a sensitive mark.
- ep04: chapter 2 ("搭桥梁") segment seq 10 contains a placeholder marker.
- ep05: clean episode, no flags.

`data/sample_outputs/episode-01.json` .. `episode-05.json` are the
generator outputs for the 5 episodes (3 clips each, 15 clips total),
produced by `python3 scripts/generate_samples.py` and validated by
`src/validate.py:validate_output`.

No real personal information, company information or customer names
appear anywhere in this sample data.
