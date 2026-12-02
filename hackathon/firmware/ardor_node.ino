/*
 * ARDOR Node - Firmware Modular (Hackathon EC-2023)
 * Compatibilidade: Arduino Uno e ESP32
 * Protocolo Serial (115200 baud):
 *   TX -> DATA:T=31.4,U=68.2,CHK=XX\n   (XOR 8-bit em hex maiusculo antes de ",CHK=")
 *   RX <- CMD:NIVEL=<0..4>,MODE=<AUTO|MANUAL>\n
 */

// ==================== 1. SELECIONE A PLACA (descomente apenas 1) ====================
#define BOARD_UNO
// #define BOARD_ESP32

// ==================== 2. SELECIONE O SENSOR (descomente apenas 1) ====================
#define SENSOR_DHT22
// #define SENSOR_DHT11
// #define SENSOR_BME280

// Se usar modulo de rele ativo em nivel baixo (maioria das placas azuis), deixe 1
#define RELAY_ACTIVE_LOW 1

// ==================== MAPEAMENTO DE PINOS ====================
#if defined(BOARD_ESP32)
  #define PIN_DHT     4
  #define PIN_LED_G   16
  #define PIN_LED_Y   17
  #define PIN_LED_R   18
  #define PIN_BUZZER  19
  #define PIN_RELAY   23
#elif defined(BOARD_UNO)
  #define PIN_DHT     2
  #define PIN_LED_G   8
  #define PIN_LED_Y   9
  #define PIN_LED_R   10
  #define PIN_BUZZER  11
  #define PIN_RELAY   12
#else
  #error "Defina BOARD_UNO ou BOARD_ESP32 no topo do sketch."
#endif

// ==================== BIBLIOTECAS DO SENSOR ====================
#if defined(SENSOR_BME280)
  #include <Wire.h>
  #include <Adafruit_Sensor.h>
  #include <Adafruit_BME280.h>
  Adafruit_BME280 bme;
#elif defined(SENSOR_DHT22)
  #include <DHT.h>
  #define DHTTYPE DHT22
  DHT dht(PIN_DHT, DHTTYPE);
#elif defined(SENSOR_DHT11)
  #include <DHT.h>
  #define DHTTYPE DHT11
  DHT dht(PIN_DHT, DHTTYPE);
#else
  #error "Defina SENSOR_DHT22, SENSOR_DHT11 ou SENSOR_BME280."
#endif

// ==================== ESTADO E TEMPORIZADORES ====================
const unsigned long SAMPLE_INTERVAL_MS = 2000UL;
const unsigned long BEEP_INTERVAL_MS   = 350UL;

unsigned long lastSampleMs = 0;
unsigned long lastBeepMs   = 0;
bool beepState             = false;
int currentLevel           = 0;

char rxBuf[64];
uint8_t rxIdx = 0;

uint8_t calcXorChecksum(const char *str) {
  uint8_t chk = 0;
  while (*str) {
    chk ^= (uint8_t)(*str++);
  }
  return chk;
}

void setRelay(bool on) {
#if RELAY_ACTIVE_LOW
  digitalWrite(PIN_RELAY, on ? LOW : HIGH);
#else
  digitalWrite(PIN_RELAY, on ? HIGH : LOW);
#endif
}

void applyActuators(int level) {
  if (level < 0) level = 0;
  if (level > 4) level = 4;
  currentLevel = level;

  digitalWrite(PIN_LED_G, level == 0 ? HIGH : LOW);
  digitalWrite(PIN_LED_Y, (level == 1 || level == 2) ? HIGH : LOW);
  digitalWrite(PIN_LED_R, (level >= 3) ? HIGH : LOW);
  setRelay(level >= 3);

  if (level < 3) {
    digitalWrite(PIN_BUZZER, LOW);
    beepState = false;
  } else if (level == 4) {
    digitalWrite(PIN_BUZZER, HIGH); // Alerta critico continuo
  }
}

void processCommand(const char *cmd) {
  const char *pos = strstr(cmd, "NIVEL=");
  if (pos != nullptr) {
    int lvl = atoi(pos + 6);
    if (lvl >= 0 && lvl <= 4) {
      applyActuators(lvl);
    }
  }
}

void pollSerialCommands() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (rxIdx > 0) {
        rxBuf[rxIdx] = '\0';
        processCommand(rxBuf);
        rxIdx = 0;
      }
    } else if (rxIdx < sizeof(rxBuf) - 1) {
      rxBuf[rxIdx++] = c;
    }
  }
}

void readAndPublishSensor() {
  float t = NAN;
  float u = NAN;

#if defined(SENSOR_BME280)
  t = bme.readTemperature();
  u = bme.readHumidity();
#else
  t = dht.readTemperature();
  u = dht.readHumidity();
#endif

  if (isnan(t) || isnan(u)) {
    Serial.println("#ERRO: falha na leitura do sensor");
    return;
  }

  char tStr[12], uStr[12], payload[48];
  dtostrf(t, 1, 1, tStr);
  dtostrf(u, 1, 1, uStr);
  snprintf(payload, sizeof(payload), "DATA:T=%s,U=%s", tStr, uStr);

  uint8_t chk = calcXorChecksum(payload);
  Serial.print(payload);
  Serial.print(",CHK=");
  if (chk < 0x10) Serial.print('0');
  Serial.println(chk, HEX);
}

void updateBuzzerPattern() {
  if (currentLevel == 3) {
    unsigned long now = millis();
    if (now - lastBeepMs >= BEEP_INTERVAL_MS) {
      lastBeepMs = now;
      beepState = !beepState;
      digitalWrite(PIN_BUZZER, beepState ? HIGH : LOW);
    }
  }
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_LED_G, OUTPUT);
  pinMode(PIN_LED_Y, OUTPUT);
  pinMode(PIN_LED_R, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);
  pinMode(PIN_RELAY, OUTPUT);

  applyActuators(0);

#if defined(SENSOR_BME280)
  Wire.begin();
  if (!bme.begin(0x76)) {
    Serial.println("#AVISO: BME280 nao encontrado em 0x76 (tente 0x77)");
  }
#else
  dht.begin();
#endif

  Serial.println("#ARDOR_NODE_PRONTO");
}

void loop() {
  pollSerialCommands();
  updateBuzzerPattern();

  unsigned long now = millis();
  if (now - lastSampleMs >= SAMPLE_INTERVAL_MS) {
    lastSampleMs = now;
    readAndPublishSensor();
  }
}
