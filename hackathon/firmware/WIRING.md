# Pinagem e Montagem — Nó ARDOR (`ardor_node.ino`)

Este guia cobre a ligação elétrica para **Arduino Uno** e **ESP32** a **115200 baud**.
No topo de `ardor_node.ino`, selecione apenas uma placa (`BOARD_UNO` ou `BOARD_ESP32`) e um sensor (`SENSOR_DHT22`, `SENSOR_DHT11` ou `SENSOR_BME280`).

---

## 1. Bibliotecas necessárias (Arduino IDE)

Instale via **Gerenciador de Bibliotecas** (`Ctrl+Shift+I`):
- **Para DHT11 / DHT22:**
  1. `DHT sensor library` (por **Adafruit**)
  2. `Adafruit Unified Sensor` (dependência solicitada pela IDE)
- **Para BME280 (opcional):**
  1. `Adafruit BME280 Library` (por **Adafruit**)
  2. `Adafruit Unified Sensor`

Configuração da Serial: **115200 baud** (`8N1`).

---

## 2. Tabela de Pinagem — Arduino Uno (5 V)

| Componente | Pino no Módulo | Pino no Arduino Uno | Observações |
| :--- | :--- | :--- | :--- |
| **DHT11 / DHT22** | VCC | `5V` | Alimentação 5 V |
| **DHT11 / DHT22** | DATA | `D2` | **Resistor pull-up 10 kΩ** entre `DATA` e `5V` (módulos de 3 pinos em PCB já costumam incluir) |
| **DHT11 / DHT22** | GND | `GND` | Terra comum |
| **BME280 (opcional)** | VCC / GND | `3.3V` / `GND` | Usar 3,3 V nos módulos GY-BME280 |
| **BME280 (opcional)** | SDA / SCL | `A4` / `A5` | Barramento I²C padrão do Uno (endereço `0x76` ou `0x77`) |
| **LED Verde (Nível 0)** | Ânodo (+) | `D8` | **Resistor 220 Ω – 330 Ω** em série até o `GND` |
| **LED Amarelo (Níveis 1–2)** | Ânodo (+) | `D9` | **Resistor 220 Ω – 330 Ω** em série até o `GND` |
| **LED Vermelho (Níveis 3–4)** | Ânodo (+) | `D10` | **Resistor 220 Ω – 330 Ω** em série até o `GND` |
| **Buzzer Ativo (5 V)** | `+` / `-` | `D11` / `GND` | Nível 3 = bipe intermitente · Nível 4 = contínuo |
| **Módulo Relé 1 Canal** | `IN` / `VCC` / `GND` | `D12` / `5V` / `GND` | Acionado nos níveis 3–4 (`RELAY_ACTIVE_LOW 1` para módulos padrão) |

---

## 3. Tabela de Pinagem — ESP32 DevKit v1 (3,3 V)

| Componente | Pino no Módulo | Pino no ESP32 (GPIO) | Observações |
| :--- | :--- | :--- | :--- |
| **DHT11 / DHT22** | VCC | `3V3` | Nunca ligue 5 V direto em GPIO do ESP32 |
| **DHT11 / DHT22** | DATA | `GPIO 4` | **Resistor pull-up 10 kΩ** entre `DATA` e `3V3` |
| **DHT11 / DHT22** | GND | `GND` | Terra comum |
| **BME280 (opcional)** | SDA / SCL | `GPIO 21` / `GPIO 22` | Barramento I²C padrão do ESP32 (`3V3` / `GND`) |
| **LED Verde (Nível 0)** | Ânodo (+) | `GPIO 16` | **Resistor 220 Ω – 330 Ω** em série até o `GND` |
| **LED Amarelo (Níveis 1–2)** | Ânodo (+) | `GPIO 17` | **Resistor 220 Ω – 330 Ω** em série até o `GND` |
| **LED Vermelho (Níveis 3–4)** | Ânodo (+) | `GPIO 18` | **Resistor 220 Ω – 330 Ω** em série até o `GND` |
| **Buzzer (3,3 V)** | `+` / `-` | `GPIO 19` / `GND` | Nível 3 = bipe intermitente · Nível 4 = contínuo |
| **Módulo Relé** | `IN` / `VCC` / `GND` | `GPIO 23` / `VIN (5V)` / `GND` | Se o relé for 5 V, alimente `VCC` no `VIN` e mantenha `IN` no `GPIO 23` |

---

## 4. Protocolo Serial (115200 baud)

- **Telemetria (Placa → PC, a cada 2 s):**
  ```text
  DATA:T=31.4,U=68.2,CHK=2C
  ```
  Onde `CHK` é o XOR de 8 bits (em hexadecimal maiúsculo de 2 dígitos) de todos os bytes ASCII anteriores a `,CHK=`.
- **Comando de Atuação (PC → Placa):**
  ```text
  CMD:NIVEL=3,MODE=AUTO
  ```
  - `NIVEL=0`: LED Verde ON
  - `NIVEL=1` ou `2`: LED Amarelo ON
  - `NIVEL=3`: LED Vermelho ON + Relé ON + Buzzer intermitente (350 ms)
  - `NIVEL=4`: LED Vermelho ON + Relé ON + Buzzer contínuo
