#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Generation du bloc HTML de synthese des marches financiers."""

from __future__ import annotations

from datetime import datetime
from html import escape
from typing import Any

from modules.email_builder import FONT, highlight_box


AURA_COLOR = "#071429"

MARKET_CONFIG = [
    {"label": "CAC 40", "ticker": "^FCHI"},
    {"label": "Euro Stoxx 50", "ticker": "^STOXX50E"},
    {"label": "S&P 500", "ticker": "^GSPC"},
    {"label": "Nasdaq Composite", "ticker": "^IXIC"},
    {"label": "VIX", "ticker": "^VIX"},
    {"label": "Pétrole Brent", "ticker": "BZ=F"},
    {"label": "EUR/USD", "ticker": "EURUSD=X"},
]


def collect_financial_markets_data() -> list[dict[str, Any]]:
    """Recupere niveaux et variations (seance + semaine) des indices de `MARKET_CONFIG` via Yahoo Finance.

    Retourne une liste vide si `yfinance` est absent ou si aucune donnee n'est
    disponible ; chaque ticker en echec est simplement ignore.
    """
    try:
        import yfinance as yf
    except ImportError:
        return []

    data = []
    for item in MARKET_CONFIG:
        try:
            history = yf.Ticker(item["ticker"]).history(period="10d")
            if history.empty:
                continue

            close = history["Close"].dropna()
            if close.empty:
                continue

            current = float(close.iloc[-1])
            previous = float(close.iloc[-2]) if len(close) >= 2 else current
            week_reference = float(close.iloc[-6]) if len(close) >= 6 else float(close.iloc[0])
            variation = ((current - previous) / previous * 100) if previous else 0.0
            weekly_variation = ((current - week_reference) / week_reference * 100) if week_reference else 0.0
            data.append(
                {
                    "label": item["label"],
                    "ticker": item["ticker"],
                    "value": current,
                    "variation_pct": variation,
                    "weekly_variation_pct": weekly_variation,
                }
            )
        except Exception:
            continue
    return data


def format_value(label: str, value: float) -> str:
    if label == "EUR/USD":
        return f"{value:.4f}".replace(".", ",")
    if label == "VIX":
        return f"{value:.2f}".replace(".", ",")
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def _by_label(data: list[dict[str, Any]], label: str) -> dict[str, Any] | None:
    for item in data:
        if item["label"] == label:
            return item
    return None


def _format_pct(value: float) -> str:
    sign = "+" if value >= 0 else ""
    return f"{sign}{value:.2f}%"


def generate_market_commentary(data: list[dict[str, Any]]) -> str:
    """Redige une lecture de marche deterministe (sans LLM) a partir des indices actions, du VIX, du Brent et de l'EUR/USD."""
    equity_labels = {"CAC 40", "Euro Stoxx 50", "S&P 500", "Nasdaq Composite"}
    equities = [item for item in data if item["label"] in equity_labels]
    if not equities:
        return "Les donnees actions ne sont pas suffisantes pour etablir une lecture de marche fiable aujourd'hui."

    avg_equity = sum(item.get("weekly_variation_pct", item["variation_pct"]) for item in equities) / len(equities)
    best = max(equities, key=lambda item: item.get("weekly_variation_pct", item["variation_pct"]))
    worst = min(equities, key=lambda item: item.get("weekly_variation_pct", item["variation_pct"]))
    vix = _by_label(data, "VIX")
    brent = _by_label(data, "Pétrole Brent")
    eurusd = _by_label(data, "EUR/USD")

    if avg_equity > 0.4:
        tone = "Les indices actions progressent nettement"
    elif avg_equity > 0.1:
        tone = "Les indices actions sont globalement bien orientés"
    elif avg_equity < -0.4:
        tone = "Les indices actions reculent nettement"
    elif avg_equity < -0.1:
        tone = "Les indices actions sont globalement sous pression"
    else:
        tone = "Les indices actions évoluent sans direction marquée"

    details = [
        f"{tone} sur la semaine, avec une variation moyenne de {_format_pct(avg_equity)} sur les principaux indices suivis.",
        f"Le meilleur comportement hebdomadaire vient de {best['label']} ({_format_pct(best.get('weekly_variation_pct', best['variation_pct']))}), tandis que {worst['label']} est le plus faible ({_format_pct(worst.get('weekly_variation_pct', worst['variation_pct']))}).",
    ]

    if vix:
        if vix["value"] >= 25:
            details.append(f"Le VIX reste élevé à {format_value('VIX', vix['value'])}, signalant une volatilité encore tendue.")
        elif vix["value"] <= 15:
            details.append(f"Le VIX est bas à {format_value('VIX', vix['value'])}, ce qui traduit un marché plutôt calme.")
        else:
            details.append(f"Le VIX ressort à {format_value('VIX', vix['value'])}, dans une zone intermédiaire.")

    if brent:
        brent_weekly = brent.get("weekly_variation_pct", brent["variation_pct"])
        move = "en hausse" if brent_weekly >= 0 else "en baisse"
        details.append(f"Le Brent est {move} sur la semaine ({_format_pct(brent_weekly)}), un point à surveiller pour l'inflation et les taux.")

    if eurusd:
        eurusd_weekly = eurusd.get("weekly_variation_pct", eurusd["variation_pct"])
        move = "se renforce" if eurusd_weekly >= 0 else "se replie"
        details.append(f"L'euro {move} face au dollar sur la semaine ({_format_pct(eurusd_weekly)}).")

    return " ".join(details)


def generate_financial_markets_html(data: list[dict[str, Any]] | None = None) -> str:
    """Genere le bloc HTML "Synthese des marches financiers".

    Si `data` vaut None, les donnees sont collectees avant generation. Retourne
    un bloc "donnees indisponibles" si aucune donnee n'est disponible.
    """
    if data is None:
        data = collect_financial_markets_data()

    date_fr = datetime.now().strftime("%d/%m/%Y")
    if not data:
        return f"""
        <div style="font-family:{FONT};">
            <h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">1. Synthèse des marchés financiers</h2>
            <p style="font-family:{FONT};font-size:13px;color:#555555;margin:0;">Données temporairement indisponibles pour les marchés financiers le {date_fr}.</p>
        </div>
        """

    rows = ""
    for item in data:
        variation = item["variation_pct"]
        weekly_variation = item.get("weekly_variation_pct", variation)
        day_color = "#008000" if variation >= 0 else "#db0011"
        week_color = "#008000" if weekly_variation >= 0 else "#db0011"
        day_sign = "+" if variation >= 0 else ""
        week_sign = "+" if weekly_variation >= 0 else ""
        rows += f"""
        <tr>
            <td style="padding:8px 10px;border-bottom:1px solid #eeeeee;">{item["label"]}</td>
            <td style="padding:8px 10px;border-bottom:1px solid #eeeeee;text-align:right;font-weight:bold;">
                {format_value(item["label"], item["value"])}
            </td>
            <td style="padding:8px 10px;border-bottom:1px solid #eeeeee;text-align:right;color:{day_color};">
                {day_sign}{variation:.2f}%
            </td>
            <td style="padding:8px 10px;border-bottom:1px solid #eeeeee;text-align:right;color:{week_color};">
                {week_sign}{weekly_variation:.2f}%
            </td>
        </tr>
        """

    commentary = escape(generate_market_commentary(data))

    return f"""
    <div style="font-family:{FONT};">
        <h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">1. Synthèse des marchés financiers</h2>
        <p style="font-family:{FONT};font-size:13px;color:#555555;margin:0 0 16px 0;">
            Mise à jour du <strong>{date_fr}</strong>. Lecture macro hebdomadaire avec rappel de la dernière séance.
        </p>
        {highlight_box("À retenir", commentary)}
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;font-family:{FONT};font-size:13px;border:1px solid #e8e5dc;">
            <tr>
                <th align="left" bgcolor="{AURA_COLOR}" style="background-color:{AURA_COLOR};color:#ffffff;font-family:{FONT};padding:10px;border-bottom:1px solid #dddddd;">Indicateur</th>
                <th align="right" bgcolor="{AURA_COLOR}" style="background-color:{AURA_COLOR};color:#ffffff;font-family:{FONT};padding:10px;border-bottom:1px solid #dddddd;">Dernier niveau</th>
                <th align="right" bgcolor="{AURA_COLOR}" style="background-color:{AURA_COLOR};color:#ffffff;font-family:{FONT};padding:10px;border-bottom:1px solid #dddddd;">Var. séance</th>
                <th align="right" bgcolor="{AURA_COLOR}" style="background-color:{AURA_COLOR};color:#ffffff;font-family:{FONT};padding:10px;border-bottom:1px solid #dddddd;">Var. semaine</th>
            </tr>
            {rows}
        </table>
    </div>
    """
