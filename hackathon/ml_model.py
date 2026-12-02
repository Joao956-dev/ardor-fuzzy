"""Modelo leve em NumPy puro para previsao (+1h/+3h) e deteccao de anomalias do ARDOR."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
import os
import sys
import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODIGO_DIR = os.path.join(BASE_DIR, "codigo")
if CODIGO_DIR not in sys.path:
    sys.path.insert(0, CODIGO_DIR)

import ardor as A  # noqa: E402

WEIGHTS_PATH = os.path.join(BASE_DIR, "hackathon", "ml_weights.json")
BELEM_TZ = timezone(timedelta(hours=-3))
LAMBDAS = [0.01, 0.1, 1.0, 10.0, 100.0]

FEATURE_NAMES = [
    "T",
    "U",
    "pm24",
    "carga",
    "T_x_U",
    "T_lag1",
    "T_lag2",
    "T_lag3",
    "dT_1",
    "dT_3",
    "U_lag1",
    "pm24_lag1",
    "carga_lag1",
    "carga_lag3",
    "sin_h1",
    "cos_h1",
    "sin_h2",
    "cos_h2",
    "sin_doy",
    "cos_doy",
]

ANOM_FEATURE_NAMES = [
    "U",
    "sin_h1",
    "cos_h1",
    "sin_h2",
    "cos_h2",
    "sin_doy",
    "cos_doy",
]


def _time_harmonics(dt: datetime) -> tuple[float, float, float, float, float, float]:
    """Calcula harmonicos ciclicos de hora do dia e dia do ano."""
    hour = dt.hour + dt.minute / 60.0
    doy = dt.timetuple().tm_yday
    a1 = 2.0 * math.pi * hour / 24.0
    a2 = 4.0 * math.pi * hour / 24.0
    ad = 2.0 * math.pi * doy / 366.0
    return (
        math.sin(a1),
        math.cos(a1),
        math.sin(a2),
        math.cos(a2),
        math.sin(ad),
        math.cos(ad),
    )


def _build_feature_row(
    t_now: float,
    u_now: float,
    pm24_now: float,
    carga_now: float,
    t_lag1: float,
    t_lag2: float,
    t_lag3: float,
    u_lag1: float,
    pm24_lag1: float,
    carga_lag1: float,
    carga_lag3: float,
    dt: datetime,
) -> np.ndarray:
    sh1, ch1, sh2, ch2, sdoy, cdoy = _time_harmonics(dt)
    return np.array(
        [
            t_now,
            u_now,
            pm24_now,
            carga_now,
            t_now * u_now / 100.0,
            t_lag1,
            t_lag2,
            t_lag3,
            t_now - t_lag1,
            t_now - t_lag3,
            u_lag1,
            pm24_lag1,
            carga_lag1,
            carga_lag3,
            sh1,
            ch1,
            sh2,
            ch2,
            sdoy,
            cdoy,
        ],
        dtype=float,
    )


def _build_anom_row(u_now: float, dt: datetime) -> np.ndarray:
    sh1, ch1, sh2, ch2, sdoy, cdoy = _time_harmonics(dt)
    return np.array([u_now, sh1, ch1, sh2, ch2, sdoy, cdoy], dtype=float)


def _fit_ridge(X: np.ndarray, y: np.ndarray, alpha: float) -> dict:
    """Ajusta regressao Ridge com padronizacao z-score e intercepto sem penalizacao."""
    mean = X.mean(axis=0)
    std = X.std(axis=0)
    std = np.where(std < 1e-8, 1.0, std)
    Xs = (X - mean) / std
    y_mean = float(y.mean())
    yc = y - y_mean
    d = Xs.shape[1]
    A_mat = Xs.T @ Xs + alpha * np.eye(d)
    w = np.linalg.solve(A_mat, Xs.T @ yc)
    return {
        "alpha": float(alpha),
        "mean": mean.tolist(),
        "std": std.tolist(),
        "weights": w.tolist(),
        "intercept": y_mean,
    }


def _predict_ridge(model: dict, X: np.ndarray) -> np.ndarray:
    mean = np.asarray(model["mean"], dtype=float)
    std = np.asarray(model["std"], dtype=float)
    w = np.asarray(model["weights"], dtype=float)
    intercept = float(model["intercept"])
    Xs = (X - mean) / std
    return Xs @ w + intercept


def _metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    err = y_true - y_pred
    mae = float(np.mean(np.abs(err)))
    rmse = float(np.sqrt(np.mean(err ** 2)))
    ss_res = float(np.sum(err ** 2))
    ss_tot = float(np.sum((y_true - np.mean(y_true)) ** 2))
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-12 else 0.0
    return {
        "mae": round(mae, 4),
        "rmse": round(rmse, 4),
        "r2": round(r2, 4),
    }


def _select_lambda_temporal_cv(X_train: np.ndarray, y_train: np.ndarray, n_folds: int = 4) -> float:
    """Seleciona regularizacao Ridge via validacao cruzada em blocos temporais."""
    n = len(X_train)
    block = n // (n_folds + 1)
    best_alpha = LAMBDAS[0]
    best_rmse = float("inf")
    for alpha in LAMBDAS:
        fold_rmses = []
        for k in range(1, n_folds + 1):
            split = k * block
            val_end = (k + 1) * block if k < n_folds else n
            if split < 24 or val_end <= split:
                continue
            m = _fit_ridge(X_train[:split], y_train[:split], alpha)
            pred = _predict_ridge(m, X_train[split:val_end])
            fold_rmses.append(float(np.sqrt(np.mean((y_train[split:val_end] - pred) ** 2))))
        avg_rmse = float(np.mean(fold_rmses))
        if avg_rmse < best_rmse:
            best_rmse = avg_rmse
            best_alpha = alpha
    return float(best_alpha)


def load_2024_series() -> tuple[list[datetime], np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Carrega as 8.784 horas de 2024 e computa pm24 e carga ambiental do ARDOR."""
    with open(os.path.join(BASE_DIR, "dados", "aq.json"), encoding="utf-8") as fh:
        aq = json.load(fh)["hourly"]
    with open(os.path.join(BASE_DIR, "dados", "wx.json"), encoding="utf-8") as fh:
        wx = json.load(fh)["hourly"]

    times: list[datetime] = []
    temps: list[float] = []
    rhs: list[float] = []
    pm24_list: list[float] = []
    carga_list: list[float] = []
    pm_buf: list[float] = []

    for t_str, pm_raw, t_val, u_val in zip(
        aq["time"], aq["pm2_5"], wx["temperature_2m"], wx["relative_humidity_2m"]
    ):
        if None in (pm_raw, t_val, u_val):
            continue
        pm_buf.append(float(pm_raw))
        pm24 = float(np.mean(pm_buf[-24:]))
        calor = A.FIS1.inferir({"T": float(t_val), "UR": float(u_val)})
        carga = A.FIS2.inferir({"PM25": pm24, "calor": calor})
        times.append(datetime.fromisoformat(t_str).replace(tzinfo=BELEM_TZ))
        temps.append(float(t_val))
        rhs.append(float(u_val))
        pm24_list.append(pm24)
        carga_list.append(float(carga))

    return (
        times,
        np.asarray(temps, dtype=float),
        np.asarray(rhs, dtype=float),
        np.asarray(pm24_list, dtype=float),
        np.asarray(carga_list, dtype=float),
    )


def train_and_save(output_path: str = WEIGHTS_PATH) -> dict:
    """Treina os modelos Ridge (+1h/+3h) e detector de anomalias e persiste em JSON."""
    times, T, U, pm24, carga = load_2024_series()
    n = len(times)
    rows = []
    anom_rows = []
    hours = []
    y_t1, y_t3, y_c1, y_c3, y_anom_t = [], [], [], [], []

    for i in range(3, n - 3):
        dt = times[i]
        rows.append(
            _build_feature_row(
                T[i],
                U[i],
                pm24[i],
                carga[i],
                T[i - 1],
                T[i - 2],
                T[i - 3],
                U[i - 1],
                pm24[i - 1],
                carga[i - 1],
                carga[i - 3],
                dt,
            )
        )
        anom_rows.append(_build_anom_row(U[i], dt))
        hours.append(dt.hour)
        y_t1.append(T[i + 1])
        y_t3.append(T[i + 3])
        y_c1.append(carga[i + 1])
        y_c3.append(carga[i + 3])
        y_anom_t.append(T[i])

    X = np.vstack(rows)
    X_anom = np.vstack(anom_rows)
    hours_arr = np.asarray(hours, dtype=int)
    targets = {
        "temp_1h": np.asarray(y_t1, dtype=float),
        "temp_3h": np.asarray(y_t3, dtype=float),
        "carga_1h": np.asarray(y_c1, dtype=float),
        "carga_3h": np.asarray(y_c3, dtype=float),
    }

    split_idx = int(len(X) * 0.8)
    models = {}
    metrics = {}

    for name, y in targets.items():
        X_tr, y_tr = X[:split_idx], y[:split_idx]
        X_va, y_va = X[split_idx:], y[split_idx:]
        best_alpha = _select_lambda_temporal_cv(X_tr, y_tr)
        val_model = _fit_ridge(X_tr, y_tr, best_alpha)
        preds_va = _predict_ridge(val_model, X_va)
        if name.startswith("carga"):
            preds_va = np.clip(preds_va, 0.0, 100.0)
        metrics[name] = _metrics(y_va, preds_va)
        metrics[name]["alpha"] = best_alpha
        # Refit final com todo o ano de 2024 mantendo as metricas honestas do holdout temporal
        models[name] = _fit_ridge(X, y, best_alpha)

    # Modelo de temperatura esperada condicional (para deteccao de anomalias)
    y_anom_arr = np.asarray(y_anom_t, dtype=float)
    anom_alpha = _select_lambda_temporal_cv(X_anom[:split_idx], y_anom_arr[:split_idx])
    anom_val_model = _fit_ridge(X_anom[:split_idx], y_anom_arr[:split_idx], anom_alpha)
    anom_va_resid = y_anom_arr[split_idx:] - _predict_ridge(anom_val_model, X_anom[split_idx:])
    anom_model = _fit_ridge(X_anom, y_anom_arr, anom_alpha)
    anom_full_resid = y_anom_arr - _predict_ridge(anom_model, X_anom)
    sigma_resid = float(np.std(anom_full_resid))

    climatology = {}
    for h in range(24):
        mask = np.array([dt.hour == h for dt in times])
        climatology[str(h)] = {
            "T_mean": round(float(np.mean(T[mask])), 3),
            "T_std": round(float(max(0.5, np.std(T[mask]))), 3),
            "U_mean": round(float(np.mean(U[mask])), 3),
            "U_std": round(float(max(2.0, np.std(U[mask]))), 3),
            "pm24_mean": round(float(np.mean(pm24[mask])), 3),
            "pm24_std": round(float(max(1.0, np.std(pm24[mask]))), 3),
            "carga_mean": round(float(np.mean(carga[mask])), 3),
            "carga_std": round(float(max(2.0, np.std(carga[mask]))), 3),
        }

    payload = {
        "version": "1.0",
        "trained_at": datetime.now(BELEM_TZ).isoformat(timespec="seconds"),
        "dataset": "Maraba-PA 2024 (CAMS + ERA5)",
        "samples_total": int(len(X)),
        "samples_train": int(split_idx),
        "samples_val": int(len(X) - split_idx),
        "feature_names": FEATURE_NAMES,
        "models": models,
        "metrics": metrics,
        "anomaly_detector": {
            "feature_names": ANOM_FEATURE_NAMES,
            "temp_expected_model": anom_model,
            "sigma_resid": round(sigma_resid, 4),
            "val_rmse_resid": round(float(np.sqrt(np.mean(anom_va_resid ** 2))), 4),
            "thresholds": {"atencao": 2.2, "anomalia": 3.2},
            "climatology_by_hour": climatology,
        },
        "hours_covered": int(len(hours_arr)),
    }

    tmp_path = f"{output_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_path, output_path)
    return payload


class MLPredictor:
    """Carrega pesos pre-treinados e executa inferencia de tendencia (+1h/+3h) e anomalias."""

    def __init__(self, payload: dict):
        self.payload = payload
        self.models = payload["models"]
        self.metrics = payload["metrics"]
        self.anom_cfg = payload["anomaly_detector"]

    @classmethod
    def load(cls, weights_path: str = WEIGHTS_PATH) -> "MLPredictor":
        with open(weights_path, encoding="utf-8") as fh:
            return cls(json.load(fh))

    def predict(
        self,
        t_now: float,
        u_now: float,
        pm24_now: float,
        carga_now: float,
        dt_belem: datetime | None = None,
        lags: dict | None = None,
    ) -> dict:
        dt = dt_belem or datetime.now(BELEM_TZ)
        lags = lags or {}
        t_lag1 = float(lags.get("T_lag1", t_now))
        t_lag2 = float(lags.get("T_lag2", t_lag1))
        t_lag3 = float(lags.get("T_lag3", t_lag2))
        u_lag1 = float(lags.get("U_lag1", u_now))
        pm24_lag1 = float(lags.get("pm24_lag1", pm24_now))
        carga_lag1 = float(lags.get("carga_lag1", carga_now))
        carga_lag3 = float(lags.get("carga_lag3", carga_lag1))

        x_row = _build_feature_row(
            t_now,
            u_now,
            pm24_now,
            carga_now,
            t_lag1,
            t_lag2,
            t_lag3,
            u_lag1,
            pm24_lag1,
            carga_lag1,
            carga_lag3,
            dt,
        ).reshape(1, -1)

        temp_1h = float(_predict_ridge(self.models["temp_1h"], x_row)[0])
        temp_3h = float(_predict_ridge(self.models["temp_3h"], x_row)[0])
        carga_1h = float(np.clip(_predict_ridge(self.models["carga_1h"], x_row)[0], 0.0, 100.0))
        carga_3h = float(np.clip(_predict_ridge(self.models["carga_3h"], x_row)[0], 0.0, 100.0))

        # Detector estatistico de anomalias
        anom_x = _build_anom_row(u_now, dt).reshape(1, -1)
        t_expected = float(_predict_ridge(self.anom_cfg["temp_expected_model"], anom_x)[0])
        sigma_resid = max(0.5, float(self.anom_cfg["sigma_resid"]))
        z_resid = (t_now - t_expected) / sigma_resid

        clim = self.anom_cfg["climatology_by_hour"][str(dt.hour)]
        z_temp_hour = (t_now - clim["T_mean"]) / clim["T_std"]
        z_carga_hour = (carga_now - clim["carga_mean"]) / clim["carga_std"]
        z_pm_hour = (pm24_now - clim["pm24_mean"]) / clim["pm24_std"]

        candidates = [
            ("residuo termico", z_resid),
            ("temperatura horaria", z_temp_hour),
            ("carga ambiental", z_carga_hour),
            ("PM2.5 horario", z_pm_hour),
        ]
        dom_label, dom_z = max(candidates, key=lambda item: abs(item[1]))
        abs_z = abs(dom_z)

        th_warn = float(self.anom_cfg["thresholds"]["atencao"])
        th_anom = float(self.anom_cfg["thresholds"]["anomalia"])
        if abs_z >= th_anom:
            status = "anomalia"
            is_anomaly = True
            sinal = "acima" if dom_z > 0 else "abaixo"
            reason = (
                f"Anomalia estatistica em {dom_label}: z={dom_z:+.2f} "
                f"({abs_z:.1f} desvios {sinal} do padrao esperado para {dt.hour:02d}h em Maraba)."
            )
        elif abs_z >= th_warn:
            status = "atencao"
            is_anomaly = False
            sinal = "acima" if dom_z > 0 else "abaixo"
            reason = (
                f"Desvio moderado em {dom_label}: z={dom_z:+.2f} "
                f"({sinal} da curva tipica de {dt.hour:02d}h; T esperada ~{t_expected:.1f} C)."
            )
        else:
            status = "normal"
            is_anomaly = False
            reason = (
                f"Comportamento dentro do padrao esperado para {dt.hour:02d}h "
                f"(T esperada ~{t_expected:.1f} C; z={dom_z:+.2f})."
            )

        return {
            "temp_1h": round(temp_1h, 2),
            "temp_3h": round(temp_3h, 2),
            "temp_delta_1h": round(temp_1h - t_now, 2),
            "temp_delta_3h": round(temp_3h - t_now, 2),
            "carga_1h": round(carga_1h, 1),
            "carga_3h": round(carga_3h, 1),
            "carga_delta_1h": round(carga_1h - carga_now, 1),
            "carga_delta_3h": round(carga_3h - carga_now, 1),
            "anomaly": {
                "status": status,
                "is_anomaly": is_anomaly,
                "z_score": round(dom_z, 2),
                "z_resid": round(z_resid, 2),
                "z_temp_hour": round(z_temp_hour, 2),
                "z_carga_hour": round(z_carga_hour, 2),
                "t_expected": round(t_expected, 2),
                "reason": reason,
            },
            "metrics": self.metrics,
        }


if __name__ == "__main__":
    data = train_and_save()
    print(
        f"Treino ML concluido ({data['samples_train']} treino / "
        f"{data['samples_val']} validacao temporal de 2024):"
    )
    for target_name, m in data["metrics"].items():
        print(
            f"  - {target_name:9s} | MAE={m['mae']:.4f} | RMSE={m['rmse']:.4f} "
            f"| R2={m['r2']:.4f} | lambda={m['alpha']}"
        )
    print(f"Pesos salvos em: {WEIGHTS_PATH}")
