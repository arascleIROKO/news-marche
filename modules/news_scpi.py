#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Collecte des actualites SCPI depuis Google News et helpers de rendu partages.

Ce module est la couche de collecte commune aux deux newsletters :

- `collect_scpi_news()` interroge Google News (flux RSS) par rubrique
  (`SCPI_CATEGORIES`), filtre les resultats sur les termes SCPI pertinents
  (`SCPI_RELEVANCE_TERMS`) et deduplique par lien ;
- les helpers `_format_date`, `_group_by_category` et `_build_news_rows`
  sont reutilises par `weekly_scpi.py` et `scpi_daily.py`.

La fenetre de collecte et le nombre d'articles par rubrique sont passes en
parametres par les appelants (24h pour le daily historique, 168h pour l'hebdo).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import escape
import sys
from typing import Any
from urllib.parse import quote_plus
from xml.etree import ElementTree

import requests

from modules.email_builder import FONT


AURA_COLOR = "#071429"
MAX_ITEMS_PER_CATEGORY = 4
LOOKBACK_HOURS = 24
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
    """Construit l'URL du flux RSS Google News pour une requete et une fenetre donnees (arrondie au jour superieur)."""
    days = max(1, -(-lookback_hours // 24))
    search = quote_plus(f'{query} when:{days}d')
    return f"https://news.google.com/rss/search?q={search}&hl=fr&gl=FR&ceid=FR:fr"


def _is_scpi_relevant(title: str, source: str) -> bool:
    """Vrai si le titre ou la source contient l'un des `SCPI_RELEVANCE_TERMS` (filtre anti-bruit)."""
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
    """Regroupe les articles par libelle de rubrique, en preservant l'ordre de `SCPI_CATEGORIES`."""
    grouped: dict[str, list[dict[str, Any]]] = {category["label"]: [] for category in SCPI_CATEGORIES}
    for item in news:
        grouped.setdefault(item["category_label"], []).append(item)
    return grouped


def _build_news_rows(grouped: dict[str, list[dict[str, Any]]]) -> str:
    """Rend les lignes <tr> de la liste d'articles groupee par rubrique (partage avec la newsletter hebdo)."""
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
