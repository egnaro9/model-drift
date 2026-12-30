# Latest standings — suite `2026-07-v3`

_Auto-generated after each scheduled probe. Live chart: [egnaro9.github.io/model-drift](https://egnaro9.github.io/model-drift/)._

**Min detectable** is the smallest movement a run could show: `100 / graded calls`. Accuracy is scored over graded calls only — a truncated call leaves the denominator rather than counting as wrong — so the floor is not a constant, and a delta beneath it is the denominator moving, not the model.

**Reliability floor** is 0.5: accuracy from runs below it is not scored, because a rate limit or outage makes a call absent rather than wrong. The disqualified run stays visible as a reliability event.

| Model | Accuracy | Δ vs previous | Min detectable | Status |
| --- | --- | --- | --- | --- |
| Mock (stable) | 100.0% | +0.0 pts | ±2.9 | ⚪ unchanged |
| GPT-5 | 100.0% | — | — | ⏹ retired by provider (last run 2026-12-11) |
| GPT-5 mini | 100.0% | — | — | ⏹ retired by provider (last run 2026-12-11) |
| GPT-4o mini | 80.0% | +0.0 pts | ±2.9 | ⚪ unchanged |
| GPT-5 nano | 100.0% | — | — | ⏹ retired by provider (last run 2026-12-11) |
| Claude Fable 5 | 97.1% | +0.0 pts | ±2.9 | ⚪ unchanged |
| Claude Opus 4.8 | 91.4% | +0.0 pts | ±2.9 | ⚪ unchanged |
| Claude Sonnet 5 | 85.7% | +0.0 pts | ±2.9 | ⚪ unchanged |
| Claude Haiku 4.5 | 85.7% | +0.0 pts | ±2.9 | ⚪ unchanged |
| Gemini 3.1 Pro | 97.1% | — | — | ⏸ paused (prepaid credit, last run 2026-12-16) |
| Gemini 3.5 Flash | 100.0% | — | — | ⏸ paused (prepaid credit, last run 2026-12-16) |
| Gemini 3.1 Flash-Lite | 94.3% | — | — | ⏸ paused (prepaid credit, last run 2026-12-16) |
| Grok 4.5 | 94.3% | +0.0 pts | ±2.9 | ⚪ unchanged |
| Grok 4.3 | 91.4% | +0.0 pts | ±2.9 | ⚪ unchanged |
| Grok 4 Fast | 91.4% | -2.9 pts | ±2.9 | 🔴 regressed |
| GPT-OSS 120B | 100.0% | +0.0 pts | ±2.9 | ⚪ unchanged |
| GPT-OSS 20B | 100.0% | +0.0 pts | ±2.9 | ⚪ unchanged |
| Qwen3.8 27B | 94.3% | +0.0 pts | ±2.9 | ⚪ unchanged |
