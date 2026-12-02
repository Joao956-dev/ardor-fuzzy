"""Servidor HTTP local, ponte Serial USB, automacao industrial e seguranca para o ARDOR (EC-2023)."""
from __future__ import annotations

import argparse
from collections import deque
import csv
from datetime import datetime, timedelta, timezone
import hmac
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import serial  # type: ignore
    import serial.tools.list_ports  # type: ignore

    HAS_PYSERIAL = True
except ImportError:
    serial = None  # type: ignore
    HAS_PYSERIAL = False

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(BASE_DIR, "web")
DADOS_DIR = os.path.join(BASE_DIR, "dados")
CODIGO_DIR = os.path.join(BASE_DIR, "codigo")
HACKATHON_DIR = os.path.join(BASE_DIR, "hackathon")

for _p in (CODIGO_DIR, HACKATHON_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ardor as A  # noqa: E402
from ml_model import MLPredictor, WEIGHTS_PATH  # noqa: E402

BELEM_TZ = timezone(timedelta(hours=-3))
OPEN_METEO_QUERY = "latitude=-5.37&longitude=-49.12&timezone=America%2FBelem"
AQ_URL = f"https://air-quality-api.open-meteo.com/v1/air-quality?{OPEN_METEO_QUERY}&hourly=pm2_5&forecast_days=3&past_days=1"
WX_URL = f"https://api.open-meteo.com/v1/forecast?{OPEN_METEO_QUERY}&hourly=temperature_2m,relative_humidity_2m&forecast_days=3&past_days=1"

PACKET_RE = re.compile(r"^(DATA:T=(-?\d+(?:\.\d+)?),U=(-?\d+(?:\.\d+)?)),CHK=([0-9A-Fa-f]{2})$")
THRESHOLDS = [25.0, 45.0, 65.0, 82.0]
LEVEL_NAMES = ["Liberado", "Atencao", "Reduzir", "Evitar", "Suspender"]
MIN_TEMP_C, MAX_TEMP_C = -5.0, 65.0
MIN_RH, MAX_RH = 0.0, 100.0
DEFAULT_PIN = os.environ.get("ARDOR_PIN", "2023")


def xor_checksum(payload: str) -> str:
    """Calcula XOR de 8 bits em hexadecimal maiusculo sobre os bytes ASCII do payload."""
    acc = 0
    for ch in payload.encode("ascii", errors="strict"):
        acc ^= ch
    return f"{acc:02X}"


def format_packet(temp_c: float, rh: float) -> str:
    """Formata um pacote no protocolo do microcontrolador com checksum valido."""
    body = f"DATA:T={temp_c:.1f},U={rh:.1f}"
    return f"{body},CHK={xor_checksum(body)}"


def actuator_state_for_level(level: int) -> dict:
    """Mapeia o nivel ARDOR (0..4) para o semaforo de 3 LEDs + buzzer/rele."""
    level = max(0, min(4, int(level)))
    if level == 0:
        led = "verde"
        buzzer = "OFF"
        relay = False
    elif level in (1, 2):
        led = "amarelo"
        buzzer = "OFF"
        relay = False
    elif level == 3:
        led = "vermelho"
        buzzer = "BIPE"
        relay = True
    else:
        led = "vermelho"
        buzzer = "CONTINUO"
        relay = True
    return {
        "level": level,
        "label": LEVEL_NAMES[level],
        "leds": {
            "green": led == "verde",
            "yellow": led == "amarelo",
            "red": led == "vermelho",
        },
        "active_led": led,
        "buzzer": buzzer,
        "relay": relay,
    }


def _now_belem() -> datetime:
    return datetime.now(BELEM_TZ)


def _fetch_json(url: str, timeout: int = 8) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "ARDOR-Bridge/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _build_hourly_series(aq: dict, wx: dict) -> list[dict]:
    """Alinha AQ e WX e calcula PM2.5 media movel 24h (igual a web/template.html)."""
    aq_h = aq.get("hourly", {})
    wx_h = wx.get("hourly", {})
    t_aq = aq_h.get("time", [])
    pm_vals = aq_h.get("pm2_5", [])
    idx_by_t = {t: i for i, t in enumerate(t_aq)}
    rows = []
    for i, t_str in enumerate(wx_h.get("time", [])):
        k = idx_by_t.get(t_str)
        if k is None:
            continue
        win = [v for v in pm_vals[max(0, k - 23) : k + 1] if v is not None]
        temp = wx_h.get("temperature_2m", [])[i]
        rh = wx_h.get("relative_humidity_2m", [])[i]
        if not win or temp is None or rh is None:
            continue
        rows.append(
            {
                "t": t_str,
                "T": float(temp),
                "U": float(rh),
                "pm24": float(sum(win) / len(win)),
            }
        )
    return rows


class ArdorBridgeState:
    """Estado central thread-safe integrando Serial, Seguranca, Automacao, Fuzzy e ML."""

    def __init__(self, pin: str = DEFAULT_PIN):
        self.lock = threading.RLock()
        self.pin = str(pin)
        self.predictor = MLPredictor.load(WEIGHTS_PATH)

        # Configuracao de fonte de dados
        self.source_mode = "virtual"  # virtual | serial | api
        self.serial_port: str | None = None
        self.serial_baud = 115200
        self.serial_connected = False
        self.serial_conn = None
        self.serial_error: str | None = None

        # Ajustes do hardware virtual (para demonstracao ao vivo)
        self.virtual_bias_t = 0.0
        self.virtual_bias_u = 0.0

        # Clima externo (PM2.5 e fallback T/U)
        self.pm_source = "snapshot"
        self.snapshot_quando = "02/12/2026"
        self.hourly_rows: list[dict] = []
        self.last_weather_sync: str | None = None
        self._load_snapshot_locked()

        # Ultimo estado seguro do sensor
        base_row = self._current_weather_row_locked()
        self.last_valid_temp = round(base_row["T"], 1)
        self.last_valid_rh = round(base_row["U"], 1)
        self.last_valid_pm24 = round(base_row["pm24"], 1)
        self.last_valid_ts = time.monotonic()
        self.last_valid_iso = _now_belem().isoformat(timespec="seconds")
        self.last_valid_packet = format_packet(self.last_valid_temp, self.last_valid_rh)
        self.sensor_origin_label = "Hardware Virtual"
        self._rate_baseline_ready = True

        # Perfil padrao da avaliacao (crianca em ed. fisica, alinhado ao template.html)
        self.default_vuln = 5.0
        self.default_esforco = 5.5

        # Automacao industrial (histerese + debounce + override)
        self.control_mode = "AUTO"  # AUTO | MANUAL
        self.manual_level = 0
        self.hysteresis_margin = 3.0
        self.debounce_cycles = 2
        self.active_level = 0
        self.pending_level: int | None = None
        self.pending_count = 0
        self.last_cmd_sent = "CMD:NIVEL=0,MODE=AUTO"
        self.last_cmd_ts = 0.0
        self.actuation_history: deque[dict] = deque(maxlen=120)

        # Seguranca de sistemas (contadores + auditoria)
        self.stats = {
            "packets_valid": 0,
            "packets_rejected": 0,
            "checksum_errors": 0,
            "range_errors": 0,
            "spike_errors": 0,
            "format_errors": 0,
            "auth_failures": 0,
            "override_actions": 0,
        }
        self.audit_log: deque[dict] = deque(maxlen=200)
        self.session_history: deque[dict] = deque(maxlen=360)

        # Inicializa estado fuzzy/automacao/historico com leitura inicial
        self._evaluate_and_step_locked(record_history=True)
        self._log_event_locked(
            "INFO",
            "SISTEMA_INICIADO",
            f"Bridge ARDOR iniciada em modo {self.source_mode}; pyserial={'ok' if HAS_PYSERIAL else 'ausente'}.",
        )

    def _load_snapshot_locked(self) -> None:
        meta_path = os.path.join(DADOS_DIR, "prev_meta.json")
        if os.path.exists(meta_path):
            with open(meta_path, encoding="utf-8") as fh:
                self.snapshot_quando = json.load(fh).get("quando", self.snapshot_quando)
        with open(os.path.join(DADOS_DIR, "prev_aq.json"), encoding="utf-8") as fh:
            aq = json.load(fh)
        with open(os.path.join(DADOS_DIR, "prev_wx.json"), encoding="utf-8") as fh:
            wx = json.load(fh)
        self.hourly_rows = _build_hourly_series(aq, wx)
        self.pm_source = "snapshot"

    def refresh_weather_from_api(self) -> bool:
        """Tenta atualizar PM2.5 e previsao da Open-Meteo mantendo fallback offline."""
        try:
            aq = _fetch_json(AQ_URL)
            wx = _fetch_json(WX_URL)
            rows = _build_hourly_series(aq, wx)
            if not rows:
                raise ValueError("Serie vazia")
            with self.lock:
                self.hourly_rows = rows
                self.pm_source = "api_live"
                self.last_weather_sync = _now_belem().isoformat(timespec="seconds")
                if self.source_mode == "api":
                    cur = self._current_weather_row_locked()
                    self.last_valid_temp = round(cur["T"], 1)
                    self.last_valid_rh = round(cur["U"], 1)
                    self.last_valid_pm24 = round(cur["pm24"], 1)
                    self.last_valid_iso = _now_belem().isoformat(timespec="seconds")
                    self._evaluate_and_step_locked(record_history=True)
            return True
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            with self.lock:
                if self.pm_source != "api_live":
                    self.pm_source = "snapshot"
            return False

    def _current_weather_index_locked(self) -> int:
        if not self.hourly_rows:
            return 0
        now_key = _now_belem().strftime("%Y-%m-%dT%H:00")
        for i, row in enumerate(self.hourly_rows):
            if row["t"] >= now_key:
                return i
        return max(0, len(self.hourly_rows) - 1)

    def _current_weather_row_locked(self) -> dict:
        if not self.hourly_rows:
            return {"t": _now_belem().strftime("%Y-%m-%dT%H:00"), "T": 31.0, "U": 65.0, "pm24": 18.0}
        return self.hourly_rows[self._current_weather_index_locked()]

    def _lags_from_weather_locked(self) -> dict:
        if not self.hourly_rows:
            return {}
        idx = self._current_weather_index_locked()

        def at(offset: int) -> dict:
            return self.hourly_rows[max(0, min(len(self.hourly_rows) - 1, idx - offset))]

        r1, r2, r3 = at(1), at(2), at(3)
        c1 = A.FIS2.inferir({"PM25": r1["pm24"], "calor": A.FIS1.inferir({"T": r1["T"], "UR": r1["U"]})})
        c3 = A.FIS2.inferir({"PM25": r3["pm24"], "calor": A.FIS1.inferir({"T": r3["T"], "UR": r3["U"]})})
        lags = {
            "T_lag1": r1["T"],
            "T_lag2": r2["T"],
            "T_lag3": r3["T"],
            "U_lag1": r1["U"],
            "pm24_lag1": r1["pm24"],
            "carga_lag1": float(c1),
            "carga_lag3": float(c3),
        }
        # Se houver leituras recentes da sessao ao vivo, usa a mais recente como T_lag1
        if len(self.session_history) >= 2:
            prev = self.session_history[-2]
            lags["T_lag1"] = prev["T"]
            lags["U_lag1"] = prev["U"]
            lags["carga_lag1"] = prev["carga"]
        return lags

    def _log_event_locked(self, severity: str, event_type: str, detail: str, extra: dict | None = None) -> dict:
        entry = {
            "ts": _now_belem().isoformat(timespec="seconds"),
            "severity": severity,
            "type": event_type,
            "detail": detail,
        }
        if extra:
            entry["meta"] = extra
        self.audit_log.appendleft(entry)
        return entry

    def _target_level_with_hysteresis_locked(self, risco: float) -> int:
        """Calcula nivel alvo aplicando histerese na descida para evitar chatter."""
        cur = self.active_level
        up = int(sum(risco >= th for th in THRESHOLDS))
        if up >= cur:
            return up
        # Para descer, exige que o risco caia abaixo de limiar - hysteresis_margin
        level = cur
        while level > 0:
            lim = THRESHOLDS[level - 1] - self.hysteresis_margin
            if risco < lim:
                level -= 1
            else:
                break
        return level

    def _step_automation_locked(self, risco: float) -> None:
        now_mono = time.monotonic()
        if self.control_mode == "MANUAL":
            desired = self.manual_level
            self.pending_level = None
            self.pending_count = 0
            if desired != self.active_level:
                old = self.active_level
                self.active_level = desired
                self._record_actuation_locked(old, desired, "OVERRIDE_MANUAL", risco)
        else:
            candidate = self._target_level_with_hysteresis_locked(risco)
            if candidate == self.active_level:
                self.pending_level = None
                self.pending_count = 0
            else:
                if self.pending_level == candidate:
                    self.pending_count += 1
                else:
                    self.pending_level = candidate
                    self.pending_count = 1
                if self.pending_count >= self.debounce_cycles:
                    old = self.active_level
                    self.active_level = candidate
                    self.pending_level = None
                    self.pending_count = 0
                    self._record_actuation_locked(old, candidate, "AUTO_HISTERESE_DEBOUNCE", risco)

        cmd = f"CMD:NIVEL={self.active_level},MODE={self.control_mode}"
        if cmd != self.last_cmd_sent or (now_mono - self.last_cmd_ts) >= 5.0:
            self._send_serial_cmd_locked(cmd)

    def _record_actuation_locked(self, prev_lvl: int, new_lvl: int, reason: str, risco: float) -> None:
        act = actuator_state_for_level(new_lvl)
        self.actuation_history.appendleft(
            {
                "ts": _now_belem().isoformat(timespec="seconds"),
                "from_level": prev_lvl,
                "to_level": new_lvl,
                "label": act["label"],
                "led": act["active_led"],
                "buzzer": act["buzzer"],
                "relay": act["relay"],
                "reason": reason,
                "risco": round(risco, 1),
            }
        )

    def _send_serial_cmd_locked(self, cmd: str) -> None:
        self.last_cmd_sent = cmd
        self.last_cmd_ts = time.monotonic()
        if self.serial_connected and self.serial_conn is not None:
            try:
                self.serial_conn.write((cmd + "\n").encode("ascii"))
            except Exception as exc:  # pragma: no cover - hardware real
                self.serial_error = str(exc)
                self._disconnect_serial_locked()
                self._log_event_locked("WARN", "SERIAL_DESCONECTADA", f"Erro ao enviar comando: {exc}")

    def _evaluate_and_step_locked(self, record_history: bool = False) -> dict:
        row = self._current_weather_row_locked()
        self.last_valid_pm24 = round(row["pm24"], 1)
        ev = A.avaliar(
            self.last_valid_temp,
            self.last_valid_rh,
            self.last_valid_pm24,
            self.default_vuln,
            self.default_esforco,
        )
        self._step_automation_locked(ev["risco"])
        ml = self.predictor.predict(
            self.last_valid_temp,
            self.last_valid_rh,
            self.last_valid_pm24,
            ev["carga"],
            _now_belem(),
            lags=self._lags_from_weather_locked(),
        )
        act = actuator_state_for_level(self.active_level)
        if record_history:
            self.session_history.append(
                {
                    "ts": _now_belem().isoformat(timespec="seconds"),
                    "T": round(self.last_valid_temp, 1),
                    "U": round(self.last_valid_rh, 1),
                    "pm24": round(self.last_valid_pm24, 1),
                    "calor": round(ev["calor"], 2),
                    "carga": round(ev["carga"], 1),
                    "risco": round(ev["risco"], 1),
                    "nivel": self.active_level,
                    "source": self.source_mode,
                    "pm_source": self.pm_source,
                    "ml_temp_1h": ml["temp_1h"],
                    "ml_carga_1h": ml["carga_1h"],
                    "anomaly": ml["anomaly"]["status"],
                    "led": act["active_led"],
                    "buzzer": act["buzzer"],
                    "mode": self.control_mode,
                }
            )
        return {"ev": ev, "ml": ml, "act": act}

    def ingest_packet(self, raw_line: str, is_spoof_test: bool = False) -> dict:
        """Valida pacote DATA:T=...,U=...,CHK=XX nas 3 camadas de seguranca."""
        line = raw_line.strip()
        with self.lock:
            m = PACKET_RE.match(line)
            if not m:
                self.stats["packets_rejected"] += 1
                self.stats["format_errors"] += 1
                ev = self._log_event_locked(
                    "ALERT",
                    "FORMATO_INVALIDO",
                    f"Pacote rejeitado por sintaxe invalida: {line[:80]}",
                    {"spoof_test": is_spoof_test},
                )
                return {"accepted": False, "reason": "FORMATO_INVALIDO", "event": ev}

            body, t_str, u_str, chk_hex = m.group(1), m.group(2), m.group(3), m.group(4).upper()
            expected_chk = xor_checksum(body)
            if not hmac.compare_digest(chk_hex, expected_chk):
                self.stats["packets_rejected"] += 1
                self.stats["checksum_errors"] += 1
                ev = self._log_event_locked(
                    "ALERT",
                    "CHECKSUM_INVALIDO",
                    f"Checksum invalido (recebido={chk_hex}, esperado={expected_chk}) em '{line}'.",
                    {"spoof_test": is_spoof_test},
                )
                return {"accepted": False, "reason": "CHECKSUM_INVALIDO", "event": ev}

            temp_c = float(t_str)
            rh = float(u_str)
            if not (MIN_TEMP_C <= temp_c <= MAX_TEMP_C and MIN_RH <= rh <= MAX_RH):
                self.stats["packets_rejected"] += 1
                self.stats["range_errors"] += 1
                ev = self._log_event_locked(
                    "ALERT",
                    "FAIXA_FISICA_INVALIDA",
                    f"Valor fora da faixa fisica segura (T={temp_c:.1f}C, U={rh:.1f}%).",
                    {"spoof_test": is_spoof_test},
                )
                return {"accepted": False, "reason": "FAIXA_FISICA_INVALIDA", "event": ev}

            now_mono = time.monotonic()
            dt = max(0.5, now_mono - self.last_valid_ts)
            if self._rate_baseline_ready and dt < 30.0:
                max_dt_jump = max(4.5, 0.5 * dt)
                if abs(temp_c - self.last_valid_temp) > max_dt_jump or abs(rh - self.last_valid_rh) > 25.0:
                    self.stats["packets_rejected"] += 1
                    self.stats["spike_errors"] += 1
                    ev = self._log_event_locked(
                        "ALERT",
                        "VARIACAO_BRUSCA_SPOOFING",
                        (
                            f"Salto impossivel bloqueado em {dt:.1f}s: "
                            f"T {self.last_valid_temp:.1f}->{temp_c:.1f}C, "
                            f"U {self.last_valid_rh:.1f}->{rh:.1f}%."
                        ),
                        {"spoof_test": is_spoof_test},
                    )
                    return {"accepted": False, "reason": "VARIACAO_BRUSCA_SPOOFING", "event": ev}

            # Pacote autenticado pelo checksum, dentro da faixa fisica e coerente no tempo
            self.last_valid_temp = round(temp_c, 1)
            self.last_valid_rh = round(rh, 1)
            self.last_valid_ts = now_mono
            self.last_valid_iso = _now_belem().isoformat(timespec="seconds")
            self.last_valid_packet = line
            self._rate_baseline_ready = True
            self.stats["packets_valid"] += 1
            self._evaluate_and_step_locked(record_history=True)
            return {"accepted": True, "reason": "OK", "T": self.last_valid_temp, "U": self.last_valid_rh}

    def run_virtual_tick(self) -> None:
        """Gera uma leitura realista no modo virtual/API e passa pelo pipeline de seguranca."""
        with self.lock:
            mode = self.source_mode
            if mode == "serial":
                return
            base = self._current_weather_row_locked()
            if mode == "api":
                t_val = base["T"]
                u_val = base["U"]
                self.sensor_origin_label = "API / Fallback Open-Meteo"
            else:
                # Pequena oscilacao realista + bias de demonstracao suave
                jitter_t = random.uniform(-0.2, 0.2)
                jitter_u = random.uniform(-0.8, 0.8)
                target_t = max(15.0, min(46.0, base["T"] + self.virtual_bias_t + jitter_t))
                target_u = max(12.0, min(99.0, base["U"] + self.virtual_bias_u + jitter_u))
                # Slew-rate suave para respeitar a taxa maxima fisica quando usuario ajusta o bias
                t_val = self.last_valid_temp + max(-1.8, min(1.8, target_t - self.last_valid_temp))
                u_val = self.last_valid_rh + max(-6.0, min(6.0, target_u - self.last_valid_rh))
                self.sensor_origin_label = "Hardware Virtual"
            pkt = format_packet(t_val, u_val)
        self.ingest_packet(pkt)

    def _disconnect_serial_locked(self) -> None:
        if self.serial_conn is not None:
            try:
                self.serial_conn.close()
            except Exception:
                pass
        self.serial_conn = None
        self.serial_connected = False

    def list_serial_ports(self) -> dict:
        ports = []
        if HAS_PYSERIAL:
            for p in serial.tools.list_ports.comports():
                ports.append({"device": p.device, "description": p.description, "hwid": p.hwid})
        return {
            "pyserial_available": HAS_PYSERIAL,
            "ports": ports,
            "connected_port": self.serial_port if self.serial_connected else None,
        }

    def set_source(
        self,
        mode: str,
        port: str | None = None,
        bias_t: float | None = None,
        bias_u: float | None = None,
    ) -> tuple[int, dict]:
        with self.lock:
            if bias_t is not None:
                self.virtual_bias_t = max(-15.0, min(15.0, float(bias_t)))
            if bias_u is not None:
                self.virtual_bias_u = max(-40.0, min(40.0, float(bias_u)))

            if mode not in ("virtual", "serial", "api"):
                return 400, {"ok": False, "error": "Modo invalido. Use virtual, serial ou api."}

            if mode == "serial":
                if not HAS_PYSERIAL:
                    return 400, {"ok": False, "error": "pyserial nao esta instalado neste ambiente."}
                target_port = port or self.serial_port
                if not target_port:
                    return 400, {"ok": False, "error": "Informe a porta COM para conectar."}
                self._disconnect_serial_locked()
                try:
                    self.serial_conn = serial.Serial(target_port, self.serial_baud, timeout=0.5)
                    self.serial_port = target_port
                    self.serial_connected = True
                    self.serial_error = None
                    self.source_mode = "serial"
                    self.sensor_origin_label = f"Sensor Fisico ({target_port})"
                    self._rate_baseline_ready = False
                    self._log_event_locked("INFO", "FONTE_ALTERADA", f"Conectado ao sensor serial {target_port}.")
                    self._send_serial_cmd_locked(f"CMD:NIVEL={self.active_level},MODE={self.control_mode}")
                except Exception as exc:
                    self.serial_error = str(exc)
                    self._disconnect_serial_locked()
                    self.source_mode = "virtual"
                    self.sensor_origin_label = "Hardware Virtual"
                    self._log_event_locked("WARN", "SERIAL_ERRO", f"Falha ao abrir {target_port}: {exc}")
                    return 400, {"ok": False, "error": f"Nao foi possivel abrir {target_port}: {exc}"}
            else:
                self._disconnect_serial_locked()
                self.source_mode = mode
                self.serial_error = None
                self._rate_baseline_ready = False
                self.sensor_origin_label = "Hardware Virtual" if mode == "virtual" else "API / Fallback Open-Meteo"
                self._log_event_locked("INFO", "FONTE_ALTERADA", f"Origem de T/UR alterada para {self.sensor_origin_label}.")
                if mode == "api":
                    cur = self._current_weather_row_locked()
                    self.last_valid_temp = round(cur["T"], 1)
                    self.last_valid_rh = round(cur["U"], 1)
                    self.last_valid_iso = _now_belem().isoformat(timespec="seconds")
                    self._evaluate_and_step_locked(record_history=True)

            return 200, {"ok": True, "source": self.source_mode, "label": self.sensor_origin_label}

    def apply_override(
        self,
        pin: str,
        mode: str | None = None,
        level: int | None = None,
        hysteresis_margin: float | None = None,
        debounce_cycles: int | None = None,
    ) -> tuple[int, dict]:
        with self.lock:
            if not hmac.compare_digest(str(pin or ""), self.pin):
                self.stats["auth_failures"] += 1
                self._log_event_locked(
                    "ALERT",
                    "AUTH_FALHA",
                    "Tentativa de override/configuracao com PIN invalido.",
                )
                return 403, {"ok": False, "error": "PIN incorreto. Acesso negado."}

            changes = []
            if hysteresis_margin is not None:
                self.hysteresis_margin = max(0.0, min(15.0, float(hysteresis_margin)))
                changes.append(f"histerese={self.hysteresis_margin:.1f}")
            if debounce_cycles is not None:
                self.debounce_cycles = max(1, min(10, int(debounce_cycles)))
                changes.append(f"debounce={self.debounce_cycles}")

            if mode is not None:
                m_up = str(mode).upper()
                if m_up not in ("AUTO", "MANUAL"):
                    return 400, {"ok": False, "error": "Mode deve ser AUTO ou MANUAL."}
                self.control_mode = m_up
                if m_up == "MANUAL":
                    if level is None:
                        level = self.active_level
                    self.manual_level = max(0, min(4, int(level)))
                    changes.append(f"MANUAL nivel={self.manual_level}")
                else:
                    changes.append("AUTO")
            elif level is not None and self.control_mode == "MANUAL":
                self.manual_level = max(0, min(4, int(level)))
                changes.append(f"MANUAL nivel={self.manual_level}")

            self.stats["override_actions"] += 1
            self._evaluate_and_step_locked(record_history=False)
            self._log_event_locked(
                "INFO",
                "OVERRIDE_AUTORIZADO",
                "Comando autenticado aplicado: " + (", ".join(changes) if changes else "sem alteracoes"),
            )
            return 200, {
                "ok": True,
                "mode": self.control_mode,
                "active_level": self.active_level,
                "hysteresis_margin": self.hysteresis_margin,
                "debounce_cycles": self.debounce_cycles,
                "actuator": actuator_state_for_level(self.active_level),
            }

    def run_spoof_test(self, attack_type: str = "random") -> dict:
        """Injeta pacote malicioso no validador real para demonstrar bloqueio ao vivo."""
        with self.lock:
            t_cur = self.last_valid_temp
            u_cur = self.last_valid_rh

        if attack_type == "random":
            attack_type = random.choice(["bad_checksum", "impossible_temp", "sudden_spike", "malformed"])

        if attack_type == "bad_checksum":
            body = f"DATA:T={t_cur:.1f},U={u_cur:.1f}"
            bad_chk = f"{(int(xor_checksum(body), 16) ^ 0xFF):02X}"
            pkt = f"{body},CHK={bad_chk}"
            desc = "Checksum XOR adulterado (tampering em transito)"
        elif attack_type == "impossible_temp":
            pkt = format_packet(99.9, 50.0)
            desc = "Temperatura fisicamente impossivel (99.9 C)"
        elif attack_type == "sudden_spike":
            spike_t = 48.0 if t_cur < 38.0 else 12.0
            pkt = format_packet(spike_t, u_cur)
            desc = f"Salto brusco impossivel ({t_cur:.1f} C -> {spike_t:.1f} C)"
        else:
            pkt = "DATA:T=HACKED;DROP_TABLE"
            desc = "Pacote malformado / injecao"

        res = self.ingest_packet(pkt, is_spoof_test=True)
        with self.lock:
            return {
                "ok": True,
                "attack_type": attack_type,
                "description": desc,
                "injected_packet": pkt,
                "blocked": not res["accepted"],
                "reason": res["reason"],
                "preserved_state": {
                    "T": self.last_valid_temp,
                    "U": self.last_valid_rh,
                    "active_level": self.active_level,
                },
                "stats": dict(self.stats),
                "event": res.get("event"),
            }

    def snapshot_live(self, vuln: float | None = None, esforco: float | None = None) -> dict:
        with self.lock:
            v = self.default_vuln if vuln is None else max(0.0, min(10.0, float(vuln)))
            e = self.default_esforco if esforco is None else max(0.0, min(10.0, float(esforco)))
            ev = A.avaliar(self.last_valid_temp, self.last_valid_rh, self.last_valid_pm24, v, e)
            hi = A.indice_calor_noaa(self.last_valid_temp, self.last_valid_rh)
            ml = self.predictor.predict(
                self.last_valid_temp,
                self.last_valid_rh,
                self.last_valid_pm24,
                ev["carga"],
                _now_belem(),
                lags=self._lags_from_weather_locked(),
            )
            act = actuator_state_for_level(self.active_level)
            return {
                "ts": _now_belem().isoformat(timespec="seconds"),
                "reading_ts": self.last_valid_iso,
                "source": {
                    "mode": self.source_mode,
                    "sensor_label": self.sensor_origin_label,
                    "serial_port": self.serial_port if self.serial_connected else None,
                    "serial_connected": self.serial_connected,
                    "pyserial_available": HAS_PYSERIAL,
                    "pm_source": self.pm_source,
                    "pm_label": "Open-Meteo ao vivo" if self.pm_source == "api_live" else f"Snapshot offline ({self.snapshot_quando})",
                    "snapshot_quando": self.snapshot_quando,
                    "virtual_bias_t": self.virtual_bias_t,
                    "virtual_bias_u": self.virtual_bias_u,
                },
                "sensors": {
                    "T": self.last_valid_temp,
                    "U": self.last_valid_rh,
                    "pm24": self.last_valid_pm24,
                    "heat_index": round(hi, 1),
                    "last_packet": self.last_valid_packet,
                },
                "ardor": {
                    "calor": round(ev["calor"], 2),
                    "carga": round(ev["carga"], 1),
                    "risco": round(ev["risco"], 1),
                    "rec": ev["rec"],
                    "nivel": A.nivel_risco(ev["risco"]),
                    "vuln": v,
                    "esforco": e,
                },
                "ml": ml,
                "automation": {
                    "mode": self.control_mode,
                    "active_level": self.active_level,
                    "pending_level": self.pending_level,
                    "pending_count": self.pending_count,
                    "hysteresis_margin": self.hysteresis_margin,
                    "debounce_cycles": self.debounce_cycles,
                    "last_cmd": self.last_cmd_sent,
                    "actuator": act,
                    "actuation_history": list(self.actuation_history)[:15],
                },
                "security": {
                    "stats": dict(self.stats),
                    "recent_events": list(self.audit_log)[:20],
                },
                "history": list(self.session_history)[-90:],
            }

    def audit_payload(self) -> dict:
        with self.lock:
            return {
                "stats": dict(self.stats),
                "events": list(self.audit_log),
                "actuation_history": list(self.actuation_history),
            }

    def export_payload(self, fmt: str) -> tuple[str, str, bytes]:
        with self.lock:
            history = list(self.session_history)
            audit = list(self.audit_log)
            actuations = list(self.actuation_history)
            stats = dict(self.stats)
            ml_metrics = self.predictor.metrics

        stamp = _now_belem().strftime("%Y%m%d_%H%M%S")
        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                [
                    "timestamp",
                    "temp_c",
                    "umidade_pct",
                    "pm25_24h",
                    "estresse_termico",
                    "carga_ambiental",
                    "risco_ardor",
                    "nivel_atuador",
                    "led",
                    "buzzer",
                    "modo_controle",
                    "origem_tu",
                    "origem_pm",
                    "ml_temp_1h",
                    "ml_carga_1h",
                    "anomalia_ml",
                ]
            )
            for row in history:
                writer.writerow(
                    [
                        row["ts"],
                        row["T"],
                        row["U"],
                        row["pm24"],
                        row["calor"],
                        row["carga"],
                        row["risco"],
                        row["nivel"],
                        row["led"],
                        row["buzzer"],
                        row["mode"],
                        row["source"],
                        row["pm_source"],
                        row["ml_temp_1h"],
                        row["ml_carga_1h"],
                        row["anomaly"],
                    ]
                )
            data = ("\ufeff" + buf.getvalue()).encode("utf-8")
            return f"ardor_evidencias_{stamp}.csv", "text/csv; charset=utf-8", data

        body = {
            "exported_at": _now_belem().isoformat(timespec="seconds"),
            "ml_validation_metrics_2024": ml_metrics,
            "security_stats": stats,
            "session_readings": history,
            "actuation_history": actuations,
            "security_audit_log": audit,
        }
        return (
            f"ardor_evidencias_{stamp}.json",
            "application/json; charset=utf-8",
            json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8"),
        )


def _serial_reader_loop(state: ArdorBridgeState, stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        conn = None
        with state.lock:
            if state.source_mode == "serial" and state.serial_connected and state.serial_conn is not None:
                conn = state.serial_conn
        if conn is None:
            stop_event.wait(0.3)
            continue
        try:
            raw = conn.readline()
            if not raw:
                continue
            line = raw.decode("ascii", errors="ignore").strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("DATA:"):
                state.ingest_packet(line)
        except Exception as exc:
            with state.lock:
                state.serial_error = str(exc)
                state._disconnect_serial_locked()
                state.source_mode = "virtual"
                state.sensor_origin_label = "Hardware Virtual"
                state._log_event_locked("WARN", "SERIAL_ERRO", f"Leitura serial interrompida ({exc}); voltando para Hardware Virtual.")
            stop_event.wait(0.5)


def _virtual_and_weather_loop(state: ArdorBridgeState, stop_event: threading.Event) -> None:
    last_wx = 0.0
    while not stop_event.is_set():
        now = time.monotonic()
        if (now - last_wx) >= 600.0:
            state.refresh_weather_from_api()
            last_wx = time.monotonic()
        state.run_virtual_tick()
        stop_event.wait(2.0)


def make_handler(state: ArdorBridgeState):
    class ArdorHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=WEB_DIR, **kwargs)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def end_headers(self) -> None:
            # página e imagens: o navegador sempre confere a versão nova (evita a página antiga em cache)
            if not self.path.startswith("/api/"):
                self.send_header("Cache-Control", "no-cache")
            super().end_headers()

        def _send_json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 65536)).decode("utf-8")
            return json.loads(raw) if raw.strip() else {}

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path == "/api/live":
                vuln = float(qs["vuln"][0]) if "vuln" in qs else None
                esf = float(qs["esforco"][0]) if "esforco" in qs else None
                self._send_json(HTTPStatus.OK, state.snapshot_live(vuln=vuln, esforco=esf))
                return
            if path == "/api/ports":
                self._send_json(HTTPStatus.OK, state.list_serial_ports())
                return
            if path == "/api/audit":
                self._send_json(HTTPStatus.OK, state.audit_payload())
                return
            if path == "/api/export":
                fmt = (qs.get("format", ["json"])[0] or "json").lower()
                if fmt not in ("csv", "json"):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Formato deve ser csv ou json."})
                    return
                filename, ctype, data = state.export_payload(fmt)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/":
                self.path = "/index.html"
            super().do_GET()

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
            except (ValueError, UnicodeDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "JSON invalido."})
                return

            if path == "/api/source":
                code, res = state.set_source(
                    mode=str(body.get("mode", "virtual")),
                    port=body.get("port"),
                    bias_t=body.get("bias_t"),
                    bias_u=body.get("bias_u"),
                )
                self._send_json(code, res)
                return

            if path == "/api/override":
                code, res = state.apply_override(
                    pin=str(body.get("pin", "")),
                    mode=body.get("mode"),
                    level=body.get("level"),
                    hysteresis_margin=body.get("hysteresis_margin"),
                    debounce_cycles=body.get("debounce_cycles"),
                )
                self._send_json(code, res)
                return

            if path == "/api/spoof-test":
                attack = str(body.get("attack", "random"))
                self._send_json(HTTPStatus.OK, state.run_spoof_test(attack_type=attack))
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Endpoint nao encontrado."})

    return ArdorHandler


def run_server(host: str = "127.0.0.1", port: int = 8000, pin: str = DEFAULT_PIN) -> None:
    state = ArdorBridgeState(pin=pin)
    stop_event = threading.Event()
    t_serial = threading.Thread(target=_serial_reader_loop, args=(state, stop_event), daemon=True)
    t_worker = threading.Thread(target=_virtual_and_weather_loop, args=(state, stop_event), daemon=True)
    t_serial.start()
    t_worker.start()

    server = ThreadingHTTPServer((host, port), make_handler(state))
    print(f"ARDOR Bridge EC-2023 rodando em http://{host}:{port}/")
    print(f"PIN padrao de Override Manual: {pin} (configure via ARDOR_PIN)")
    print(f"Hardware Serial: {'pyserial disponivel' if HAS_PYSERIAL else 'pyserial ausente -> Hardware Virtual ativo'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando servidor ARDOR...")
    finally:
        stop_event.set()
        server.shutdown()
        server.server_close()
        with state.lock:
            state._disconnect_serial_locked()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Servidor local ARDOR EC-2023")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--pin", default=DEFAULT_PIN)
    args = parser.parse_args()
    run_server(host=args.host, port=args.port, pin=args.pin)
