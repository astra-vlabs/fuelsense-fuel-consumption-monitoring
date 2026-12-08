# Findings: detectors on the 1 L bench tank (Arduino Uno, HC-SR04)

*26 Oct 2026, updated 28 Oct 2026 for the final 9 cm tank. The evaluation protocol is in
FuelSense.md sections 4.6 and 2.2. Full reports are in `reports/CFG-UNO-*/report.md`.*

## Result

On the bench tank, the **fixed-threshold baseline meets every acceptance criterion** and
the **Isolation Forest does not**. These results are reported as a finding, which is the
comparison objective 4 calls for, and not tuned further. Pushing the forest under the
limits on these test sessions would mean selecting on test results.

| Config | Sessions (test) | Windows | IF persistence | IF F1 | IF false alerts/h | IF p95 latency | Threshold F1 | Threshold false alerts/h | Threshold p95 latency |
|---|---|---|---|---|---|---|---|---|---|
| CFG-UNO-1 | 24 (6) | 30 / 10 | 3 | 0.62 | 3.1 | 27.8 s | **1.00** | **0** | 17.0 s |
| CFG-UNO-2 | 24 (6) | 40 / 15 | 3 | 0.80 | 3.1 | 18.8 s | **1.00** | **0** | 20.8 s |
| CFG-UNO-3 | 48 (10) | 40 / 15 | 9 | 0.75 | 3.1 | 30.8 s | **1.00** | **0** | 23.1 s |
| **CFG-UNO-4** (active, final 9 cm tank) | 48 (10) | 40 / 15 | 5 | 0.63 | **1.86** | **30.0 s** | **1.00** | **0** | 26.5 s |

CFG-UNO-1 to CFG-UNO-3 use the first 15 cm tank (`uno-1l`, CAL-UNO-1). CFG-UNO-4 uses the
final tank (`uno-9cm`, CAL-UNO-2), which reads 9 cm when empty and holds 1.0 L.

The acceptance criteria are event F1 >= 0.80, at most 2 false alerts per
normal-operation hour, and p95 latency <= 30 s.

All four configs meet the measurement criteria, judged on test sessions:

- **Volume:** mean absolute error 0.40-0.56 % of capacity on the 15 cm tank and 0.68 % on
  the 9 cm tank, against a 5 % limit.
- **Consumption:** largest error 1.3-2.5 % on the 15 cm tank and 5.1 % on the 9 cm tank,
  against a 10 % limit.
- **Equivalence:** live per-reading scoring and offline batched scoring raised identical
  alerts.

## How each config was chosen (validation only)

- **CFG-UNO-1:** the base settings; thresholds tuned on validation.
- **CFG-UNO-2:** feature windows chosen on **validation F1** among (30,10), (30,15),
  (40,15), (45,15) and (40,20). The rule fixed in advance broke ties by the shorter
  windows; test scores were printed but not used to choose.
- **CFG-UNO-3:** a **fresh, larger dataset** (seed 2027, 48 sessions) with windows fixed
  at (40,15). It adds the gap tolerance found on the real board (below). The forest's
  persistence was tuned with its threshold on validation, from the pre-declared grid
  {3, 5, 7, 9}, with ties going to the shorter value. That change was motivated by a
  separate development set (seed 777) and never by these test sessions.
- **CFG-UNO-4:** the final tank, with the same protocol fixed in advance: a fresh dataset
  (seed 2028, 48 sessions) simulated on the 9 cm profile, windows (40,15), gap tolerance
  0.5, and the forest's threshold and persistence tuned together on validation from
  {3, 5, 7, 9}. Validation chose persistence 5, a forest threshold of 0.666 and a
  threshold-baseline limit of 0.07 L/min.

## The final 9 cm tank

A shallower tank holding the same litre makes each centimetre worth more: 0.111 L, against
0.067 L on the 15 cm tank. The sensor's jitter of about 0.15 cm is now about 0.017 L, so
the signal-to-noise problem below is sharper. On its test sessions:

- **Threshold baseline:** still meets every criterion (F1 1.00, no false alerts, p95
  26.5 s).
- **Isolation Forest:** now meets the false-alert limit (1.86/h) and the latency limit
  (p95 30.0 s), but its event F1 falls to 0.63 (precision 0.67, recall 0.60). It missed 4
  of 10 events, and its 3 false alerts all came in excessive-discharge sessions.
- **Volume and consumption:** errors grow (0.68 % and 5.1 %) but stay well inside their
  limits.

## Why the Isolation Forest struggles here

On the development set (CFG-UNO-2 settings), 16 forest false alerts in 4.4 h fell into
two groups:

1. **Brief noise excursions.** Most were episodes of 5-8 s: a few noisy samples lift
   the score over the threshold for just the persistence run.
2. **Split events.** After a real excessive discharge, flags dip for the five clear
   samples that close an episode (F21), and a second episode opens. The second counts
   as a false alert.

The underlying cause is signal-to-noise. On a 1 L tank, 1 cm of water is 0.067 L. HC-SR04
jitter is about 0.15 cm, measured on the bench at about 0.17 cm with a median of 3 pings.
That is about 0.01 L, against normal draining of only about 0.025 L/min. The trailing
rate over 40 s averages the noise away, which is why the threshold baseline is clean. The
forest's other two inputs, the short rate and the variability of the rate (F16), are
dominated by that jitter. Raising persistence to 9 removed some of the short episodes, but
not on unseen data, and it pushed the p95 latency just over 30 s.

## Next steps

1. **Real bench sessions.** Record sessions with water: long normal draining, plus a few
   fast drains noted in a reference log. Then run
   `python -m evaluation run --version CFG-UNO-4 --activate`. Simulated jitter may be
   pessimistic over water at 5-15 cm.
2. **Feature design (a blueprint change).** Smooth the volume before the short-rate and
   variability features, or lengthen them. Only consider this as a pre-registered change,
   frozen on fresh data.
3. **Closing rule.** The blueprint's near-term evolution path already lists "hysteresis or
   a longer closing rule". It would address the split events, but F21 fixes the rule at
   five clear samples today.

## Hardware verification status (real Uno on COM14)

| Check | Status |
|---|---|
| Firmware boots, 1 Hz checksummed stream, all four sensors | Verified: 624 consecutive readings, no gaps, duplicates or corrupt lines |
| Bridge, API, database and live dashboard | Verified (out-of-range wall echoes, real in-range echoes) |
| No-echo samples skipped silently, last valid figures kept, no alerts, resume | Verified: forced pattern (diagnostic build) and two natural no-echo events |
| Gap rule with bench timing jitter (2966-3015 ms) | Bug found and fixed (`gap_tolerance_intervals`), then re-verified |
| USB dropout and reconnect | Verified (unplanned): new session, no intervention |
| Real in-range echo to volume | 6.517 cm gives 0.566 L, the firmware's own formula |
| **Volume over water** (15 cm tank, CAL-UNO-1) | **Verified** in the user's demo session S-20261026-205216-5651 (screenshots in `shots/`). Its 22 in-range readings (2.33-11.75 cm, 0.22-0.84 L) were stored with exactly the firmware's volume (largest difference 1e-16 L), for example 10.80 cm, 0.28 L, and 8.15 cm, 0.46 L. A 2.02 cm reading, above the 2.25 cm calibrated top, was held at 0.85 L by the 0.3 cm range tolerance. The 7 no-echo samples were skipped silently, and no alerts were raised. `python -m nodebridge.verify` repeats this check live. |
| **Final 9 cm tank** (CAL-UNO-2) | Firmware set to `TANK_HEIGHT_CM = 9.0` and compiled (9434 bytes). Against the emulated 9 cm tank, `nodebridge.verify` passed 6/6 readings. **Pending:** upload to the board (`start.bat --flash`), then the same over-water check on the real tank. |
