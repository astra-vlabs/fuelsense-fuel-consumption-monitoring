# Evaluation report · CFG-UNO-3

Calibration `CAL-UNO-1` · generated 2026-10-26T12:36:08+00:00

## Acceptance criteria (test sessions only)

| Area | Criterion | Result | Met |
|---|---|---|---|
| Volume estimation | MAE <= 5% of usable capacity | 0.399% | yes |
| Consumption estimation | error <= 10% (withdrawals >= 20% capacity) | 2.48% | yes |
| Event detection · Isolation Forest | event F1 >= 0.80 | 0.75 | **no** |
| False alerts · Isolation Forest | <= 2 per normal-operation hour | 3.1/h | **no** |
| Detection latency · Isolation Forest | p95 <= 30 s (onset to alert; display adds live delay) | 30.8s | **no** |
| Event detection · Threshold baseline | event F1 >= 0.80 | 1 | yes |
| False alerts · Threshold baseline | <= 2 per normal-operation hour | 0/h | yes |
| Detection latency · Threshold baseline | p95 <= 30 s (onset to alert; display adds live delay) | 23.1s | yes |

## Detection by method

| Method | Events | TP | FP | FN | Precision | Recall | F1 | FA/h | Latency median | Latency p95 |
|---|---|---|---|---|---|---|---|---|---|---|
| iforest | 10 | 9 | 5 | 1 | 0.643 | 0.9 | 0.75 | 3.1 | 24 s | 30.8 s |
| threshold | 10 | 10 | 0 | 0 | 1 | 1 | 1 | 0 | 17.5 s | 23.1 s |

## Detection by scenario

- **dropout**: iforest: F1 0.8, FA 1 · threshold: F1 1, FA 0
- **excessive**: iforest: F1 0.8, FA 3 · threshold: F1 1, FA 0
- **normal**: iforest: F1 0, FA 0 · threshold: F1 0, FA 0
- **refill**: iforest: F1 0.5, FA 1 · threshold: F1 1, FA 0

## Equivalence

Live per-reading scoring vs batched offline replay on 1 test session(s): identical alerts.

## Frozen thresholds

- `threshold_rate_lpm` = 0.058
- `iforest_score_threshold` = 0.6812
- `iforest_persistence` = 9

## Partition

- train (28): SIM-dropout-07, SIM-dropout-05, SIM-dropout-08, SIM-dropout-03, SIM-excessive-04, SIM-excessive-08, SIM-excessive-09, SIM-excessive-16, SIM-excessive-07, SIM-excessive-01, SIM-excessive-12, SIM-excessive-14, SIM-excessive-02, SIM-excessive-11, SIM-normal-02, SIM-normal-01, SIM-normal-13, SIM-normal-05, SIM-normal-10, SIM-normal-15, SIM-normal-09, SIM-normal-03, SIM-normal-11, SIM-normal-08, SIM-refill-05, SIM-refill-06, SIM-refill-02, SIM-refill-08
- validation (10): SIM-dropout-06, SIM-dropout-01, SIM-excessive-05, SIM-excessive-15, SIM-excessive-10, SIM-normal-07, SIM-normal-04, SIM-normal-14, SIM-refill-03, SIM-refill-01
- test (10): SIM-dropout-04, SIM-dropout-02, SIM-excessive-06, SIM-excessive-03, SIM-excessive-13, SIM-normal-16, SIM-normal-12, SIM-normal-06, SIM-refill-07, SIM-refill-04
