#include <DHT.h>

// ================= PIN CONFIGURATION =================
#define WATER_SENSOR_PIN A0
#define DHT_PIN 2
#define DHT_TYPE DHT11

#define TRIG_PIN 3
#define ECHO_PIN 4

// ================= TANK CONFIGURATION =================
// Adjust these values to match your water tank.
const float TANK_HEIGHT_CM = 15.0;
const float TANK_CAPACITY_LITRES = 1.0;

// ================= SENSOR SETUP =================
DHT dht(DHT_PIN, DHT_TYPE);

// ================= TIMING =================
unsigned long previousMillis = 0;
const unsigned long INTERVAL_MS = 2000;

// ================= ULTRASONIC FUNCTION =================
float readDistanceCM() {
  digitalWrite(TRIG_PIN, LOW);
  delayMicroseconds(2);

  digitalWrite(TRIG_PIN, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG_PIN, LOW);

  unsigned long duration = pulseIn(ECHO_PIN, HIGH, 30000);

  if (duration == 0) {
    return -1;
  }

  return duration * 0.0343 / 2.0;
}

// ================= SETUP =================
void setup() {
  Serial.begin(9600);

  pinMode(WATER_SENSOR_PIN, INPUT);
  pinMode(TRIG_PIN, OUTPUT);
  pinMode(ECHO_PIN, INPUT);

  dht.begin();

  Serial.println("==================================");
  Serial.println("       FUELSENSE MONITOR");
  Serial.println("==================================");
  Serial.println("Monitoring water tank prototype...");
  Serial.println();
}

// ================= MAIN LOOP =================
void loop() {
  unsigned long currentMillis = millis();

  if (currentMillis - previousMillis >= INTERVAL_MS) {
    previousMillis = currentMillis;

    // 1. Read the water-level sensor
    int waterSensorRaw = analogRead(WATER_SENSOR_PIN);

    // 2. Read DHT11
    float temperature = dht.readTemperature();
    float humidity = dht.readHumidity();

    // 3. Read ultrasonic distance
    float distance = readDistanceCM();

    // 4. Calculate tank level and estimated volume
    float waterDepth = 0;
    float percentageFull = 0;
    float volumeLitres = 0;

    if (distance >= 0 && distance <= TANK_HEIGHT_CM) {
      waterDepth = TANK_HEIGHT_CM - distance;

      percentageFull =
          (waterDepth / TANK_HEIGHT_CM) * 100.0;

      percentageFull = constrain(percentageFull, 0, 100);

      volumeLitres =
          (percentageFull / 100.0) * TANK_CAPACITY_LITRES;
    }

    // 5. Display readings
    Serial.println("----------------------------------");

    Serial.print("Water Sensor Raw: ");
    Serial.println(waterSensorRaw);

    Serial.print("Temperature: ");
    if (isnan(temperature)) {
      Serial.println("Sensor Error");
    } else {
      Serial.print(temperature);
      Serial.println(" C");
    }

    Serial.print("Humidity: ");
    if (isnan(humidity)) {
      Serial.println("Sensor Error");
    } else {
      Serial.print(humidity);
      Serial.println(" %");
    }

    Serial.print("Ultrasonic Distance: ");
    if (distance < 0) {
      Serial.println("No valid reading");
      Serial.println("Tank calculations unavailable");
    } else if (distance > TANK_HEIGHT_CM) {
      Serial.println(distance);
      Serial.println(" cm - Water level below tank range");
    } else {
      Serial.print(distance);
      Serial.println(" cm");

      Serial.print("Water Depth: ");
      Serial.print(waterDepth);
      Serial.println(" cm");

      Serial.print("Estimated Tank Level: ");
      Serial.print(percentageFull);
      Serial.println(" %");

      Serial.print("Estimated Volume: ");
      Serial.print(volumeLitres);
      Serial.println(" litres");
    }

    Serial.println("----------------------------------");
  }
}