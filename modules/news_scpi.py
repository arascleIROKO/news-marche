#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Generation du bloc HTML de synthese SCPI a partir de flux publics."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import escape
import sys
from typing import Any
from urllib.parse import quote_plus
from xml.etree import ElementTree

import requests

from modules.email_builder import FONT, highlight_box
from modules.llm import chat_completion


AURA_COLOR = "#071429"
ACCENT_COLOR = "#00C982"
MAX_ITEMS_PER_CATEGORY = 4
LOOKBACK_HOURS = 24
WEEKLY_LOOKBACK_HOURS = 168
WEEKLY_MAX_ITEMS_PER_CATEGORY = 8
SCPI_RELEVANCE_TERMS = (
    # Terme générique obligatoire
    "scpi",
    "société civile de placement immobilier",
    "societe civile de placement immobilier",
    "pierre-papier",
    "pierre papier",
    "pierrepapier",
    "aspim",
    "reim",
    # Sociétés de gestion
    "corum",
    "iroko",
    "primonial",
    "perial",
    "sofidynamic",
    "sofidy",
    "remake",
    "euryale",
    "aestiam",
    "la française",
    "la francaise",
    "paref",
    "norma capital",
    "alderan",
    "atland",
    "arkéa reim",
    "arkea reim",
    "advenis",
    "sogenial",
    "mata capital",
    "foyer reim",
    "inter gestion",
    "swiss life reim",
    "amundi immobilier",
    "bnp paribas reim",
    "axa reim",
    "fiducial",
    "epargne pierre",
    "theoreim",
    "novaxia",
    "immovalor",
    # Produits phares
    "iroko zen",
    "iroko atlas",
    "corum origin",
    "corum eurion",
    "corum xl",
    "primopierre",
    "primovie",
    "immorente",
    "transitions europe",
    "osmo energie",
)

SCPI_CATEGORIES = [
    {
        "key": "corporate_reglementaire",
        "label": "Corporate, juridique & réglementaire",
        "query": 'SCPI (juridique OR réglementation OR doctrine OR ASPIM OR sanction OR AMF OR "société de gestion" OR agrément OR fusion OR dissolution)',
        "watch": "doctrines ASPIM/AMF, sanctions SGP, gouvernance, changements réglementaires",
    },
    {
        "key": "prix_collecte_remboursement",
        "label": "Prix de parts, collecte & remboursement",
        "query": 'SCPI ("prix de part" OR "prix des parts" OR revalorisation OR décote OR "collecte nette" OR "fermeture de la collecte" OR remboursement OR retrait OR "marché secondaire")',
        "watch": "augmentation ou baisse de prix de parts, fermeture de collecte, files de retrait, mécanismes de remboursement",
    },
    {
        "key": "acquisitions_cessions",
        "label": "Acquisitions & cessions immobilières",
        "query": 'SCPI (acquisition OR cession OR "acte en mains" OR arbitrage OR "TOF" OR "taux d\'occupation" OR bureaux OR logistique OR santé OR hôtel OR commerce)',
        "watch": "transactions, arbitrages, localisation, typologie d'actifs, volumes annoncés",
    },
    {
        "key": "performance_distribution",
        "label": "Performance, TD & collecte",
        "query": 'SCPI ("taux de distribution" OR "TD 2025" OR "TD 2026" OR dividende OR performance OR capitalisation OR "taux de rendement interne")',
        "watch": "TD, performance, collecte, capitalisation, évolution des distributions",
    },
    {
        "key": "nouveautes_lancements",
        "label": "Nouveautés & lancements",
        "query": 'SCPI (lancement OR "nouvelle SCPI" OR "sans frais" OR "100 millions" OR "1 milliard" OR franchit OR capitalisation)',
        "watch": "nouvelles SCPI, franchissements de seuils, nouvelles stratégies",
    },
    {
        "key": "marche_taux",
        "label": "Marché & taux",
        "query": 'SCPI (OAT OR "taux immobilier" OR BCE OR "taux d\'intérêt" OR "marché immobilier" OR "investissement immobilier" OR "pierre papier")',
        "watch": "OAT 10 ans, BCE, taux crédit, tendances immobilières de fond",
    },
    {
        "key": "concurrence_top_collecte",
        "label": "Concurrence & top collecte",
        "query": 'SCPI ("top collecte" OR classement OR palmarès OR "meilleures SCPI" OR "parts de marché" OR "collecte nette")',
        "watch": "classements, top collecte, mouvements concurrents, parts de marché",
    },
]


def _find_text(element: ElementTree.Element, tag: str) -> str:
    child = element.find(tag)
    return (child.text or "").strip() if child is not None else ""


def _parse_date(raw_date: str) -> datetime | None:
    if not raw_date:
        return None
    try:
        parsed = parsedate_to_datetime(raw_date)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except Exception:
        return None


def _rss_url(query: str, lookback_hours: int = LOOKBACK_HOURS) -> str:
    days = max(1, -(-lookback_hours // 24))
    search = quote_plus(f'{query} when:{days}d')
    return f"https://news.google.com/rss/search?q={search}&hl=fr&gl=FR&ceid=FR:fr"


def _is_scpi_relevant(title: str, source: str) -> bool:
    haystack = f"{title} {source}".lower()
    return any(term in haystack for term in SCPI_RELEVANCE_TERMS)


def collect_scpi_news(
    lookback_hours: int = LOOKBACK_HOURS,
    max_items_per_category: int = MAX_ITEMS_PER_CATEGORY,
) -> list[dict[str, Any]]:
    """Collecte les actualites SCPI publiees dans la fenetre demandee (24h par defaut)."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    news = []
    seen_links = set()

    for category in SCPI_CATEGORIES:
        try:
            response = requests.get(
                _rss_url(category["query"], lookback_hours), timeout=20, headers={"User-Agent": "Mozilla/5.0"}
            )
            response.raise_for_status()
            root = ElementTree.fromstring(response.content)
        except Exception as exc:
            print(f"[WARN] Collecte Google News SCPI impossible ({category['key']}): {exc}", file=sys.stderr)
            continue

        category_items = []
        for item in root.findall(".//item"):
            title = _find_text(item, "title")
            link = _find_text(item, "link")
            source = _find_text(item, "source")
            published_at = _parse_date(_find_text(item, "pubDate"))
            if not title or not link or link in seen_links:
                continue
            if not _is_scpi_relevant(title, source):
                continue
            if published_at is None or published_at < cutoff:
                continue

            seen_links.add(link)
            category_items.append(
                {
                    "title": title,
                    "link": link,
                    "source": source or "Source non précisée",
                    "published_at": published_at,
                    "category_key": category["key"],
                    "category_label": category["label"],
                }
            )

        category_items.sort(key=lambda item: item["published_at"], reverse=True)
        news.extend(category_items[:max_items_per_category])

    news.sort(key=lambda item: item["published_at"], reverse=True)
    return news


def _format_date(value: datetime | None) -> str:
    if not value:
        return "Date non précisée"
    return value.astimezone().strftime("%d/%m/%Y %H:%M")


def _group_by_category(news: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {category["label"]: [] for category in SCPI_CATEGORIES}
    for item in news:
        grouped.setdefault(item["category_label"], []).append(item)
    return grouped


WEEKLY_SCPI_SYSTEM_PROMPT = """Tu es analyste senior du marche des SCPI en France.
Tu rediges la section SCPI d'une newsletter hebdomadaire destinee a des professionnels de l'epargne immobiliere.

Regles imperatives :
- Tu t'appuies exclusivement sur les titres, sources et dates fournis.
- Tu n'inventes aucun chiffre, evenement, tendance ou nom qui n'est pas dans les sources.
- Tu cites les sources dans le texte avec leur numero, par exemple [1] ou [2]. Les liens complets sont listes sous la synthese.
- Tu ecris comme un article de newsletter, pas comme une liste de puces.
- Tu expliques ce que l'actualite suggere pour le marche SCPI : collecte, prix de parts, liquidite, rendement, acquisitions, reglementation, concurrence et strategies des societes de gestion.
- Vise 500 a 800 mots si la matiere le permet. Si la semaine est pauvre, dis-le clairement.

Format de sortie :
- Sous-titres de section sur une ligne seule, prefixes par "### " (3 a 5 sections).
- Commence par "### Lecture de marche".
- Termine par "### Points de vigilance".
- Paragraphes separes par une ligne vide."""


def _build_weekly_scpi_corpus(news: list[dict[str, Any]], lookback_hours: int) -> str:
    date_fr = datetime.now().strftime("%d/%m/%Y")
    lines = [f"Date : {date_fr}. Fenetre de veille : {lookback_hours} heures.", ""]
    for index, item in enumerate(news, start=1):
        lines.append(f"--- Source [{index}] ---")
        lines.append(f"Rubrique : {item['category_label']}")
        lines.append(f"Titre : {item['title']}")
        lines.append(f"Source : {item['source']}")
        lines.append(f"Lien : {item['link']}")
        lines.append(f"Publie : {_format_date(item['published_at'])}")
        lines.append("")
    return "\n".join(lines)


def generate_weekly_scpi_synthesis(news: list[dict[str, Any]], lookback_hours: int) -> str | None:
    if not news:
        return None
    return chat_completion(
        WEEKLY_SCPI_SYSTEM_PROMPT,
        "Voici les actualites SCPI de la semaine. Redige la synthese editoriale hebdomadaire, "
        "en citant les sources par numero.\n\n"
        + _build_weekly_scpi_corpus(news, lookback_hours),
        max_tokens=2200,
    )


def generate_scpi_commentary(news: list[dict[str, Any]], lookback_hours: int = LOOKBACK_HOURS) -> tuple[str, list[str]]:
    grouped = _group_by_category(news)
    active = [(label, len(items)) for label, items in grouped.items() if items]

    if not active:
        return (
            "Aucune actualité SCPI publiée dans les dernières 24h n'a été détectée dans les flux suivis.",
            [],
        )

    active_labels = [label for label, _ in active[:3]]
    total = sum(count for _, count in active)
    intro = (
        f"{total} actualité(s) SCPI publiée(s) dans les dernières 24h ont été détectées. "
        f"Les signaux les plus visibles concernent : {', '.join(active_labels)}."
    )
    bullets = []
    for label, items in grouped.items():
        if items:
            first = items[0]
            bullets.append(f"{label} : {first['source']} - {first['title']}")
    return intro, bullets[:5]


def _build_watchlist_html(grouped: dict[str, list[dict[str, Any]]]) -> str:
    items_html = ""
    for category in SCPI_CATEGORIES:
        count = len(grouped.get(category["label"], []))
        status = f"{count} news détectée(s)" if count else "aucune news 24h détectée"
        items_html += f"""
        <tr>
            <td style="padding:7px 9px;border-bottom:1px solid #eeeeee;font-weight:bold;">{escape(category["label"])}</td>
            <td style="padding:7px 9px;border-bottom:1px solid #eeeeee;color:#555555;">{escape(category["watch"])}</td>
            <td style="padding:7px 9px;border-bottom:1px solid #eeeeee;text-align:right;color:#555555;">{status}</td>
        </tr>
        """
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;font-family:{FONT};font-size:12px;border:1px solid #eeeeee;margin-top:12px;">
        <tr>
            <th align="left" bgcolor="#f9f9f9" style="background-color:#f9f9f9;font-family:{FONT};padding:8px 9px;border-bottom:1px solid #dddddd;">Rubrique</th>
            <th align="left" bgcolor="#f9f9f9" style="background-color:#f9f9f9;font-family:{FONT};padding:8px 9px;border-bottom:1px solid #dddddd;">Ce qu'on surveille</th>
            <th align="right" bgcolor="#f9f9f9" style="background-color:#f9f9f9;font-family:{FONT};padding:8px 9px;border-bottom:1px solid #dddddd;">Signal 24h</th>
        </tr>
        {items_html}
    </table>
    """


def _build_news_rows(grouped: dict[str, list[dict[str, Any]]]) -> str:
    rows = ""
    for label, items in grouped.items():
        if not items:
            continue
        rows += f"""
        <tr>
            <td bgcolor="#f5f7fb" style="padding:9px 10px;background-color:#f5f7fb;font-family:{FONT};color:{AURA_COLOR};font-weight:bold;border-top:1px solid #dddddd;">
                {escape(label)}
            </td>
        </tr>
        """
        for item in items:
            rows += f"""
            <tr>
                <td style="padding:10px;border-bottom:1px solid #eeeeee;font-family:{FONT};">
                    <a href="{escape(item["link"])}" style="font-family:{FONT};color:{AURA_COLOR};font-weight:bold;text-decoration:none;">
                        {escape(item["title"])}
                    </a>
                    <br>
                    <span style="font-family:{FONT};font-size:12px;color:#666666;">
                        {escape(item["source"])} - {_format_date(item["published_at"])}
                    </span>
                </td>
            </tr>
            """
    return rows


def generate_scpi_html(news: list[dict[str, Any]] | None = None) -> str:
    if news is None:
        news = collect_scpi_news()

    date_fr = datetime.now().strftime("%d/%m/%Y")
    grouped = _group_by_category(news)
    commentary, bullets = generate_scpi_commentary(news)
    bullet_html = "".join(f"<li style=\"margin-bottom:6px;\">{escape(item)}</li>" for item in bullets)
    news_rows = _build_news_rows(grouped)
    watchlist_html = _build_watchlist_html(grouped)

    if not news_rows:
        news_rows = """
        <tr>
            <td style="padding:10px;color:#555555;">
                Aucune actualité SCPI datée des dernières 24h n'a été trouvée dans les flux suivis.
            </td>
        </tr>
        """

    box_body = f"""
        {escape(commentary)}
        <ul style="font-family:{FONT};font-size:13px;line-height:18px;color:#333333;margin:10px 0 0 18px;padding:0;">
            {bullet_html}
        </ul>
    """

    return f"""
    <div style="font-family:{FONT};">
        <h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">3. News journalière SCPI</h2>
        <p style="font-family:{FONT};font-size:13px;color:#555555;margin:0 0 16px 0;">
            Actualités publiques publiées dans les <strong>dernières 24h</strong>, relevées au <strong>{date_fr}</strong>.
        </p>
        {highlight_box("À retenir", box_body)}
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;font-family:{FONT};font-size:13px;border:1px solid #eeeeee;">
            {news_rows}
        </table>
        {watchlist_html}
    </div>
    """
