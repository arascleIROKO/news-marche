#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Bloc HTML "Marche des taux" : collecte verifiee, puis rendu.

Principes (a respecter lors de toute evolution) :

1. Source officielle d'abord : chaque taux vient de son administrateur ou de
   la banque centrale qui le publie (BCE, Banque d'Angleterre, Fed de New York).
   Seuls l'OAT 10 ans et les Euribor quotidiens, sans API officielle gratuite,
   viennent de sites de cotation, et sont alors recoupes avec une 2e source.
2. Chaque valeur est datee (« au 16/12 ») et la variation 7 jours est calculee
   sur l'historique de la meme source, entre deux dates reelles.
3. Chaque valeur passe des controles (fraicheur, plage plausible, valeur figee,
   saut anormal, coherence, recoupement). Une valeur qui echoue n'est PAS
   publiee : la newsletter indique « non publie » et la raison.
4. Aucune memoire locale ni saisie manuelle ne peut remplacer une valeur.

`python -m modules.marche_taux --check` affiche le resultat des controles et
sort en erreur si un indicateur est rejete (utilise par le workflow de sante).
"""

from __future__ import annotations

import argparse
import base64
import io
import re
import sys
import time
from datetime import datetime, timedelta
from html import escape
from typing import Any, Callable

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd
import requests
from bs4 import BeautifulSoup

from modules.email_builder import FONT, dark_header, highlight_box


AURA_COLOR = "#071429"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
}

ECB_API_URL = "https://data-api.ecb.europa.eu/service/data/{flow}/{key}"
BOE_URL = "https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp"
NYFED_EFFR_URL = "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/{n}.json"
CNBC_BARS_URL = "https://ts-api.cnbc.com/harmony/app/bars/{symbol}/1D/{start}000000/{end}000000/adjusted/EST5EDT.json"
FT_OAT_URL = "https://markets.ft.com/data/bonds/tearsheet/summary?s=FR10YT=RR"
EURIBOR_RATES_URL = "https://www.euribor-rates.eu/fr/taux-euribor-actuels/{page}/"
BOURSO_HISTORY_URL = "https://www.boursorama.com/bourse/taux/cours/historique/{code}"

# Ecart BCE entre taux de refinancement et taux de depot depuis septembre 2024.
ECB_MRO_DFR_SPREAD = 0.15


# --------------------------------------------------------------------------- #
# Acces reseau
# --------------------------------------------------------------------------- #


def log(message: str) -> None:
    print(message, file=sys.stderr)


def _get(url: str, *, params: dict[str, Any] | None = None, timeout: int = 30, attempts: int = 3) -> requests.Response:
    """GET avec nouvelles tentatives espacees (les API publiques ont des ratees ponctuelles)."""
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            response = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
            response.raise_for_status()
            return response
        except Exception as exc:  # reseau, 4xx/5xx
            last_error = exc
            if attempt < attempts - 1:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{url.split('?')[0]} : {last_error}")


def _series(dates: list[Any], values: list[Any]) -> pd.Series:
    series = pd.Series([float(v) for v in values], index=pd.to_datetime(dates).normalize())
    series = series[~series.index.duplicated(keep="last")].sort_index()
    return series.dropna()


def _start(days: int) -> str:
    return (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")


# --------------------------------------------------------------------------- #
# Sources (chacune renvoie une serie datee, triee, en pourcentage ou en cours)
# --------------------------------------------------------------------------- #


def fetch_ecb(flow: str, key: str, days: int = 400) -> pd.Series:
    """Serie du portail de donnees de la BCE (quotidienne ou mensuelle)."""
    response = _get(ECB_API_URL.format(flow=flow, key=key), params={"format": "csvdata", "startPeriod": _start(days)})
    frame = pd.read_csv(io.StringIO(response.text))
    if frame.empty:
        raise RuntimeError(f"BCE {flow}/{key} : serie vide")
    return _series(list(frame["TIME_PERIOD"]), list(frame["OBS_VALUE"]))


def fetch_boe_sonia(days: int = 400) -> pd.Series:
    """SONIA publie par la Banque d'Angleterre (administrateur du taux)."""
    start = (datetime.now() - timedelta(days=days)).strftime("%d/%b/%Y")
    response = _get(
        BOE_URL,
        params={"csv.x": "yes", "Datefrom": start, "Dateto": "now", "SeriesCodes": "IUDSOIA", "CSVF": "TN", "UsingCodes": "Y"},
    )
    frame = pd.read_csv(io.StringIO(response.text))
    if frame.empty or "IUDSOIA" not in frame:
        raise RuntimeError("Banque d'Angleterre : SONIA absent de la reponse")
    return _series([datetime.strptime(d, "%d %b %Y") for d in frame["DATE"]], list(frame["IUDSOIA"]))


def fetch_nyfed_effr(n: int = 300) -> pd.DataFrame:
    """Taux effectif et fourchette cible de la Fed, publies par la Fed de New York."""
    rows = _get(NYFED_EFFR_URL.format(n=n)).json()["refRates"]
    frame = pd.DataFrame(
        {
            "effr": [float(r["percentRate"]) for r in rows],
            "lower": [float(r["targetRateFrom"]) for r in rows],
            "upper": [float(r["targetRateTo"]) for r in rows],
        },
        index=pd.to_datetime([r["effectiveDate"] for r in rows]).normalize(),
    )
    return frame.sort_index()


def fetch_cnbc_bars(symbol: str, days: int = 380) -> pd.Series:
    """Clotures quotidiennes d'un rendement obligataire (CNBC)."""
    end = (datetime.now() + timedelta(days=1)).strftime("%Y%m%d")
    start = (datetime.now() - timedelta(days=days)).strftime("%Y%m%d")
    bars = _get(CNBC_BARS_URL.format(symbol=symbol, start=start, end=end)).json()["barData"]["priceBars"]
    if not bars:
        raise RuntimeError(f"CNBC {symbol} : aucune cotation")
    return _series([datetime.strptime(b["tradeTime"][:8], "%Y%m%d") for b in bars], [b["close"] for b in bars])


def fetch_ft_oat10() -> pd.Series:
    """Rendement OAT 10 ans du jour sur FT Markets (donnees Refinitiv), source de recoupement."""
    text = BeautifulSoup(_get(FT_OAT_URL).content, "html.parser").get_text(" ", strip=True)
    match = re.search(r"OAT Yield\s+(-?\d+\.\d+)", text)
    if not match:
        raise RuntimeError("FT Markets : rendement OAT introuvable dans la page")
    return _series([datetime.now()], [match.group(1)])


def fetch_euribor_daily(page: str) -> pd.Series:
    """30 derniers fixings quotidiens d'un Euribor (euribor-rates.eu, republication des fixings EMMI)."""
    soup = BeautifulSoup(_get(EURIBOR_RATES_URL.format(page=page)).content, "html.parser")
    pairs = re.findall(r"(\d{2}/\d{2}/\d{4})\s+(-?\d+,\d{3})\s?%", soup.get_text(" ", strip=True))
    if not pairs:
        raise RuntimeError(f"euribor-rates.eu {page} : aucun fixing lisible")
    series = _series([datetime.strptime(d, "%d/%m/%Y") for d, _ in pairs], [v.replace(",", ".") for _, v in pairs])
    # La page liste aussi des valeurs anciennes plus bas : on garde le bloc des 60 derniers jours.
    return series[series.index >= series.index.max() - pd.Timedelta(days=60)]


def fetch_boursorama_history(code: str) -> pd.Series:
    """Historique quotidien affiche par Boursorama (source de recoupement)."""
    soup = BeautifulSoup(_get(BOURSO_HISTORY_URL.format(code=code)).content, "html.parser")
    dates, values = [], []
    for row in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in row.find_all("td")]
        if len(cells) >= 2 and re.fullmatch(r"\d{2}/\d{2}/\d{4}", cells[0]):
            try:
                values.append(float(cells[1].replace(",", ".").replace(" ", "")))
                dates.append(datetime.strptime(cells[0], "%d/%m/%Y"))
            except ValueError:
                continue
    if not dates:
        raise RuntimeError(f"Boursorama {code} : tableau d'historique illisible")
    return _series(dates, values)


def fetch_yahoo(ticker: str) -> pd.Series:
    import yfinance as yf

    history = yf.Ticker(ticker).history(period="1y")
    if history.empty:
        raise RuntimeError(f"Yahoo {ticker} : aucune donnee")
    close = history["Close"].dropna()
    index = close.index.tz_localize(None) if close.index.tz is not None else close.index
    return _series(list(index), list(close.values))


# --------------------------------------------------------------------------- #
# Controles
# --------------------------------------------------------------------------- #


class CheckFailed(Exception):
    """Une valeur ne passe pas un controle : elle ne doit pas etre publiee."""


def check_fresh(series: pd.Series, max_age_days: int) -> str:
    age = (pd.Timestamp(datetime.now()).normalize() - series.index[-1]).days
    if age > max_age_days:
        raise CheckFailed(f"derniere valeur datee du {series.index[-1]:%d/%m/%Y} (plus de {max_age_days} jours)")
    return "fraicheur"


def check_range(value: float, low: float, high: float) -> str:
    if not low <= value <= high:
        raise CheckFailed(f"valeur {value} hors de la plage plausible [{low} ; {high}]")
    return "plage plausible"


def check_not_frozen(series: pd.Series, sessions: int = 5) -> str:
    """Un taux de marche ne reste pas identique au centieme pres pendant 5 seances."""
    tail = series.iloc[-sessions:]
    if len(tail) >= sessions and tail.round(4).nunique() == 1:
        raise CheckFailed(f"valeur figee a {tail.iloc[-1]} depuis {sessions} seances")
    return "valeur non figee"


def check_no_jump(series: pd.Series, max_move: float, sessions: int = 10) -> str:
    moves = series.iloc[-(sessions + 1):].diff().abs().dropna()
    if not moves.empty and moves.max() > max_move:
        day = moves.idxmax()
        raise CheckFailed(f"saut de {moves.max():.3f} point le {day:%d/%m/%Y} (seuil {max_move})")
    return "pas de saut anormal"


def check_near(value: float, reference: float, tolerance: float, what: str) -> str:
    if abs(value - reference) > tolerance:
        raise CheckFailed(f"ecart de {abs(value - reference):.3f} avec {what} ({reference:.3f}, tolerance {tolerance})")
    return f"coherent avec {what}"


def cross_check(primary: pd.Series, secondary: pd.Series, tolerance: float, what: str, max_gap_days: int = 3) -> str:
    """Compare la source principale a une 2e source sur une meme date (ou a quelques jours pres)."""
    reference_date = secondary.index[-1]
    candidates = primary[(primary.index <= reference_date) & (primary.index >= reference_date - pd.Timedelta(days=max_gap_days))]
    if candidates.empty:
        raise CheckFailed(f"aucune date commune avec {what}")
    return check_near(float(candidates.iloc[-1]), float(secondary.iloc[-1]), tolerance, what)


def weekly_change(series: pd.Series) -> float | None:
    """Variation entre la derniere valeur et la derniere valeur connue 7 jours plus tot (None si absente)."""
    last_date = series.index[-1]
    before = series[series.index <= last_date - pd.Timedelta(days=7)]
    if before.empty or (last_date - before.index[-1]).days > 12:
        return None
    return float(series.iloc[-1] - before.iloc[-1])


# --------------------------------------------------------------------------- #
# Indicateurs
# --------------------------------------------------------------------------- #


def _rate(series: pd.Series, *, source: str, checks: list[str], notes: list[str] | None = None,
          chart: pd.Series | None = None, display: str | None = None) -> dict[str, Any]:
    return {
        "value": float(series.iloc[-1]),
        "as_of": series.index[-1].to_pydatetime(),
        "weekly_diff": weekly_change(series),
        "history": chart if chart is not None else series,
        "source": source,
        "checks": checks,
        "notes": notes or [],
        "display": display,
    }


def _optional_cross(checks: list[str], notes: list[str], fetch: Callable[[], pd.Series], run: Callable[[pd.Series], str], what: str) -> None:
    """Recoupement avec une 2e source : un ecart bloque, une 2e source injoignable est seulement signalee."""
    try:
        secondary = fetch()
    except Exception as exc:
        notes.append(f"recoupement {what} impossible : {exc}")
        return
    checks.append(run(secondary))


def build_bce() -> dict[str, Any]:
    dfr = fetch_ecb("FM", "D.U2.EUR.4F.KR.DFR.LEV")
    mro = fetch_ecb("FM", "D.U2.EUR.4F.KR.MRR_FR.LEV", days=30)
    checks = [check_fresh(dfr, 7), check_range(dfr.iloc[-1], -1, 10)]
    checks.append(check_near(float(mro.iloc[-1]) - float(dfr.iloc[-1]), ECB_MRO_DFR_SPREAD, 0.001, "l'ecart refinancement - depot de la BCE"))
    return _rate(dfr, source="BCE", checks=checks)


def build_fed() -> dict[str, Any]:
    frame = fetch_nyfed_effr()
    last = frame.iloc[-1]
    checks = [check_fresh(frame["upper"], 7), check_range(last["upper"], 0, 15)]
    if not last["lower"] <= last["effr"] <= last["upper"]:
        raise CheckFailed(f"taux effectif {last['effr']} hors de la fourchette {last['lower']}-{last['upper']}")
    checks.append("taux effectif dans la fourchette cible")
    display = f"{format_number(last['lower'], 2)}–{format_number(last['upper'], 2)}"
    return _rate(frame["upper"], source="Fed de New York", checks=checks, display=display)


def build_estr() -> dict[str, Any]:
    series = fetch_ecb("EST", "B.EU000A2X2A25.WT")
    checks = [check_fresh(series, 7), check_range(series.iloc[-1], -1, 10), check_no_jump(series, 0.6)]
    return _rate(series, source="BCE", checks=checks)


def build_sonia() -> dict[str, Any]:
    series = fetch_boe_sonia()
    checks = [check_fresh(series, 7), check_range(series.iloc[-1], -1, 12), check_no_jump(series, 0.6)]
    return _rate(series, source="Banque d'Angleterre", checks=checks)


def build_oat10() -> dict[str, Any]:
    series = fetch_cnbc_bars("FR10Y-FR")
    checks = [check_fresh(series, 5), check_range(series.iloc[-1], -1, 10), check_not_frozen(series), check_no_jump(series, 0.35)]
    monthly = fetch_ecb("IRS", "M.FR.L.L40.CI.0000.EUR.N.Z", days=120)
    checks.append(check_near(float(series.iloc[-1]), float(monthly.iloc[-1]), 0.75, "la moyenne mensuelle BCE"))
    notes: list[str] = []
    _optional_cross(checks, notes, fetch_ft_oat10, lambda ft: cross_check(series, ft, 0.08, "FT Markets"), "FT Markets")
    return _rate(series, source="CNBC, recoupé FT Markets et BCE", checks=checks, notes=notes)


def build_euribor(page: str, bourso_code: str, ecb_code: str) -> dict[str, Any]:
    series = fetch_euribor_daily(page)
    checks = [check_fresh(series, 6), check_range(series.iloc[-1], -1, 10), check_not_frozen(series), check_no_jump(series, 0.2)]
    monthly = fetch_ecb("FM", f"M.U2.EUR.RT.MM.{ecb_code}.HSTA")
    checks.append(check_near(float(series.iloc[-1]), float(monthly.iloc[-1]), 0.75, "la moyenne mensuelle BCE"))
    notes: list[str] = []
    _optional_cross(
        checks, notes, lambda: fetch_boursorama_history(bourso_code),
        lambda bourso: cross_check(series, bourso, 0.015, "Boursorama"), "Boursorama",
    )
    # Courbe 12 mois : moyennes mensuelles BCE puis fixings quotidiens du dernier mois.
    chart = pd.concat([monthly[monthly.index < series.index[0]], series])
    return _rate(series, source="fixings EMMI, recoupés Boursorama et BCE", checks=checks, notes=notes, chart=chart)


def build_fx(currency: str, yahoo_ticker: str) -> dict[str, Any]:
    """Cours de reference BCE exprime en euros pour 1 unite de devise, recoupe avec Yahoo Finance."""
    series = 1 / fetch_ecb("EXR", f"D.{currency}.EUR.SP00.A")
    checks = [check_fresh(series, 6), check_no_jump(series, float(series.iloc[-1]) * 0.05)]
    notes: list[str] = []
    _optional_cross(
        checks, notes, lambda: fetch_yahoo(yahoo_ticker),
        lambda yahoo: check_near(float(series.iloc[-1]), float(yahoo.iloc[-1]), float(series.iloc[-1]) * 0.015, "Yahoo Finance"),
        "Yahoo Finance",
    )
    return _rate(series, source="BCE (cours de référence)", checks=checks, notes=notes)


def build_index(ticker: str, low: float, high: float) -> dict[str, Any]:
    series = fetch_yahoo(ticker)
    return _rate(series, source="Yahoo Finance", checks=[check_fresh(series, 6), check_range(series.iloc[-1], low, high)])


CONFIG: list[dict[str, Any]] = [
    {"key": "TAUX_BCE", "label": "TAUX BCE (dépôt)", "kind": "taux", "decimals": 2, "build": build_bce},
    {"key": "TAUX_FED", "label": "TAUX FED", "kind": "taux", "decimals": 2, "build": build_fed},
    {"key": "ESTR", "label": "ESTER (€STR)", "kind": "taux", "decimals": 3, "build": build_estr},
    {"key": "SONIA", "label": "SONIA", "kind": "taux", "decimals": 3, "build": build_sonia},
    {"key": "OAT_10A", "label": "OAT 10 ANS (FR)", "kind": "taux", "decimals": 2, "build": build_oat10},
    {"key": "EURIBOR_3M", "label": "Euribor 3M", "kind": "taux", "decimals": 3,
     "build": lambda: build_euribor("2/euribor-taux-3-mois", "2xERB3MOIS", "EURIBOR3MD_")},
    {"key": "EURIBOR_6M", "label": "Euribor 6M", "kind": "taux", "decimals": 3,
     "build": lambda: build_euribor("3/euribor-taux-6-mois", "2xERB6MOIS", "EURIBOR6MD_")},
    {"key": "EURIBOR_12M", "label": "Euribor 12M", "kind": "taux", "decimals": 3,
     "build": lambda: build_euribor("4/euribor-taux-12-mois", "1xEUR8Y", "EURIBOR1YD_")},
    {"key": "GBP_EUR", "label": "GBP / EUR", "kind": "fx", "decimals": 4, "build": lambda: build_fx("GBP", "GBPEUR=X")},
    {"key": "USD_EUR", "label": "USD / EUR", "kind": "fx", "decimals": 4, "build": lambda: build_fx("USD", "USDEUR=X")},
    {"key": "CZK_EUR", "label": "CZK / EUR", "kind": "fx", "decimals": 4, "build": lambda: build_fx("CZK", "CZKEUR=X")},
    {"key": "PLN_EUR", "label": "PLN / EUR", "kind": "fx", "decimals": 4, "build": lambda: build_fx("PLN", "PLNEUR=X")},
    {"key": "VIX", "label": "VIX (Indice de la peur)", "kind": "index", "decimals": 2, "build": lambda: build_index("^VIX", 5, 100)},
    {"key": "DXY", "label": "DXY (Dollar Index)", "kind": "index", "decimals": 2, "build": lambda: build_index("DX-Y.NYB", 70, 140)},
]


def collect_market_rates_data() -> list[dict[str, Any]]:
    """Collecte et controle chaque indicateur de `CONFIG`.

    Retourne un element par indicateur. Un indicateur rejete garde `value=None`
    et la raison dans `error` : il n'est jamais remplace par une valeur ancienne.
    """
    results = []
    for item in CONFIG:
        base = {"key": item["key"], "label": item["label"], "kind": item["kind"], "decimals": item["decimals"],
                "is_index": item["kind"] == "index"}
        try:
            data = item["build"]()
            results.append({**base, **data, "error": None})
            for note in data["notes"]:
                log(f"[taux] {item['label']} : {note}")
        except Exception as exc:
            reason = str(exc) if isinstance(exc, CheckFailed) else f"source indisponible ({exc})"
            log(f"[taux] {item['label']} REJETE : {reason}")
            results.append({**base, "value": None, "weekly_diff": None, "history": None, "as_of": None,
                            "source": "", "checks": [], "notes": [], "display": None, "error": reason})
    return results


def verified(data: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [item for item in data or [] if item.get("value") is not None]


# --------------------------------------------------------------------------- #
# Rendu
# --------------------------------------------------------------------------- #


def format_number(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}".replace(".", ",")


def format_value(item: dict[str, Any]) -> str:
    text = item.get("display") or format_number(item["value"], item["decimals"])
    return f"{text} %" if item["kind"] == "taux" else text


def format_change(item: dict[str, Any]) -> str:
    diff = item.get("weekly_diff")
    if diff is None:
        return "n.d."
    if item["kind"] == "taux":
        bp = round(diff * 100)
        return f"{'+' if bp > 0 else ''}{bp} pb"
    sign = "+" if diff > 0 else ""
    return f"{sign}{format_number(diff, item['decimals'])}"


def _change_color(item: dict[str, Any]) -> str:
    trend, color = _trend_label(item)
    return color


def _trend_label(item: dict[str, Any]) -> tuple[str, str]:
    diff = item.get("weekly_diff")
    if diff is None:
        return "Non calculable", "#666666"
    threshold = {"taux": 0.01, "fx": 0.0005, "index": 0.20}[item["kind"]]
    if diff > threshold:
        return "Hausse", "#008000"
    if diff < -threshold:
        return "Baisse", "#db0011"
    return "Stable", "#666666"


def _as_of(item: dict[str, Any]) -> str:
    return f"au {item['as_of']:%d/%m}" if item.get("as_of") else ""


def has_chartable_history(series: pd.Series | None, min_points: int = 6) -> bool:
    return series is not None and len(series.dropna()) >= min_points


def make_chart_base64(series: pd.Series | None, title: str = "", min_points: int = 6) -> str:
    """Rend une courbe PNG (encodee base64) de la serie, ou une chaine vide si l'historique est trop court."""
    if not has_chartable_history(series, min_points):
        return ""

    series = series.dropna()
    fig, ax = plt.subplots(figsize=(4.6, 1.55))
    fig.patch.set_facecolor("#ffffff")
    ax.set_facecolor("#ffffff")
    line_color = "#2764c5" if float(series.iloc[-1]) >= float(series.iloc[0]) else "#b42318"
    ax.plot(series.index, series.values, color=line_color, linewidth=1.8)
    ax.fill_between(series.index, series.values, series.min(), color=line_color, alpha=0.08)

    ymin = float(series.min())
    ymax = float(series.max())
    margin = (abs(ymax) * 0.05 if ymax != 0 else 1) if ymin == ymax else (ymax - ymin) * 0.10
    ax.set_ylim(ymin - margin, ymax + margin)

    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color("#dddddd")
    ax.grid(axis="y", linestyle="-", alpha=0.35, color="#eeeeee")
    ax.tick_params(axis="y", length=0, labelsize=7, colors="#777777")
    ax.tick_params(axis="x", length=0, labelsize=7, colors="#777777")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b"))

    plt.tight_layout(pad=0.4)
    buffer = io.BytesIO()
    plt.savefig(buffer, format="png", dpi=90)
    plt.close(fig)
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def _find_indicator(data: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    for item in verified(data):
        if item["key"] == key:
            return item
    return None


def _format_trend_item(item: dict[str, Any] | None) -> str | None:
    if not item:
        return None
    trend, _ = _trend_label(item)
    if item.get("weekly_diff") is None:
        return f"{item['label']} : {format_value(item)} ({_as_of(item)}), variation 7j non calculable"
    return f"{item['label']} : {trend.lower()} sur 7j ({format_change(item)}, {format_value(item)} {_as_of(item)})"


def generate_taux_commentary(data: list[dict[str, Any]]) -> tuple[str, list[tuple[str, str]]]:
    """Produit une lecture metier courte des tendances, a partir des seules valeurs verifiees."""
    get = lambda key: _find_indicator(data, key)  # noqa: E731
    euribor_items = [get("EURIBOR_3M"), get("EURIBOR_6M"), get("EURIBOR_12M")]
    fx_items = [get("GBP_EUR"), get("USD_EUR"), get("CZK_EUR"), get("PLN_EUR"), get("DXY")]
    oat, vix = get("OAT_10A"), get("VIX")

    measured = [item["weekly_diff"] for item in euribor_items if item and item.get("weekly_diff") is not None]
    avg_euribor = sum(measured) / len(measured) if measured else None

    if avg_euribor is None:
        intro = "Les données vérifiées ne permettent pas d'établir une tendance sur les taux courts euro."
    elif avg_euribor > 0.01:
        intro = "Les taux courts euro se retendent sur 7 jours."
    elif avg_euribor < -0.01:
        intro = "Les taux courts euro se détendent sur 7 jours."
    else:
        intro = "Les taux courts euro sont globalement stables sur 7 jours."

    if oat and oat.get("weekly_diff") is not None:
        intro += f" L'OAT 10 ans France est en {_trend_label(oat)[0].lower()} sur la semaine ({format_change(oat)})."

    if vix:
        if vix["value"] >= 25:
            intro += " Le niveau du VIX signale un stress de marché élevé."
        elif vix["value"] <= 15:
            intro += " Le niveau du VIX reste compatible avec un environnement de marché calme."
        else:
            intro += " Le VIX se situe dans une zone intermédiaire."

    join = lambda items: "; ".join(filter(None, [_format_trend_item(i) for i in items]))  # noqa: E731
    buckets = [
        ("Politique monétaire", join([get("TAUX_BCE"), get("TAUX_FED")]) or "Aucune donnée vérifiée."),
        ("Taux courts", join([get("ESTR"), get("SONIA"), *euribor_items]) or "Aucune donnée vérifiée."),
        ("Taux longs", join([oat]) or "Aucune donnée vérifiée sur l'OAT 10 ans."),
        ("Devises & dollar", join(fx_items) or "Aucune donnée vérifiée."),
        ("Stress de marché", join([vix]) or "Aucune donnée vérifiée."),
    ]
    return intro, buckets


COMPACT_KEYS = ("TAUX_BCE", "TAUX_FED", "ESTR", "OAT_10A", "EURIBOR_3M", "EURIBOR_12M")
# Courbes limitees aux indicateurs cles : chaque image pese ~15 Ko et Gmail tronque les emails au-dela de ~100 Ko.
CHART_KEYS = (*COMPACT_KEYS, "USD_EUR", "VIX")


def _build_compact_rates_html(data: list[dict[str, Any]]) -> str:
    selected = [item for key in COMPACT_KEYS if (item := _find_indicator(data, key))]
    if not selected:
        return ""

    cells = ""
    for index, item in enumerate(selected, start=1):
        cells += f"""
        <td width="33.33%" valign="top" style="padding:8px 9px;border:1px solid #eeeeee;font-family:{FONT};">
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                <tr><td style="font-family:{FONT};font-size:11px;line-height:15px;color:#667085;font-weight:bold;">{escape(item["label"]).upper()}</td></tr>
                <tr><td style="font-family:{FONT};font-size:17px;line-height:22px;color:#333333;font-weight:bold;padding-top:2px;">{escape(format_value(item))}</td></tr>
                <tr><td style="font-family:{FONT};font-size:12px;line-height:16px;color:{_change_color(item)};">7j : {escape(format_change(item))} <span style="color:#98a2b3;">· {_as_of(item)}</span></td></tr>
            </table>
        </td>
        """
        if index % 3 == 0 and index != len(selected):
            cells += "</tr><tr>"

    return f"""
    {dark_header("Indicateurs cles")}
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;font-family:{FONT};font-size:13px;margin-bottom:24px;">
        <tr>{cells}</tr>
    </table>
    """


def _sources_note(data: list[dict[str, Any]]) -> str:
    rejected = [item for item in data or [] if item.get("value") is None]
    lines = [
        "Sources : BCE (taux directeurs, €STR, devises), Fed de New York, Banque d'Angleterre (SONIA), "
        "fixings Euribor EMMI recoupés avec Boursorama, OAT 10 ans CNBC recoupée avec FT Markets. "
        "Chaque valeur est datée et contrôlée (fraîcheur, cohérence, recoupement) avant publication ; "
        "variations en points de base (pb) sur 7 jours calendaires."
    ]
    if rejected:
        names = ", ".join(item["label"] for item in rejected)
        lines.append(f"Non publié cette semaine faute de donnée vérifiée : {escape(names)}.")
    return "".join(
        f'<p style="font-family:{FONT};font-size:11px;line-height:15px;color:#888888;margin:6px 0 0 0;">{line}</p>'
        for line in lines
    )


def generate_taux_html(data: list[dict[str, Any]] | None = None) -> str:
    """Genere le bloc HTML Marche des taux (collecte les donnees si `data` vaut None)."""
    if data is None:
        data = collect_market_rates_data()

    date_fr = datetime.now().strftime("%d/%m/%Y")
    available = verified(data)

    if not available:
        return f"""
        <div style="font-family:{FONT};">
            <h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">2. Marché des taux</h2>
            <p style="font-family:{FONT};font-size:13px;color:#555555;margin:0;">Données temporairement indisponibles pour le marché des taux le {date_fr}.</p>
        </div>
        """

    charts_html = ""
    chart_count = 0
    for item in [i for key in CHART_KEYS if (i := _find_indicator(data, key))]:
        chart_base64 = make_chart_base64(item.get("history"), item["label"])
        if not chart_base64:
            continue
        chart_count += 1
        charts_html += f"""
        <td width="50%" valign="top" style="padding:10px;border:1px solid #eeeeee;">
            <div style="font-size:12px;font-weight:bold;color:#666666;margin-bottom:5px;">{escape(item["label"])}</div>
            <div style="font-size:20px;font-weight:bold;color:#333333;">{escape(format_value(item))}</div>
            <div style="font-size:11px;color:{_change_color(item)};margin-bottom:8px;">
                Variation 7j : {escape(format_change(item))} <span style="color:#98a2b3;">· {_as_of(item)}</span>
            </div>
            <img src="data:image/png;base64,{chart_base64}" alt="Graphique {escape(item["label"])}"
                 style="width:100%;height:auto;display:block;margin-top:8px;border:0;">
        </td>
        """
        if chart_count % 2 == 0:
            charts_html += "</tr><tr>"

    if chart_count % 2 == 1:
        charts_html += "<td width='50%'>&nbsp;</td>"

    charts_section = ""
    if charts_html:
        charts_section = f"""
        {dark_header("Tendances 12 mois")}
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
            <tr>{charts_html}</tr>
        </table>
        """

    commentary, trend_buckets = generate_taux_commentary(data)
    trend_rows = "".join(
        f"""
        <tr>
            <td style="padding:8px 10px;border-bottom:1px solid #eeeeee;font-weight:bold;color:{AURA_COLOR};">{escape(label)}</td>
            <td style="padding:8px 10px;border-bottom:1px solid #eeeeee;color:#333333;line-height:1.45;">{escape(detail)}</td>
        </tr>
        """
        for label, detail in trend_buckets
    )

    return f"""
    <div style="font-family:{FONT};">
        <h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">2. Marché des taux</h2>
        <p style="font-family:{FONT};font-size:13px;color:#555555;margin:0 0 20px 0;">
            Mise à jour du <strong>{date_fr}</strong>. Chaque valeur est datée de sa dernière publication officielle.
        </p>
        {highlight_box("À retenir", escape(commentary))}
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;font-family:{FONT};font-size:13px;border:1px solid #e8e5dc;margin-bottom:20px;">
            <tr>
                <th align="left" bgcolor="{AURA_COLOR}" style="background-color:{AURA_COLOR};color:#ffffff;font-family:{FONT};padding:10px;border-bottom:1px solid #dddddd;">Bloc</th>
                <th align="left" bgcolor="{AURA_COLOR}" style="background-color:{AURA_COLOR};color:#ffffff;font-family:{FONT};padding:10px;border-bottom:1px solid #dddddd;">Tendance à surveiller</th>
            </tr>
            {trend_rows}
        </table>
        {_build_compact_rates_html(data)}
        {charts_section}
        {_sources_note(data)}
    </div>
    """


# --------------------------------------------------------------------------- #
# Controle de sante (CLI)
# --------------------------------------------------------------------------- #


def run_health_check() -> int:
    """Affiche le resultat des controles ; code retour 1 si un indicateur est rejete."""
    data = collect_market_rates_data()
    failures = 0
    for item in data:
        if item["value"] is None:
            failures += 1
            print(f"REJETE  {item['label']:<24} {item['error']}")
            continue
        print(f"OK      {item['label']:<24} {format_value(item):>14} {_as_of(item):<9} 7j {format_change(item):>9}  [{item['source']}]")
        print(f"        controles : {', '.join(item['checks'])}")
        for note in item["notes"]:
            print(f"        attention : {note}")
    print(f"\n{len(data) - failures}/{len(data)} indicateurs verifies")
    return 1 if failures else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Collecte et controle des taux de la newsletter")
    parser.add_argument("--check", action="store_true", help="afficher les controles et sortir en erreur si un indicateur est rejete")
    args = parser.parse_args()
    sys.exit(run_health_check())
