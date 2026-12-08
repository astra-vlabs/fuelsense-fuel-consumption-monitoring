# Evaluation report · CFG-UNO-4

Calibration `CAL-UNO-2` · generated 2026-10-28T15:10:22+00:00

## Acceptance criteria (test sessions only)

| Area | Criterion | Result | Met |
|---|---|---|---|
| Volume estimation | MAE <= 5% of usable capacity | 0.677% | yes |
| Consumption estimation | error <= 10% (withdrawals >= 20% capacity) | 5.1% | yes |
| Event detection · Isolation Forest | event F1 >= 0.80 | 0.632 | **no** |
| False alerts · Isolation Forest | <= 2 per normal-operation hour | 1.86/h | yes |
| Detection latency · Isolation Forest | p95 <= 30 s (onset to alert; display adds live delay) | 30s | yes |
| Event detection · Threshold baseline | event F1 >= 0.80 | 1 | yes |
| False alerts · Threshold baseline | <= 2 per normal-operation hour | 0/h | yes |
| Detection latency · Threshold baseline | p95 <= 30 s (onset to alert; display adds live delay) | 26.5s | yes |

## Detection by method

| Method | Events | TP | FP | FN | Precision | Recall | F1 | FA/h | Latency median | Latency p95 |
|---|---|---|---|---|---|---|---|---|---|---|
| iforest | 10 | 6 | 3 | 4 | 0.667 | 0.6 | 0.632 | 1.86 | 19.5 s | 30 s |
| threshold | 10 | 10 | 0 | 0 | 1 | 1 | 1 | 0 | 20 s | 26.5 s |

## Detection by scenario

- **dropout**: iforest: F1 1, FA 0 · threshold: F1 1, FA 0
- **excessive**: iforest: F1 0.5, FA 3 · threshold: F1 1, FA 0
- **normal**: iforest: F1 0, FA 0 · threshold: F1 0, FA 0
- **refill**: iforest: F1 0.667, FA 0 · threshold: F1 1, FA 0

## Equivalence

Live per-reading scoring vs batched offline replay on 1 test session(s): identical alerts.

## Frozen thresholds

- `threshold_rate_lpm` = 0.07
- `iforest_score_threshold` = 0.6661
- `iforest_persistence` = 5

## Partition

- train (28): SIM-dropout-05, SIM-dropout-04, SIM-dropout-08, SIM-dropout-03, SIM-excessive-02, SIM-excessive-13, SIM-excessive-03, SIM-excessive-08, SIM-excessive-09, SIM-excessive-07, SIM-excessive-12, SIM-excessive-14, SIM-excessive-16, SIM-excessive-15, SIM-normal-11, SIM-normal-02, SIM-normal-15, SIM-normal-09, SIM-normal-13, SIM-normal-06, SIM-normal-12, SIM-normal-07, SIM-normal-04, SIM-normal-14, SIM-refill-05, SIM-refill-01, SIM-refill-06, SIM-refill-02
- validation (10): SIM-dropout-01, SIM-dropout-02, SIM-excessive-10, SIM-excessive-05, SIM-excessive-04, SIM-normal-03, SIM-normal-10, SIM-normal-08, SIM-refill-08, SIM-refill-07
- test (10): SIM-dropout-07, SIM-dropout-06, SIM-excessive-01, SIM-excessive-11, SIM-excessive-06, SIM-normal-05, SIM-normal-16, SIM-normal-01, SIM-refill-04, SIM-refill-03
