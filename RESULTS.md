# Latest standings, suite `2026-07-v3`

_Auto-generated after each scheduled probe. Live chart: [egnaro9.github.io/model-drift](https://egnaro9.github.io/model-drift/)._

Percentages are truncated to one decimal, never rounded up. A move that does not clear the model's reportable threshold (the larger of the arithmetic floor and its own recent run-to-run spread) is shown as *within noise*, not as a regression.

**Min detectable** is the smallest movement a run could show: `100 / graded calls`. Accuracy is scored over graded calls only (a truncated call leaves the denominator rather than counting as wrong), so the floor is not a constant, and a delta beneath it is the denominator moving, not the model.

**Reliability floor** is 0.5: accuracy from runs below it is not scored, because a rate limit or outage makes a call absent rather than wrong. The disqualified run stays visible as a reliability event.

| Model | Accuracy | Δ vs previous | Min detectable | Status |
| --- | --- | --- | --- | --- |
| Mock (stable) | 100.0% | +0.0 pts | ±2.8 | ⚪ unchanged |
| GPT-5 | 100.0% | +0.0 pts | ±2.8 | ⚪ unchanged |
| GPT-5 mini | 100.0% | +0.0 pts | ±2.8 | ⚪ unchanged |
| GPT-4o mini | 80.0% | +0.0 pts | ±2.8 | ⚪ unchanged |
| GPT-5 nano | 100.0% | +0.0 pts | ±2.8 | ⚪ unchanged |
| Claude Fable 5 | 94.2% | +0.0 pts | ±2.8 | ⚪ unchanged |
| Claude Opus 4.8 | 88.5% | -2.8 pts | ±2.8 | ⚪ within noise |
| Claude Sonnet 5 | 82.8% | -2.8 pts | ±2.8 | ⚪ within noise |
| Claude Haiku 4.5 | 85.7% | +0.0 pts | ±2.8 | ⚪ unchanged |
| Gemini 3.1 Pro | 97.1% | +0.0 pts | ±2.8 | ⚪ unchanged |
| Gemini 3.5 Flash | 100.0% | +0.0 pts | ±2.8 | ⚪ unchanged |
| Gemini 3.1 Flash-Lite | 94.2% | +0.0 pts | ±2.8 | ⚪ unchanged |
| Grok 4.5 | 94.2% | +0.0 pts | ±2.8 | ⚪ unchanged |
| Grok 4.3 | 94.2% | -2.8 pts | ±2.8 | ⚪ within noise |
| Grok 4 Fast | 94.2% | +2.8 pts | ±2.8 | ⚪ within noise |
| GPT-OSS 120B | 97.1% | -2.8 pts | ±2.8 | ⚪ within noise |
| GPT-OSS 20B | 100.0% | +0.0 pts | ±2.8 | ⚪ unchanged |
| Qwen3.8 27B | 94.2% | +0.0 pts | ±2.8 | ⚪ unchanged |
