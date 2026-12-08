# Evaluation report · CFG-UNO-1

Calibration `CAL-UNO-1` · generated 2026-10-26T11:07:33+00:00

## Acceptance criteria (test sessions only)

| Area | Criterion | Result | Met |
|---|---|---|---|
| Volume estimation | MAE <= 5% of usable capacity | 0.559% | yes |
| Consumption estimation | error <= 10% (withdrawals >= 20% capacity) | 1.25% | yes |
| Event detection · Isolation Forest | event F1 >= 0.80 | 0.615 | **no** |
| False alerts · Isolation Forest | <= 2 per normal-operation hour | 3.11/h | **no** |
| Detection latency · Isolation Forest | p95 <= 30 s (onset to alert; display adds live delay) | 27.8s | yes |
| Event detection · Threshold baseline | event F1 >= 0.80 | 1 | yes |
| False alerts · Threshold baseline | <= 2 per normal-operation hour | 0/h | yes |
| Detection latency · Threshold baseline | p95 <= 30 s (onset to alert; display adds live delay) | 17s | yes |

## Detection by method

| Method | Events | TP | FP | FN | Precision | Recall | F1 | FA/h | Latency median | Latency p95 |
|---|---|---|---|---|---|---|---|---|---|---|
| iforest | 6 | 4 | 3 | 2 | 0.571 | 0.667 | 0.615 | 3.11 | 20.5 s | 27.8 s |
| threshold | 6 | 6 | 0 | 0 | 1 | 1 | 1 | 0 | 16 s | 17 s |

## Detection by scenario

- **dropout**: iforest: F1 0, FA 0 · threshold: F1 1, FA 0
- **excessive**: iforest: F1 0.667, FA 2 · threshold: F1 1, FA 0
- **normal**: iforest: F1 0, FA 0 · threshold: F1 0, FA 0
- **refill**: iforest: F1 0.667, FA 1 · threshold: F1 1, FA 0

## Equivalence

Live per-reading scoring vs batched offline replay on 1 test session(s): identical alerts.

## Frozen thresholds

- `threshold_rate_lpm` = 0.069
- `iforest_score_threshold` = 0.6799

## Partition

- train (12): SIM-dropout-03, SIM-dropout-04, SIM-excessive-01, SIM-excessive-02, SIM-excessive-03, SIM-excessive-08, SIM-normal-03, SIM-normal-07, SIM-normal-04, SIM-normal-06, SIM-refill-03, SIM-refill-04
- validation (6): SIM-dropout-02, SIM-excessive-06, SIM-excessive-07, SIM-normal-05, SIM-normal-01, SIM-refill-02
- test (6): SIM-dropout-01, SIM-excessive-05, SIM-excessive-04, SIM-normal-02, SIM-normal-08, SIM-refill-01
