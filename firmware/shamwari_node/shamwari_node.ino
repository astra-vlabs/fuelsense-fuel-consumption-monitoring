// Shamwari sensor node: ESP32 + JSN-SR04T-class waterproof ultrasonic sensor.
//
// Blueprint §4.1:
//   F1  one reading per second, scheduled against millis() so sends never shift the grid
//   F2  several pings per sample, median of the valid ones, reported at 0.1 cm
//   F3  too few valid pings -> distance null + status "timeout", never zero
//   F4  session id, sequential sample id, acquisition time, sensor status on every record
//   F5  a failed send is retried later with the same sample id (server de-duplicates)
//   F6  thin edge: no calibration, storage beyond a small send queue, or ML
//
// Wiring: TRIG -> GPIO 5; ECHO -> resistor divider (e.g. 10k/20k, 5 V -> ~3.3 V) -> GPIO 18.
// Power the sensor from 5 V with a common ground. Water tank only; no vehicle connection.
//
// The node has no internet clock: the server returns its time when a session starts and
// acquisition times are millis() offset by that.

#include <WiFi.h>
#include <HTTPClient.h>
#include <math.h>
#include "secrets.h"  // copy secrets.example.h

const int PIN_TRIG = 5;
const int PIN_ECHO = 18;
const int PIN_LED = 2;

const uint32_t INTERVAL_MS = 1000;
const int PINGS = 5;
const int MIN_VALID_PINGS = 3;
const uint32_t PING_GAP_MS = 60;         // JSN-SR04T needs ~50 ms between pings
const uint32_t ECHO_TIMEOUT_US = 30000;  // ~5 m round trip
const float MIN_CM = 20.0f;              // blind zone
const float MAX_CM = 600.0f;

struct Record {
  uint32_t sample;
  int64_t acquiredMs;
  float distance;
  bool ok;
};

const int QUEUE_LEN = 120;  // two minutes of readings if the Wi-Fi drops
Record queue[QUEUE_LEN];
int qHead = 0, qCount = 0;

String sessionId;
int64_t clockOffsetMs = 0;
uint32_t nextSample = 1;
uint32_t nextDue = 0;

// ---------------------------------------------------------------- sensor
float pingOnce() {
  digitalWrite(PIN_TRIG, LOW);
  delayMicroseconds(4);
  digitalWrite(PIN_TRIG, HIGH);
  delayMicroseconds(20);
  digitalWrite(PIN_TRIG, LOW);
  unsigned long us = pulseIn(PIN_ECHO, HIGH, ECHO_TIMEOUT_US);
  if (us == 0) return NAN;
  float cm = us * 0.0343f / 2.0f;  // speed of sound at ~20 °C
  if (cm < MIN_CM || cm > MAX_CM) return NAN;
  return cm;
}

bool measure(float &out) {
  float v[PINGS];
  int n = 0;
  for (int i = 0; i < PINGS; i++) {
    float d = pingOnce();
    if (!isnan(d)) v[n++] = d;
    if (i < PINGS - 1) delay(PING_GAP_MS);
  }
  if (n < MIN_VALID_PINGS) return false;
  for (int i = 1; i < n; i++) {  // insertion sort, n <= 5
    float x = v[i];
    int j = i - 1;
    while (j >= 0 && v[j] > x) { v[j + 1] = v[j]; j--; }
    v[j + 1] = x;
  }
  float med = (n % 2) ? v[n / 2] : (v[n / 2 - 1] + v[n / 2]) / 2.0f;
  out = roundf(med * 10.0f) / 10.0f;
  return true;
}

// ---------------------------------------------------------------- tiny JSON helpers
String jsonString(const String &body, const char *key) {
  String k = String("\"") + key + "\":\"";
  int i = body.indexOf(k);
  if (i < 0) return "";
  i += k.length();
  int j = body.indexOf('"', i);
  return j < 0 ? "" : body.substring(i, j);
}

int64_t jsonInt64(const String &body, const char *key) {
  String k = String("\"") + key + "\":";
  int i = body.indexOf(k);
  if (i < 0) return -1;
  i += k.length();
  int64_t v = 0;
  while (i < (int)body.length() && isDigit(body[i])) v = v * 10 + (body[i++] - '0');
  return v;
}

// ---------------------------------------------------------------- network
int post(const String &path, const String &payload, String *response) {
  HTTPClient http;
  http.setTimeout(3000);
  http.begin(String(SERVER_URL) + path);
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-Id", DEVICE_ID);
  http.addHeader("X-Device-Key", DEVICE_KEY);
  int code = http.POST(payload);
  if (response && code > 0) *response = http.getString();
  http.end();
  return code;
}

void ensureWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 8000) {
    digitalWrite(PIN_LED, !digitalRead(PIN_LED));
    delay(200);
  }
  digitalWrite(PIN_LED, WiFi.status() == WL_CONNECTED);
}

bool startSession() {
  String body;
  uint32_t sent = millis();
  int code = post("/api/v1/sessions", "{\"note\":\"ESP32 node\"}", &body);
  if (code != 201) {
    Serial.printf("session start failed: %d\n", code);
    return false;
  }
  uint32_t rtt = millis() - sent;
  sessionId = jsonString(body, "session_id");
  int64_t serverMs = jsonInt64(body, "server_time_ms");
  clockOffsetMs = serverMs + rtt / 2 - (int64_t)millis();
  nextSample = 1;
  qHead = qCount = 0;
  Serial.printf("session %s started\n", sessionId.c_str());
  return sessionId.length() > 0;
}

String recordJson(const Record &r) {
  char at[24];
  snprintf(at, sizeof at, "%lld", (long long)r.acquiredMs);
  String s = "{\"session_id\":\"" + sessionId + "\",\"sample_id\":" + String(r.sample) +
             ",\"acquired_at_ms\":" + at + ",\"distance_cm\":";
  if (r.ok) {
    char d[12];
    snprintf(d, sizeof d, "%.1f", r.distance);
    s += d;
    s += ",\"sensor_status\":\"ok\"}";
  } else {
    s += "null,\"sensor_status\":\"timeout\"}";  // F3: honest failure, never zero
  }
  return s;
}

void enqueue(const Record &r) {
  if (qCount == QUEUE_LEN) {  // full: drop the oldest; the server will see a gap (F12)
    qHead = (qHead + 1) % QUEUE_LEN;
    qCount--;
  }
  queue[(qHead + qCount) % QUEUE_LEN] = r;
  qCount++;
}

void flushQueue(int maxSends) {
  while (qCount > 0 && maxSends-- > 0) {
    const Record &r = queue[qHead];
    int code = post("/api/v1/readings", recordJson(r), nullptr);
    if (code == 201 || code == 200) {  // created or duplicate acknowledged
      qHead = (qHead + 1) % QUEUE_LEN;
      qCount--;
    } else if (code == 409 || code == 404) {  // session closed or unknown: start again
      sessionId = "";
      qHead = qCount = 0;
      return;
    } else if (code == 400) {  // the server will never accept this record
      qHead = (qHead + 1) % QUEUE_LEN;
      qCount--;
    } else {
      return;  // network error or 401: keep it and retry later with the same sample id
    }
  }
}

// ---------------------------------------------------------------- main
void setup() {
  Serial.begin(115200);
  pinMode(PIN_TRIG, OUTPUT);
  pinMode(PIN_ECHO, INPUT);
  pinMode(PIN_LED, OUTPUT);
  digitalWrite(PIN_TRIG, LOW);
  ensureWifi();
  nextDue = millis();
}

void loop() {
  ensureWifi();
  if (sessionId.length() == 0) {
    if (WiFi.status() != WL_CONNECTED || !startSession()) {
      delay(1000);
      return;
    }
    nextDue = millis();
  }
  uint32_t now = millis();
  if ((int32_t)(now - nextDue) >= 0) {
    nextDue += INTERVAL_MS;
    if ((int32_t)(now - nextDue) > (int32_t)INTERVAL_MS) nextDue = now + INTERVAL_MS;  // after a long stall
    Record r;
    r.sample = nextSample++;
    r.acquiredMs = clockOffsetMs + (int64_t)now;
    r.ok = measure(r.distance);
    enqueue(r);
  }
  if (WiFi.status() == WL_CONNECTED) flushQueue(3);
}
