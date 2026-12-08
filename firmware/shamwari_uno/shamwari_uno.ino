// Shamwari sensor node for the Arduino Uno: HC-SR04 ultrasonic sensor, resistive
// water-level sensor and DHT11, on the 1 L bench tank.
//
// Built on the verified bench sketch firmware/lesley_test.ino: same pins, same tank
// geometry and the same depth / level / volume arithmetic, so the Serial Monitor shows
// the readings that were validated (9.14 cm -> 5.86 cm -> 39.06 % -> 0.39 litres).
//
// The Uno has no network. It streams over USB serial to the laptop, where
// `python -m nodebridge` (started by start.bat) forwards every reading to the API.
//
// Blueprint mapping (FuelSense.md section 4.1):
//   F1  one reading per second, scheduled on millis() so printing never shifts the grid
//   F2  three pings per sample, median of the valid ones
//   F3  fewer than two valid pings -> distance null + status "timeout", never zero
//   F4  sequence number + millis() on every record (the bridge adds session and wall time)
//   F5  retries live in the bridge, which keeps each sample's sequence number
//   F6  thin edge: the volume printed below is for people at the bench; the server
//       computes its own from the raw distance with the versioned calibration
//
// Wiring (unchanged from the verified test):
//   HC-SR04  VCC 5V, GND, TRIG D3, ECHO D4
//   DHT11    data D2 (with pull-up), VCC 5V, GND
//   Water-level sensor  signal A0, VCC 5V, GND
// Water only: no connection to any vehicle or fuel system.
//
// Serial protocol, 115200 baud, one message per line:
//   @FS {json}*hh   machine message; hh = XOR of every byte of {json}, two hex digits
//   anything else   human-readable text for the Serial Monitor, ignored by the bridge
// Messages: {"type":"boot",...} once after reset, then {"type":"reading",...} each second.
//
// Libraries: "DHT sensor library" and "Adafruit Unified Sensor" (Adafruit).

#include <DHT.h>
#include <avr/wdt.h>
#include <math.h>

#define FIRMWARE_VERSION "shamwari-uno 1.0.0"
#define HUMAN_READABLE 1  // 0 = machine lines only

// ================= PIN CONFIGURATION (as verified) =================
#define WATER_SENSOR_PIN A0
#define DHT_PIN 2
#define DHT_TYPE DHT11
#define TRIG_PIN 3
#define ECHO_PIN 4

// ================= TANK CONFIGURATION (as verified) =================
const float TANK_HEIGHT_CM = 9.0;        // sensor face to tank floor: the final tank reads 9 cm empty
const float TANK_CAPACITY_LITRES = 1.0;  // volume when the depth equals TANK_HEIGHT_CM

// ================= SAMPLING =================
const unsigned long INTERVAL_MS = 1000;      // F1
const uint8_t PINGS = 3;                     // F2
const uint8_t MIN_VALID_PINGS = 2;           // F3
const unsigned long ECHO_TIMEOUT_US = 30000; // ~5 m round trip
const uint8_t PING_GAP_MS = 60;              // HC-SR04 needs ~60 ms between pings
const float MIN_RANGE_CM = 2.0;              // HC-SR04 specification
const float MAX_RANGE_CM = 400.0;
const float CM_PER_US = 0.0343 / 2.0;        // speed of sound at ~20 C, as verified

// ================= BENCH DIAGNOSTICS (not in normal builds) =================
// Build with -DSHAMWARI_DIAG (python -m nodebridge.flash --diag) to exercise the whole
// system on the real board when the sensor is not over water:
//  * a fixed pattern of samples gets a 200 us echo timeout, so the real pulseIn() times
//    out and the sample goes out as "no valid reading": 2 in every 10, plus a run of 4
//    once a minute (longer than the server's 3 s gap limit);
//  * valid echoes are scaled by DIAG_SCALE so a wall ~175 cm away lands inside the tank.
// The boot message says "-diag", so these sessions are never mistaken for tank data.
#ifdef SHAMWARI_DIAG
#define FIRMWARE_SUFFIX "-diag"
const unsigned long DIAG_SHORT_TIMEOUT_US = 200;  // ~3.4 cm round trip
const float DIAG_SCALE = 0.05;                    // 175 cm -> ~8.8 cm
bool diagDropsSample(uint32_t n) {
  uint8_t m = n % 10;
  uint8_t minute = n % 60;
  return m == 7 || m == 8 || (minute >= 40 && minute <= 43);
}
#else
#define FIRMWARE_SUFFIX ""
#endif
unsigned long echoTimeoutUs = ECHO_TIMEOUT_US;

DHT dht(DHT_PIN, DHT_TYPE);
unsigned long nextDueMs = 0;
uint32_t seq = 0;

// ================= MACHINE OUTPUT (checksummed, no heap) =================
uint8_t checksum = 0;

void putRaw(const char *s) {
  for (; *s; s++) {
    checksum ^= (uint8_t)*s;
    Serial.write(*s);
  }
}

void putKey(const char *key) {
  putRaw(",\"");
  putRaw(key);
  putRaw("\":");
}

void putFloat(float v, uint8_t decimals) {
  if (isnan(v)) {
    putRaw("null");
    return;
  }
  char buf[16];
  dtostrf(v, 1, decimals, buf);
  putRaw(buf);
}

void putUnsigned(uint32_t v) {
  char buf[12];
  ultoa(v, buf, 10);
  putRaw(buf);
}

void beginMessage(const char *type) {
  checksum = 0;
  Serial.print(F("@FS "));
  putRaw("{\"type\":\"");
  putRaw(type);
  putRaw("\"");
}

void endMessage() {
  putRaw("}");
  Serial.write('*');
  if (checksum < 0x10) Serial.write('0');
  Serial.println(checksum, HEX);
}

// ================= SENSORS =================
float pingOnceCm() {
  digitalWrite(TRIG_PIN, LOW);
  delayMicroseconds(2);
  digitalWrite(TRIG_PIN, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG_PIN, LOW);
  unsigned long duration = pulseIn(ECHO_PIN, HIGH, echoTimeoutUs);
  if (duration == 0) return NAN;  // no echo
  float cm = duration * CM_PER_US;
  if (cm < MIN_RANGE_CM || cm > MAX_RANGE_CM) return NAN;
  return cm;
}

// Median of the valid pings, or NAN when fewer than MIN_VALID_PINGS answered.
float readDistanceCm(uint8_t &validPings) {
  float v[PINGS];
  validPings = 0;
  for (uint8_t i = 0; i < PINGS; i++) {
    float d = pingOnceCm();
    if (!isnan(d)) v[validPings++] = d;
    if (i < PINGS - 1) delay(PING_GAP_MS);
  }
  if (validPings < MIN_VALID_PINGS) return NAN;
  for (uint8_t i = 1; i < validPings; i++) {  // insertion sort, at most 3 values
    float x = v[i];
    int8_t j = i - 1;
    while (j >= 0 && v[j] > x) {
      v[j + 1] = v[j];
      j--;
    }
    v[j + 1] = x;
  }
  return (validPings % 2) ? v[validPings / 2] : (v[validPings / 2 - 1] + v[validPings / 2]) / 2.0;
}

// ================= HUMAN OUTPUT (as verified, with water-level naming) =================
void printHuman(int waterRaw, float temperature, float humidity, float distance) {
#if HUMAN_READABLE
  // An invalid ultrasonic sample is skipped silently: no error text, no tank figures.
  if (isnan(distance)) return;

  Serial.println(F("----------------------------------"));
  Serial.print(F("Water Sensor Raw: "));
  Serial.println(waterRaw);

  Serial.print(F("Temperature: "));
  if (isnan(temperature)) Serial.println(F("not available"));
  else { Serial.print(temperature); Serial.println(F(" C")); }

  Serial.print(F("Humidity: "));
  if (isnan(humidity)) Serial.println(F("not available"));
  else { Serial.print(humidity); Serial.println(F(" %")); }

  Serial.print(F("Ultrasonic Distance: "));
  Serial.print(distance);
  if (distance > TANK_HEIGHT_CM) {
    Serial.println(F(" cm (water level below the tank range)"));
    return;
  }
  Serial.println(F(" cm"));

  float waterDepth = TANK_HEIGHT_CM - distance;
  float percentageFull = constrain((waterDepth / TANK_HEIGHT_CM) * 100.0, 0, 100);
  float volumeLitres = (percentageFull / 100.0) * TANK_CAPACITY_LITRES;

  Serial.print(F("Water Depth: "));
  Serial.print(waterDepth);
  Serial.println(F(" cm"));
  Serial.print(F("Estimated Tank Level: "));
  Serial.print(percentageFull);
  Serial.println(F(" %"));
  Serial.print(F("Estimated Volume: "));
  Serial.print(volumeLitres);
  Serial.println(F(" litres"));
#endif
}

// ================= SETUP =================
void setup() {
  MCUSR = 0;
  wdt_disable();
  Serial.begin(115200);

  pinMode(WATER_SENSOR_PIN, INPUT);
  pinMode(TRIG_PIN, OUTPUT);
  pinMode(ECHO_PIN, INPUT);
  digitalWrite(TRIG_PIN, LOW);
  dht.begin();

#if HUMAN_READABLE
  Serial.println(F("=================================="));
  Serial.println(F("   SHAMWARI / FUELSENSE UNO NODE"));
  Serial.println(F("=================================="));
  Serial.println(F("Monitoring the water tank prototype..."));
#endif

  beginMessage("boot");
  putKey("fw");
  putRaw("\"" FIRMWARE_VERSION FIRMWARE_SUFFIX "\"");
  putKey("interval_ms");
  putUnsigned(INTERVAL_MS);
  putKey("tank_height_cm");
  putFloat(TANK_HEIGHT_CM, 2);
  putKey("tank_capacity_l");
  putFloat(TANK_CAPACITY_LITRES, 3);
  putKey("pins");
  putRaw("\"trig=D3,echo=D4,dht11=D2,water=A0\"");
  endMessage();

  wdt_enable(WDTO_4S);  // a hung sensor read resets the board instead of freezing it
  nextDueMs = millis();
}

// ================= MAIN LOOP =================
void loop() {
  wdt_reset();
  unsigned long now = millis();
  if ((long)(now - nextDueMs) < 0) return;
  nextDueMs += INTERVAL_MS;
  if ((long)(now - nextDueMs) > (long)INTERVAL_MS) nextDueMs = now + INTERVAL_MS;  // after a stall

  seq++;
  unsigned long acquiredMs = now;
  int waterRaw = analogRead(WATER_SENSOR_PIN);
  float temperature = dht.readTemperature();  // the library caches DHT11 reads for 2 s
  float humidity = dht.readHumidity();
  uint8_t validPings = 0;
#ifdef SHAMWARI_DIAG
  echoTimeoutUs = diagDropsSample(seq) ? DIAG_SHORT_TIMEOUT_US : ECHO_TIMEOUT_US;
#endif
  float distance = readDistanceCm(validPings);
#ifdef SHAMWARI_DIAG
  if (!isnan(distance)) distance *= DIAG_SCALE;
#endif

  beginMessage("reading");
  putKey("seq");
  putUnsigned(seq);
  putKey("ms");
  putUnsigned(acquiredMs);
  putKey("distance_cm");
  putFloat(distance, 3);
  putKey("status");
  putRaw(isnan(distance) ? "\"timeout\"" : "\"ok\"");
  putKey("pings");
  putUnsigned(validPings);
  putKey("water_raw");
  putUnsigned((uint32_t)waterRaw);
  putKey("temperature_c");
  putFloat(temperature, 1);
  putKey("humidity_pct");
  putFloat(humidity, 1);
  endMessage();

  printHuman(waterRaw, temperature, humidity, distance);
}
