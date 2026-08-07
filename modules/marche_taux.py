#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Generation du bloc HTML "Marche des taux"."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from html import escape

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd
import requests
from bs4 import BeautifulSoup

from modules.email_builder import FONT, dark_header, highlight_box


ROOT_DIR = Path(__file__).resolve().parents[1]
DB_FILE = Path(os.getenv("TAUX_DB_FILE", ROOT_DIR / "memoire_taux.json"))
SNAPSHOT_FILE = Path(os.getenv("TAUX_SNAPSHOT_FILE", ROOT_DIR / "taux_snapshot.json"))

AURA_COLOR = "#071429"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/91.0.4472.124 Safari/537.36"
    )
}

CONFIG = [
    {
        "key": "TAUX_BCE",
        "label": "TAUX BCE",
        "type": "global_rates",
        "url": "https://www.global-rates.com/fr/taux-de-interets/banques-centrales/1001/taux-de-interet-europeen-ecb-refinancing-rate/",
    },
    {
        "key": "TAUX_FED",
        "label": "TAUX FED",
        "type": "global_rates",
        "url": "https://www.global-rates.com/fr/taux-de-interets/banques-centrales/1002/taux-de-interet-americain-fed-federal-funds-rate/",
    },
    {
        "key": "ESTR",
        "label": "ESTER (€STR)",
        "type": "bourso",
        "url": "https://www.boursorama.com/bourse/taux/cours/1xESTER/",
    },
    {
        "key": "SONIA",
        "label": "SONIA",
        "type": "global_rates",
        "url": "https://www.global-rates.com/fr/taux-de-interets/sonia/",
    },
    {
        "key": "OAT_10A",
        "label": "OAT 10 ANS (FR)",
        "type": "bourso",
        "url": "https://www.boursorama.com/bourse/taux/cours/historique/2xFRABM10A",
        # Taux souverain francais 10 ans (critere de convergence) publie par la BCE :
        # sert d'historique 12 mois pour la courbe, la valeur du jour venant de Boursorama.
        "ecb_dataflow": "IRS",
        "ecb_key": "M.FR.L.L40.CI.0000.EUR.N.Z",
    },
    {
        "key": "EURIBOR_3M",
        "label": "Euribor 3M",
        "type": "bourso",
        "url": "https://www.boursorama.com/bourse/taux/cours/historique/2xERB3MOIS",
        "ecb_dataflow": "FM",
        "ecb_key": "M.U2.EUR.RT.MM.EURIBOR3MD_.HSTA",
    },
    {
        "key": "EURIBOR_6M",
        "label": "Euribor 6M",
        "type": "bourso",
        "url": "https://www.boursorama.com/bourse/taux/cours/historique/2xERB6MOIS",
        "ecb_dataflow": "FM",
        "ecb_key": "M.U2.EUR.RT.MM.EURIBOR6MD_.HSTA",
    },
    {
        "key": "EURIBOR_12M",
        "label": "Euribor 12M",
        "type": "bourso",
        "url": "https://www.boursorama.com/bourse/taux/cours/historique/1xEUR8Y",
    },
    {"key": "GBP_EUR", "label": "GBP / EUR", "type": "yahoo", "ticker": "GBPEUR=X", "period": "1y"},
    {"key": "USD_EUR", "label": "USD / EUR", "type": "yahoo", "ticker": "USDEUR=X", "period": "1y"},
    {"key": "CZK_EUR", "label": "CZK / EUR", "type": "yahoo", "ticker": "CZKEUR=X", "period": "1y"},
    {"key": "PLN_EUR", "label": "PLN / EUR", "type": "yahoo", "ticker": "PLNEUR=X", "period": "1y"},
    {"key": "VIX", "label": "VIX (Indice de la peur)", "type": "yahoo", "ticker": "^VIX", "period": "1y", "is_index": True},
    {"key": "DXY", "label": "DXY (Dollar Index)", "type": "yahoo", "ticker": "DX-Y.NYB", "period": "1y", "is_index": True},
]


def log(message: str) -> None:
    print(message, file=sys.stderr)


def clean_float(text: str | None) -> float | None:
    try:
        if not text:
            return None
        cleaned = re.sub(r"[^\d,\.-]", "", text).replace(",", ".")
        value = float(cleaned)
        if value > 500:
            return None
        return value
    except Exception:
        return None


def scrape_website(url: str, parser_type: str) -> float | None:
    """Extrait un taux depuis une page web selon le type de parseur (`bourso` ou `global_rates`).

    Retourne None (et journalise) en cas d'echec reseau ou d'absence de valeur exploitable.
    """
    try:
        response = requests.get(url, headers=HEADERS, timeout=20)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, "html.parser")
        value_text = None

        if parser_type == "bourso":
            tag = soup.find(class_="c-instrument--last") or soup.find(class_="c-faceplate__price--inline")
            if tag:
                value_text = tag.get_text(" ", strip=True)
            else:
                table = soup.find("table")
                if table:
                    rows = table.find_all("tr")
                    if len(rows) > 1:
                        columns = rows[1].find_all("td")
                        if len(columns) >= 2:
                            value_text = columns[1].get_text(" ", strip=True)

        elif parser_type == "global_rates":
            table = soup.find("table", class_="tabledata")
            if table:
                for row in table.find_all("tr"):
                    if "%" in row.get_text(" ", strip=True):
                        value_text = row.get_text(" ", strip=True)
                        break

            if not value_text:
                match = re.search(r"(\d+[.,]\d+)\s?%", soup.get_text(" ", strip=True))
                if match:
                    return float(match.group(1).replace(",", "."))

        return clean_float(value_text)
    except Exception as exc:
        log(f"Erreur scraping {url}: {exc}")
        return None


def fetch_yahoo_data(ticker: str, period: str = "1y") -> tuple[float | None, pd.Series | None]:
    try:
        import yfinance as yf

        ticker_obj = yf.Ticker(ticker)
        history = ticker_obj.history(period=period)
        if history.empty:
            log(f"Aucune donnee Yahoo pour {ticker}")
            return None, None
        current_value = float(history["Close"].iloc[-1])
        historical_series = history["Close"].dropna()
        return current_value, historical_series
    except Exception as exc:
        log(f"Erreur Yahoo Finance {ticker}: {exc}")
        return None, None


ECB_API_URL = "https://data-api.ecb.europa.eu/service/data/{dataflow}/{series_key}"


def fetch_ecb_history(dataflow: str, series_key: str, months: int = 13) -> pd.Series | None:
    """Recupere l'historique mensuel d'une serie du portail de donnees BCE.

    `dataflow` est le code du jeu de donnees (ex. `FM` pour les Euribor, `IRS`
    pour les taux souverains long terme) et `series_key` la cle complete de la
    serie. Retourne None si la serie est indisponible ou illisible.
    """
    try:
        start_period = (datetime.now() - pd.DateOffset(months=months)).strftime("%Y-%m")
        response = requests.get(
            ECB_API_URL.format(dataflow=dataflow, series_key=series_key),
            params={"format": "csvdata", "startPeriod": start_period},
            headers=HEADERS,
            timeout=30,
        )
        response.raise_for_status()
        frame = pd.read_csv(io.StringIO(response.text))
        if frame.empty:
            return None
        dates = pd.to_datetime(frame["TIME_PERIOD"], format="%Y-%m")
        series = pd.Series(frame["OBS_VALUE"].astype(float).values, index=dates).sort_index()
        return series
    except Exception as exc:
        log(f"Erreur API BCE {dataflow}/{series_key}: {exc}")
        return None


def load_db() -> dict[str, Any]:
    if not DB_FILE.exists():
        return {}
    try:
        with DB_FILE.open("r", encoding="utf-8") as file:
            return json.load(file)
    except Exception:
        return {}


def save_db(db: dict[str, Any]) -> None:
    with DB_FILE.open("w", encoding="utf-8") as file:
        json.dump(db, file, indent=4, ensure_ascii=False)


def load_snapshot() -> dict[str, Any]:
    """Charge un snapshot local optionnel pour forcer valeur et variation 7j."""
    if not SNAPSHOT_FILE.exists():
        return {}
    try:
        with SNAPSHOT_FILE.open("r", encoding="utf-8") as file:
            payload = json.load(file)
            return payload.get("indicators", payload)
    except Exception as exc:
        log(f"Snapshot taux ignore: {exc}")
        return {}


def update_db_get_series(db: dict[str, Any], key: str, value: float | None, date_str: str) -> tuple[dict[str, Any], pd.Series]:
    if key not in db:
        db[key] = {}

    if value is not None:
        db[key][date_str] = float(value)

    dates = []
    values = []
    for stored_date in sorted(db[key].keys()):
        try:
            dates.append(datetime.strptime(stored_date, "%Y-%m-%d"))
            values.append(float(db[key][stored_date]))
        except Exception:
            continue

    return db, pd.Series(values, index=dates)


def calculate_weekly_variation(history: pd.Series | None, current_value: float) -> float:
    """Ecart entre la valeur courante et le point d'historique le plus proche d'il y a 7 jours (0.0 si historique insuffisant)."""
    if history is None or len(history) < 2:
        return 0.0
    try:
        target_date = history.index[-1] - pd.Timedelta(days=7)
        index_position = history.index.get_indexer([target_date], method="nearest")[0]
        return float(current_value - history.iloc[index_position])
    except Exception:
        return 0.0


def has_chartable_history(series: pd.Series | None, min_points: int = 20) -> bool:
    return series is not None and len(series.dropna()) >= min_points


def make_chart_base64(series: pd.Series | None, title: str = "", min_points: int = 20) -> str:
    """Rend un sparkline PNG (encode base64) de la serie, ou une chaine vide si l'historique est trop court.

    La couleur de la courbe est verte si la serie progresse sur la periode, rouge sinon.
    """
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

    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_visible(False)
    ax.spines["bottom"].set_color("#dddddd")
    ax.grid(axis="y", linestyle="-", alpha=0.35, color="#eeeeee")
    ax.tick_params(axis="y", length=0, labelsize=7, colors="#777777")
    ax.tick_params(axis="x", length=0, labelsize=7, colors="#777777")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b"))

    plt.tight_layout(pad=0.4)

    buffer = io.BytesIO()
    plt.savefig(buffer, format="png", dpi=110)
    plt.close(fig)
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def collect_market_rates_data() -> list[dict[str, Any]]:
    """Collecte tous les indicateurs de `CONFIG` (taux, devises, indices) et retourne leur niveau + variation 7j.

    Les valeurs scrapees sont persistees dans `memoire_taux.json` pour reconstituer
    un historique ; en cas d'echec de scraping, la derniere valeur memorisee est
    reutilisee. Un `taux_snapshot.json` optionnel permet de forcer valeur et
    variation manuellement. Les series Euribor et l'OAT 10 ans sont enrichies
    d'un historique 12 mois via l'API BCE pour alimenter les courbes.
    """
    db = load_db()
    snapshot = load_snapshot()
    today = datetime.now().strftime("%Y-%m-%d")
    final_data = []

    for item in CONFIG:
        key = item["key"]
        label = item["label"]
        log(f"Traitement : {label}")

        current_value = None
        history = None
        chart_history = None

        if item["type"] == "yahoo":
            current_value, history = fetch_yahoo_data(ticker=item["ticker"], period=item.get("period", "1y"))
        else:
            current_value = scrape_website(item["url"], item["type"])
            if current_value is not None:
                db, history = update_db_get_series(db, key, current_value, today)
            elif key in db and db[key]:
                current_value = list(db[key].values())[-1]
                _, history = update_db_get_series(db, key, current_value, today)
                log(f"Valeur memoire utilisee pour {label}")

        if current_value is None:
            log(f"Indicateur ignore : {label}")
            continue

        if item.get("ecb_dataflow") and item.get("ecb_key"):
            chart_history = fetch_ecb_history(item["ecb_dataflow"], item["ecb_key"])
            if chart_history is not None:
                chart_history = pd.concat(
                    [chart_history, pd.Series([float(current_value)], index=[datetime.now()])]
                )

        weekly_diff = calculate_weekly_variation(history, current_value)
        manual = snapshot.get(key, {})
        if manual:
            try:
                current_value = float(manual.get("value", current_value))
                weekly_diff = float(manual.get("weekly_diff", weekly_diff))
                log(f"Snapshot taux utilise pour {label}")
            except Exception as exc:
                log(f"Snapshot taux invalide pour {label}: {exc}")

        final_data.append(
            {
                "label": label,
                "value": current_value,
                "weekly_diff": weekly_diff,
                "history": history,
                "chart_history": chart_history,
                "is_index": bool(item.get("is_index", False)),
            }
        )

    save_db(db)
    return final_data


def format_number(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}".replace(".", ",")


def _trend_label(diff: float, is_index: bool = False, label: str = "") -> tuple[str, str]:
    if "/ EUR" in label:
        threshold = 0.0005
    elif is_index:
        threshold = 0.20
    else:
        threshold = 0.005
    if diff > threshold:
        return "Hausse", "#008000"
    if diff < -threshold:
        return "Baisse", "#db0011"
    return "Stable", "#666666"


def _find_indicator(data: list[dict[str, Any]], label: str) -> dict[str, Any] | None:
    for item in data:
        if item["label"] == label:
            return item
    return None


def _format_trend_item(item: dict[str, Any] | None) -> str | None:
    if not item:
        return None
    decimals = 2 if item["is_index"] else 4
    trend, _ = _trend_label(item["weekly_diff"], item["is_index"], item["label"])
    sign = "+" if item["weekly_diff"] >= 0 else ""
    return f"{item['label']} : {trend.lower()} sur 7j ({sign}{format_number(item['weekly_diff'], decimals)})"


def generate_taux_commentary(data: list[dict[str, Any]]) -> tuple[str, list[tuple[str, str]]]:
    """Produit une lecture metier courte des tendances de taux disponibles."""
    bce = _find_indicator(data, "TAUX BCE")
    fed = _find_indicator(data, "TAUX FED")
    estr = _find_indicator(data, "ESTER (€STR)")
    sonia = _find_indicator(data, "SONIA")
    oat = _find_indicator(data, "OAT 10 ANS (FR)")
    euribor_items = [
        _find_indicator(data, "Euribor 3M"),
        _find_indicator(data, "Euribor 6M"),
        _find_indicator(data, "Euribor 12M"),
    ]
    fx_items = [
        _find_indicator(data, "GBP / EUR"),
        _find_indicator(data, "USD / EUR"),
        _find_indicator(data, "CZK / EUR"),
        _find_indicator(data, "PLN / EUR"),
        _find_indicator(data, "DXY (Dollar Index)"),
    ]
    vix = _find_indicator(data, "VIX (Indice de la peur)")

    active_euribor = [item for item in euribor_items if item]
    avg_euribor = (
        sum(item["weekly_diff"] for item in active_euribor) / len(active_euribor)
        if active_euribor
        else 0.0
    )

    if active_euribor and avg_euribor > 0.01:
        intro = "Les taux courts euro se retendent légèrement sur 7 jours."
    elif active_euribor and avg_euribor < -0.01:
        intro = "Les taux courts euro se détendent sur 7 jours."
    elif active_euribor:
        intro = "Les taux courts euro sont globalement stables sur 7 jours."
    else:
        intro = "Les données disponibles ne permettent pas d'établir une tendance nette sur les taux courts euro."

    if oat:
        oat_trend, _ = _trend_label(oat["weekly_diff"], oat["is_index"], oat["label"])
        intro += f" L'OAT 10 ans France est en {oat_trend.lower()} sur la semaine."

    if vix:
        if vix["value"] >= 25:
            intro += " Le niveau du VIX signale encore un stress de marché élevé."
        elif vix["value"] <= 15:
            intro += " Le niveau du VIX reste compatible avec un environnement de marché calme."
        else:
            intro += " Le VIX se situe dans une zone intermédiaire."

    buckets = [
        (
            "Politique monétaire",
            "; ".join(filter(None, [_format_trend_item(bce), _format_trend_item(fed)]))
            or "Pas de variation exploitable détectée sur les taux directeurs suivis.",
        ),
        (
            "Taux courts",
            "; ".join(filter(None, [_format_trend_item(estr), _format_trend_item(sonia), *[_format_trend_item(item) for item in euribor_items]]))
            or "Pas de signal exploitable sur les taux courts suivis.",
        ),
        (
            "Taux longs",
            _format_trend_item(oat) or "Pas de signal exploitable sur l'OAT 10 ans France.",
        ),
        (
            "Devises & dollar",
            "; ".join(filter(None, [_format_trend_item(item) for item in fx_items]))
            or "Pas de signal exploitable sur les devises suivies.",
        ),
        (
            "Stress de marché",
            _format_trend_item(vix) or "Pas de signal exploitable sur le VIX.",
        ),
    ]

    return intro, buckets


def _is_compact_rate_indicator(label: str) -> bool:
    priority_terms = (
        "TAUX BCE",
        "TAUX FED",
        "ESTER",
        "OAT 10",
        "Euribor 3M",
        "Euribor 12M",
        "VIX",
    )
    return any(term in label for term in priority_terms)


def _build_compact_rates_html(data: list[dict[str, Any]]) -> str:
    selected = [item for item in data if _is_compact_rate_indicator(item["label"])]
    if not selected:
        selected = data[:6]

    cells = ""
    for index, item in enumerate(selected[:6], start=1):
        decimals = 2 if item["is_index"] else 4
        diff = item["weekly_diff"]
        color = "#008000" if diff >= 0 else "#db0011"
        sign = "+" if diff >= 0 else ""
        cells += f"""
        <td width="33.33%" valign="top" style="padding:8px 9px;border:1px solid #eeeeee;font-family:{FONT};">
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                <tr><td style="font-family:{FONT};font-size:11px;line-height:15px;color:#667085;font-weight:bold;">{escape(item["label"]).upper()}</td></tr>
                <tr><td style="font-family:{FONT};font-size:17px;line-height:22px;color:#333333;font-weight:bold;padding-top:2px;">{format_number(item["value"], decimals)}</td></tr>
                <tr><td style="font-family:{FONT};font-size:12px;line-height:16px;color:{color};">7j : {sign}{format_number(diff, decimals)}</td></tr>
            </table>
        </td>
        """
        if index % 3 == 0 and index != min(len(selected), 6):
            cells += "</tr><tr>"

    return f"""
    {dark_header("Indicateurs cles")}
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;font-family:{FONT};font-size:13px;margin-bottom:24px;">
        <tr>{cells}</tr>
    </table>
    """


def generate_taux_html(data: list[dict[str, Any]] | None = None) -> str:
    """Genere le bloc HTML Marche des taux.

    Si data vaut None, les indicateurs sont collectes avant generation.
    """
    if data is None:
        data = collect_market_rates_data()

    date_fr = datetime.now().strftime("%d/%m/%Y")

    if not data:
        return f"""
        <div style="font-family:{FONT};">
            <h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">2. Marché des taux</h2>
            <p style="font-family:{FONT};font-size:13px;color:#555555;margin:0;">Données temporairement indisponibles pour le marché des taux le {date_fr}.</p>
        </div>
        """

    charts_html = ""
    chart_count = 0
    for item in data:
        decimals = 2 if item["is_index"] else 4
        diff = item["weekly_diff"]
        color = "#008000" if diff >= 0 else "#db0011"
        sign = "+" if diff >= 0 else ""
        chart_series = item.get("chart_history")
        if chart_series is not None:
            chart_base64 = make_chart_base64(chart_series, item["label"], min_points=6)
        else:
            chart_base64 = make_chart_base64(item["history"], item["label"])
        chart_img_html = ""
        if chart_base64:
            chart_img_html = f"""
            <img src="data:image/png;base64,{chart_base64}"
                 alt="Graphique {item["label"]}"
                 style="width:100%;height:auto;display:block;margin-top:8px;border:0;">
            """
        else:
            continue

        chart_count += 1
        charts_html += f"""
        <td width="50%" valign="top" style="padding:10px;border:1px solid #eeeeee;">
            <div style="font-size:12px;font-weight:bold;color:#666666;margin-bottom:5px;">{item["label"]}</div>
            <div style="font-size:20px;font-weight:bold;color:#333333;">
                {format_number(item["value"], decimals)}
            </div>
            <div style="font-size:11px;color:{color};margin-bottom:8px;">
                Variation 7j : {sign}{format_number(diff, decimals)}
            </div>
            {chart_img_html}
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
    compact_rates_html = _build_compact_rates_html(data)
    trend_rows = ""
    for label, detail in trend_buckets:
        trend_rows += f"""
        <tr>
            <td style="padding:8px 10px;border-bottom:1px solid #eeeeee;font-weight:bold;color:{AURA_COLOR};">{escape(label)}</td>
            <td style="padding:8px 10px;border-bottom:1px solid #eeeeee;color:#333333;line-height:1.45;">{escape(detail)}</td>
        </tr>
        """

    return f"""
    <div style="font-family:{FONT};">
        <h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">2. Marché des taux</h2>
        <p style="font-family:{FONT};font-size:13px;color:#555555;margin:0 0 20px 0;">
            Mise à jour du <strong>{date_fr}</strong>. Les variations sont calculées sur 7 jours lorsque l'historique est disponible.
        </p>
        {highlight_box("À retenir", escape(commentary))}
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;font-family:{FONT};font-size:13px;border:1px solid #e8e5dc;margin-bottom:20px;">
            <tr>
                <th align="left" bgcolor="{AURA_COLOR}" style="background-color:{AURA_COLOR};color:#ffffff;font-family:{FONT};padding:10px;border-bottom:1px solid #dddddd;">Bloc</th>
                <th align="left" bgcolor="{AURA_COLOR}" style="background-color:{AURA_COLOR};color:#ffffff;font-family:{FONT};padding:10px;border-bottom:1px solid #dddddd;">Tendance à surveiller</th>
            </tr>
            {trend_rows}
        </table>
        {compact_rates_html}
        {charts_section}
    </div>
    """
