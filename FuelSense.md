# FuelSense: System Blueprint

**IoT-Based Fuel Consumption Monitoring and Anomaly Detection in Motor Vehicles Using Machine Learning**

This blueprint describes what FuelSense must be, what it must do and how its parts fit together. It is not code. It is the reference that the firmware, application, database, detectors, interface and evaluation must all agree with, and it follows the scope set in Chapters 1 to 3.

---

## 1. Purpose and positioning

FuelSense is a single-vehicle, locally hosted monitoring system. It turns a liquid-level reading into four things a vehicle owner or small-fleet manager can act on:

1. the estimated volume in the tank, now and over time;
2. the estimated consumption over a known normal-use interval;
3. an alert when depletion looks unusual;
4. a traceable record showing what changed, when it changed and why the system flagged it.

The prototype is validated on a water tank that stands in for a vehicle tank. It is a proof of concept for the information chain from measurement to evidence. It is not a vehicle-ready product.

### 1.1 What the system is not

| Out of scope | Reason |
|---|---|
| Installation in a real fuel tank or vehicle electrical system | Safety; the sensor and circuit are water-only |
| Deciding the cause of a loss (theft, leak, heavy use) | A single level sensor cannot separate these |
| GPS, route, engine diagnostics, billing | Outside the stated delimitations |
| Large-fleet or cloud deployment | One node, one tank, one local server |
| Continuous model retraining | Settings are frozen for a fair evaluation |

---

## 2. Aim and objectives

**Aim (Chapter 1):** To develop an IoT-based prototype for monitoring estimated fuel consumption and detecting anomalous fuel changes in motor vehicles using machine learning.

**Objectives (Chapter 1, verbatim):**

1. To acquire timestamped liquid-level measurements data.
2. To estimate fuel consumption during controlled normal-discharge intervals.
3. To detect anomalous patterns in the recorded liquid-level data using Isolation Forest.
4. To evaluate the prototype’s measurement accuracy, anomaly-detection performance, alert response time and usability against defined test criteria and a fixed-threshold baseline.

### 2.1 Objective-to-feature map

| Objective | Features that deliver it | Evidence that it is met |
|---|---|---|
| 1 | Acquisition node, record format, validation, de-duplication, gap handling, storage | Records per session, share of valid records, volume error |
| 2 | Calibration, volume conversion, consumption calculation on normal intervals | Consumption error against collected outflow |
| 3 | Feature builder, Isolation Forest detector, gate, persistence, alert episodes | Event precision, recall and F1 on held-out sessions |
| 4 | Threshold baseline, evaluation pipeline, latency measurement, functional tests, usability tasks | Results against every acceptance criterion |

### 2.2 Acceptance criteria

| Area | Criterion |
|---|---|
| Volume estimation | Mean absolute error ≤ 5% of usable capacity |
| Consumption estimation | Error ≤ 10% for normal withdrawals of at least 20% of capacity |
| Event detection | Event F1 ≥ 0.80 |
| False alerts | No more than 2 per normal-operation hour |
| Alert latency | 95th percentile ≤ 30 seconds from event onset to visible alert |
| Usability | At least 4 of 5 participants complete all core tasks unaided |

---

## 3. Users and their needs

| User | Needs from the system |
|---|---|
| Vehicle owner | See how much is left, know quickly when something looks wrong, export a record |
| Small-fleet manager | Review alerts with evidence, compare against trip and fuel records, trust that alerts are not constant noise |
| Researcher / evaluator | Reproduce every number, see raw readings behind each alert, compare detectors fairly |
| Administrator | Register the device, manage user access, see which configuration is running |

### 3.1 Core user tasks (also the usability test tasks)

- **T1:** Read the latest estimated volume.
- **T2:** Interpret the connection status (live or stale).
- **T3:** Locate an alert and open its evidence.
- **T4:** Export a session report.

---

## 4. Feature set

### 4.1 Acquisition (edge node)

- **F1. Periodic sampling:** one reading per second on a non-blocking schedule.
- **F2. Robust reading:** several pings per sample, keep the median of the valid ones and report at 0.1 cm resolution.
- **F3. Honest failure reporting:** if too few pings are valid, send the record with an empty reading and a timeout status, never a zero.
- **F4. Identity on every record:** session identifier, sequential sample identifier, acquisition time and sensor status.
- **F5. Safe retries:** a failed send is retried with the same sample identifier so that the server can recognise duplicates.
- **F6. Thin edge:** no calibration, storage or machine learning on the node.

### 4.2 Ingestion and data quality (server)

- **F7. Device authentication:** every reading carries a device identifier and key; unknown or inactive devices are refused.
- **F8. Input validation:** required fields, types and value ranges are checked before any processing. Bad input is rejected with a clear error.
- **F9. De-duplication:** a repeated (session, sample) pair is acknowledged but not stored twice.
- **F10. Session control:** readings for unknown or closed sessions are refused.
- **F11. Quality classification:** each record is labelled valid, sensor error, out of calibrated range or spike. Only valid records enter the features.
- **F12. Gap handling:** if no valid reading arrives for more than three sampling intervals, the feature history resets, any open alert closes as interrupted and the dashboard shows the stale and then warming-up states.

### 4.3 Measurement and consumption

- **F13. Calibration:** a monotonic, piecewise-linear mapping from distance to volume, built from ten reference volumes with three readings each. It is versioned and stored with every output.
- **F14. Volume estimate:** each valid reading is converted to litres; readings outside the calibrated range are flagged, not extrapolated.
- **F15. Consumption estimate:** over an interval known to contain only normal discharge, consumption is starting volume minus ending volume. Anywhere else, the same difference is reported as net depletion.

### 4.4 Anomaly detection

- **F16. Causal features:** depletion rate over a trailing window, rate over the last few seconds and variability of the rate, computed from past and present readings only.
- **F17. Isolation Forest detector:** scores each feature window; a higher stored score means more abnormal.
- **F18. Threshold baseline:** flags when the trailing depletion rate exceeds a limit set from normal training data.
- **F19. Direction gate:** neither method may raise a loss alert unless the trailing rate shows positive depletion.
- **F20. Persistence:** a flag must hold for a fixed number of samples before it counts.
- **F21. Alert episodes:** an episode opens on the first counted flag and closes after five consecutive clear valid samples. Each method keeps its own episode history.
- **F22. Neutral alert wording:** every alert reads "Unusual depletion – investigate". The system never claims theft or leakage.

### 4.5 Presentation and reporting

- **F23. Sign-in:** authorised users only, with passwords stored as salted hashes.
- **F24. Live dashboard:** tiles for estimated volume (with share of capacity), connection state, net depletion since session start and open alerts; a volume trend with alert periods shaded by method; gaps drawn as breaks, never as zero.
- **F25. Live alerts:** new alerts are pushed to the browser without a page refresh, and the browser records when each alert was displayed.
- **F26. Alert evidence view:** onset, start volume, measured change, depletion rate, peak score against the threshold, a chart of the minute either side, and the supporting raw readings with their quality status.
- **F27. Alert history:** all episodes for both methods, filterable by session, method, status and date.
- **F28. Export:** a CSV per session whose first line records the session, configuration, calibration and thresholds, with units in every column name.
- **F29. Configuration footer:** the dashboard always shows which configuration and calibration are running.

### 4.6 Evaluation (offline)

- **F30. Session partitioning:** whole sessions go to training, validation or test (about 60:20:20); no session is split.
- **F31. Fitting and tuning:** Isolation Forest learns only from normal training sessions; both detectors are tuned on validation sessions.
- **F32. Freezing:** calibration, features, thresholds and episode rules are written to a configuration file before the test sessions are opened.
- **F33. Event matching:** an alert matches an event if it begins during the event or within 30 seconds after it ends. Matching is one to one; extra episodes count as false alerts.
- **F34. Metrics:** precision, recall, F1, false alerts per hour, median and 95th-percentile latency, volume error and consumption error, reported overall and by scenario.
- **F35. Equivalence:** the evaluation imports the same processing module that the application runs, and a test proves that both produce identical alerts.

---

## 5. Architecture

### 5.1 Layered view

```
┌────────────────────┐   ┌──────────────────┐   ┌──────────────────────────────────────┐   ┌─────────────────────┐
│  ACQUISITION       │   │  COMMUNICATION   │   │  APPLICATION (laptop)                │   │  PRESENTATION       │
│                    │   │                  │   │                                      │   │                     │
│  Ultrasonic probe  │──▶│  Local Wi-Fi AP  │──▶│  API: auth → validate → de-duplicate │──▶│  Browser dashboard  │
│  ESP32 node        │   │  HTTP + JSON     │   │  Session processor (online, causal)  │   │  Alerts & evidence  │
│  5 V supply        │   │  device key      │   │  SQLite database                     │   │  History & export   │
└────────────────────┘   └──────────────────┘   └──────────────────────────────────────┘   └─────────────────────┘
                                                              ▲ read-only
                                                ┌─────────────┴──────────────┐
                                                │  OFFLINE EVALUATION        │
                                                │  reference log + sessions  │
                                                │  → frozen config + model   │
                                                └────────────────────────────┘
```

### 5.2 Responsibilities by layer

| Layer | Owns | Must never |
|---|---|---|
| Acquisition | Sampling, median filtering, timestamping, retries | Calibrate, store long term or run models |
| Communication | Moving records on a local network | Depend on the internet |
| Application | Authentication, validation, quality, calibration, features, detection, episodes, storage, push | Read experimental reference labels |
| Presentation | Display, evidence, export, display acknowledgement | Show a missing reading as zero |
| Evaluation | Calibration fit, partitioning, tuning, freezing, scoring | Change settings after the test sessions are opened |

### 5.3 Online processing chain (per reading)

1. **Receive:** record arrives with session, sample, acquisition time, reading and status.
2. **Guard:** authenticate the device, validate the record, refuse closed sessions, acknowledge duplicates.
3. **Quality:** check sensor status, the calibrated range and the spike rule.
4. **Gap check:** reset history if the gap since the last valid reading is too long.
5. **Calibrate:** convert distance to volume.
6. **Features:** update the trailing window; wait until it is full.
7. **Detect:** compute the Isolation Forest score and the threshold decision.
8. **Gate and persist:** apply the positive-depletion gate and the persistence rule to each method.
9. **Episodes:** open, update or close an alert episode for each method.
10. **Store:** write the measurement, both detector outputs and any new alert.
11. **Push:** send the update to the dashboard; record when an alert is displayed.

### 5.4 Data model

| Entity | Key contents | Relationships |
|---|---|---|
| Device | Identifier, hashed key, active flag | One device has many sessions |
| User | Username, hashed password, role | Independent |
| Session | Identifier, device, start and close time, configuration and calibration versions | Has many measurements and alerts |
| Measurement | Session, sample, acquisition time, raw reading, sensor status, receipt time, volume, quality status; unique on (session, sample) | Has one output per detector |
| Detector output | Measurement, method, score, raw flag, final flag, configuration version | Belongs to a measurement |
| Alert | Session, method, onset sample and time, start volume, status, close time, display time, label, configuration version | Belongs to a session |
| Reference event | Session, event type, start, end, reference quantity | Evaluation only; never read online |

**Rules:**
- Raw readings are always kept next to derived values.
- Every output carries the configuration version that produced it.
- Reference events are stored apart and only evaluation routines may read them.

### 5.5 Interfaces

| Interface | Direction | Purpose |
|---|---|---|
| Readings endpoint | Node → server | One reading per call. Responses: created, duplicate acknowledged, bad input, unauthorised, closed session |
| Sessions endpoint | Node → server | Start or close a session |
| Status endpoint | Browser → server | Latest volume, connection state, open alerts, configuration |
| Series endpoint | Browser → server | Time series for a session, with empty values for invalid samples |
| Live stream | Server → browser | Push of new readings and alerts |
| Display acknowledgement | Browser → server | Timestamp when an alert first appears |
| Export | Browser → server | Session CSV with a settings header |

### 5.6 Hardware arrangement

| Item | Role | Key requirement |
|---|---|---|
| Waterproof ultrasonic sensor (JSN-SR04T class) | Distance to the liquid surface | Mounted above the full mark, outside its blind zone |
| ESP32 development board | Acquisition and Wi-Fi | 3.3 V inputs protected |
| Echo level shifter (resistor divider) | Brings the 5 V echo down to about 3.3 V | Checked before connection |
| Demonstration tank with outlet valve | Normal and excessive discharge | Fixed mount, documented capacity |
| Graduated reference vessels | Ground truth for calibration and outflow | Graduation interval recorded |
| 5 V supply | Powers the board and sensor | Common ground; no vehicle connection |
| Wi-Fi access point and laptop | Network, server, database, browser | Works with no internet connection |

---

## 6. System states

| State | Shown when | Dashboard behaviour |
|---|---|---|
| No data | No reading yet received | Placeholders, no errors |
| Warming up | History not yet full after a start or a gap | Volume shown, detection paused |
| Monitoring | Valid readings arriving, window full | Normal operation |
| Alert open | An episode is open for either method | Red alert card, shaded period on the trend |
| Stale | No reading for more than three sampling intervals | Connection marked stale; volume labelled as old |
| Interrupted | A gap closes an open episode | Episode marked interrupted in the history |

---

## 7. Non-functional requirements

| Quality | Requirement |
|---|---|
| Responsiveness | Software contribution to alert latency of the order of tens of milliseconds; detection time dominates |
| Traceability | Every alert can be traced to raw readings, calibration and configuration |
| Reproducibility | Library versions, random seed, calibration and settings saved with each run |
| Integrity | No duplicate measurements; missing data never becomes zero |
| Security | Device keys and user passwords hashed; all user views behind sign-in; input validated |
| Privacy | Participant data coded and anonymised; project data access-controlled |
| Safety | Water only; no connection to any vehicle system or fuel |
| Maintainability | One shared processing module for the live system and the evaluation; automated functional tests |
| Usability | Core tasks completable by first-time users after a brief orientation |

---

## 8. Quality assurance

**Functional checks (automated):**
- valid record stored
- duplicate acknowledged
- malformed input rejected
- device authentication enforced
- sensor failure stored as empty rather than zero
- out-of-range and spike readings flagged
- gap reset
- sign-in required
- wrong password refused
- stale indicator shown
- alerts raised for both methods
- live alerts identical to the offline evaluation
- label fields ignored by processing
- CSV export complete
- closed sessions refused

**Experimental checks:**
- calibration
- independent volume verification
- consumption on normal intervals
- held-out detection comparison by scenario
- latency measured end to end
- the four usability tasks with five participants

---

## 9. Constraints and assumptions

- One tank, one sensor node, one dashboard and one machine-learning model.
- A laptop and a local Wi-Fi network are available.
- Laboratory validation is accepted as the evaluation setting.
- Results describe the water-tank prototype; vehicle conditions (vibration, sloshing, temperature, fuel properties) are not represented.
- The provisional cash budget is USD 149.50, including contingency.

---

## 10. Evolution path

| Phase | Focus | Additions |
|---|---|---|
| Near term | Detector quality | Hysteresis or a longer closing rule for alerts; a hold-off after refills; a larger validation set |
| Medium term | Towards the vehicle | Fuel-safe automotive level sender; vibration and slosh testing; flow, ignition and GPS inputs; field pilot |
| Longer term | Scale | Multi-vehicle server with roles; SMS or mobile alerts; drift monitoring and retraining; reconciliation with fuel purchase records |

Every phase keeps the same evaluation discipline: whole-session partitions, frozen settings and independent reference events.
