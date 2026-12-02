"""Atualiza os snapshots offline da Open-Meteo para Maraba-PA (dados/prev_aq.json, prev_wx.json e prev_meta.json)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import urllib.error
import urllib.request


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DADOS_DIR = os.path.join(BASE_DIR, "dados")
BELEM_TZ = timezone(timedelta(hours=-3))
OPEN_METEO_QUERY = "latitude=-5.37&longitude=-49.12&timezone=America%2FBelem"
AQ_URL = f"https://air-quality-api.open-meteo.com/v1/air-quality?{OPEN_METEO_QUERY}&hourly=pm2_5&forecast_days=3&past_days=1"
WX_URL = f"https://api.open-meteo.com/v1/forecast?{OPEN_METEO_QUERY}&hourly=temperature_2m,relative_humidity_2m&forecast_days=3&past_days=1"


def fetch_json(url: str, timeout: int = 20) -> dict:
    """Busca JSON da URL usando apenas biblioteca padrao."""
    req = urllib.request.Request(url, headers={"User-Agent": "ARDOR-EC2023/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def write_atomic_json(path: str, payload: dict) -> None:
    """Grava JSON de forma atomica via arquivo temporario + os.replace."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(tmp_path, path)


def validate_hourly(data: dict, required_fields: tuple[str, ...]) -> None:
    """Valida a estrutura minima de resposta horaria da Open-Meteo."""
    hourly = data.get("hourly")
    if not isinstance(hourly, dict):
        raise ValueError("Resposta sem objeto 'hourly'")
    times = hourly.get("time")
    if not isinstance(times, list) or not times:
        raise ValueError("Campo 'hourly.time' ausente ou vazio")
    for field in required_fields:
        vals = hourly.get(field)
        if not isinstance(vals, list) or len(vals) != len(times):
            raise ValueError(f"Campo 'hourly.{field}' invalido ou desalinhado")


def update_snapshots() -> dict:
    """Baixa dados atuais da Open-Meteo e atualiza os arquivos offline em dados/."""
    aq = fetch_json(AQ_URL)
    wx = fetch_json(WX_URL)
    validate_hourly(aq, ("pm2_5",))
    validate_hourly(wx, ("temperature_2m", "relative_humidity_2m"))

    now_belem = datetime.now(BELEM_TZ)
    meta = {
        "quando": now_belem.strftime("%d/%m/%Y, %Hh"),
        "iso": now_belem.isoformat(timespec="seconds"),
        "inicio": wx["hourly"]["time"][0],
        "fim": wx["hourly"]["time"][-1],
        "horas_aq": len(aq["hourly"]["time"]),
        "horas_wx": len(wx["hourly"]["time"]),
    }

    write_atomic_json(os.path.join(DADOS_DIR, "prev_aq.json"), aq)
    write_atomic_json(os.path.join(DADOS_DIR, "prev_wx.json"), wx)
    write_atomic_json(os.path.join(DADOS_DIR, "prev_meta.json"), meta)
    return meta


if __name__ == "__main__":
    try:
        resultado = update_snapshots()
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        print(f"ERRO ao atualizar snapshot Open-Meteo: {exc}")
        raise SystemExit(1)
    print(
        f"Snapshot atualizado: {resultado['quando']} | "
        f"janela {resultado['inicio']} -> {resultado['fim']} "
        f"({resultado['horas_wx']}h)"
    )
