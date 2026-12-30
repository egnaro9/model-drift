---
title: "1 new registry entry in the weekly replay"
date: 2026-12-21
kind: replay-change
about: harness
subject: vac-protocol/registry-replay
fingerprint: replay-change:vac-protocol/registry-replay:vac-protocol:replay@aecc4518e00dbd16
destination: https://erikhill.dev/notes/2026-12-21-1-new-registry-entry-in-the-weekly-replay/
status: draft
---

# 1 new registry entry in the weekly replay

**This is a finding about my own harness. The suspect is the probe, not the models it measures.**

## What happened

On 2026-12-21 my drift tracker ran its frozen suite (2026-07-v3) against the live models, same questions, same graders. Nothing is pinned: no model here accepts a temperature, so run-to-run spread is part of the measurement. 1 new registry entry in the weekly replay.

## The evidence

| claim | how it was checked |
|---|---|
| the weekly independent replay outcome changed | run 50811381607 on 2026-12-21, workflow replay.yml, overall success |
| agent-certlab/claude-code-cloud-2026-10-11 appears in the replay for the first time | absent from notes/baseline.json, present in run 50811381607 |
| the cause is not established by this signal alone | a job conclusion records that the gate refused, not which of its steps refused; the run log distinguishes them |

## What stayed green anyway

9 of the models that reported this run did not move: GPT-4o mini, Claude Opus 4.8, Claude Sonnet 5, Claude Haiku 4.5, Grok 4.5, Grok 4.3, GPT-OSS 120B, GPT-OSS 20B, Qwen3.8 27B.

That cohort is the control. If the suite were broken outright these would have moved too, so whatever is wrong is specific to the task above rather than general to the harness.

## What this run could and could not have seen

The smallest movement this run could print is 2.86 points at its coarsest. Anything under that is the denominator moving, not a model, and is not reported here at all.

## What I might have wrong

<!-- REQUIRED before this can be published. The playbook rule is
     measured, not stylistic: a post with nothing to argue with does
     not open a thread, and the thread is the product. Name the
     weakest link in the evidence above, or the reading you cannot
     rule out. If you cannot find one, that is a reason not to
     publish this. -->

TODO

---

I build deterministic evaluation and verification tooling for LLM systems. More at https://erikhill.dev

Live board: https://egnaro9.github.io/model-drift/
Suite, graders and runner: https://github.com/egnaro9/model-drift

*Drafted automatically from the run that produced it. The numbers above are generated; the judgement of whether this is worth saying is not.*
