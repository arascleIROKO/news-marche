#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Tableau des transactions SCPI annoncees sur les 30 derniers jours (newsletter hebdo).

Chaine de traitement :
1. collecte dediee aux acquisitions et cessions : Bing News et flux d'editeurs (liens
   directs), completes par Google News (liens a decoder, sujets a limitation) ;
2. lecture du texte complet des articles ;
3. extraction structuree par LLM, un appel par article ;
4. controle deterministe : toute valeur absente de l'article est supprimee ;
5. filtre sur la periode, dedoublonnage, calcul du prix/m2 et du rendement, rendu HTML.
"""

from __future__ import annotations

import calendar
import json
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from html import escape
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup

from modules.email_builder import FONT
from modules.llm import chat_completion
from modules.news_scpi import AURA_COLOR, _find_text, _is_scpi_relevant, _parse_date, _rss_url
from modules.scpi_daily import HEADERS, _resolve_article_url

LOOKBACK_DAYS = 30
# Au-dela, une date citee par un article recent releve de l'historique de l'actif.
MAX_SIGNING_AGE_DAYS = 90
MAX_ARTICLES = 60
MAX_TEXT_CHARS = 20000
MIN_TEXT_CHARS = 500
WORKERS = 4
GOOGLE_DECODE_PAUSE_SECONDS = 1.5

PUBLISHER_FEEDS = (
    ("Pierrepapier.fr", "https://www.pierrepapier.fr/feed/"),
    ("Weelim", "https://www.weelim.fr/feed"),
)

BING_QUERIES = (
    "SCPI acquisition immeuble",
    "SCPI acquiert",
    "SCPI acquisition logistique",
    "SCPI acquisition bureaux",
    "SCPI acquisition commerce",
    "SCPI acquisition Allemagne Espagne Pays-Bas Royaume-Uni",
    "SCPI cession immeuble plus-value",
    "SCPI cède immeuble",
)

GOOGLE_QUERIES = (
    "SCPI (acquiert OR acquisition OR acquisitions)",
    "SCPI (cède OR cession OR vend OR arbitrage) immeuble",
    'SCPI ("m²" OR "acte en mains" OR "rendement AEM") acquisition',
    '(Corum OR Sofidy OR Remake OR "Transitions Europe" OR Perial OR Atland OR Alderan) acquiert immeuble',
)

MONTHS = (
    "janvier", "fevrier", "mars", "avril", "mai", "juin",
    "juillet", "aout", "septembre", "octobre", "novembre", "decembre",
)

EXTRACTION_PROMPT = """Tu extrais les transactions immobilieres realisees par des SCPI a partir d'un article de presse.

Reponds uniquement avec un objet JSON : {"transactions": [...]}. Liste vide si l'article n'en decrit aucune.
Une entree par immeuble ou portefeuille achete ou vendu par une SCPI, avec ces champs :
- "scpi" : nom de la SCPI, sans le mot "SCPI" ;
- "operation" : "Acquisition" ou "Cession" ;
- "date" : date de signature de l'operation, "AAAA-MM-JJ" ou "AAAA-MM", seulement si elle est ecrite dans l'article (la date du communique ou de l'annonce n'est pas une date de signature) ;
- "recapitulatif" : true si l'article est un bilan de plusieurs mois (bulletin trimestriel, bilan annuel), false s'il annonce une operation recente ;
- "typologie" : bureaux, commerce, logistique, sante, hotellerie, activite, residentiel, mixte... ;
- "adresse" : rue ou quartier, seulement si ecrit ;
- "ville" : ville, telle qu'ecrite dans l'article ;
- "pays" : pays ;
- "surface_m2" : surface en m2 (nombre) ;
- "prix_eur" : prix en euros (nombre entier, 27,8 M€ = 27800000) ;
- "base_prix" : "acte en mains" ou "hors droits", seulement si ecrit ;
- "loyer_annuel_eur" : loyer annuel total en euros (nombre) ;
- "rendement_pct" : rendement immobilier a l'acquisition en % (nombre).

Regles :
- null pour toute information absente de l'article. N'estime, ne calcule et ne convertis jamais rien.
- Un montant donne seulement dans une autre devise que l'euro vaut null.
- Un total portant sur plusieurs operations n'est pas le prix d'une operation : null.
- Le taux de distribution de la SCPI n'est pas le rendement de l'immeuble.
- Pour une cession, la date et le prix d'achat d'origine ne sont pas ceux de la transaction.
- Ignore les projets non signes et les operations sans SCPI."""


def log(message: str) -> None:
    print(message, file=sys.stderr)


def _normalize(text: Any) -> str:
    """Minuscules sans accents, ponctuation ramenee a des espaces."""
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    ascii_text = "".join(c for c in decomposed if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", ascii_text).strip()


# ---------------------------------------------------------------------------
# Collecte
# ---------------------------------------------------------------------------

# Evite de soumettre au LLM les articles sans rapport avec une transaction.
_TITLE_RE = re.compile(
    r"\b(acqui|cession|cede|vend|vente|achat|achet|invest|arbitrage|plus value|immeuble|actif|trimestre|bulletin|s offre|t[1-4]\b)"
)


def _bing_url(query: str) -> str:
    # interval="9" : articles des 30 derniers jours.
    return (
        "https://www.bing.com/news/search?format=rss&setlang=fr&cc=FR"
        f"&qft=interval%3d%229%22&q={quote_plus(query)}"
    )


def _direct_link(link: str) -> str:
    """Extrait l'URL de l'editeur d'un lien de redirection Bing."""
    parsed = urlparse(link)
    if (parsed.hostname or "").endswith("bing.com"):
        return parse_qs(parsed.query).get("url", [link])[0]
    return link


def _title_key(title: str, source: str) -> str:
    """Cle de dedoublonnage : Google News ajoute " - Source" a la fin du titre."""
    return _normalize(title.removesuffix(f" - {source}"))


def _read_feed(url: str, default_source: str, cutoff: datetime) -> list[dict[str, Any]]:
    response = requests.get(url, timeout=20, headers=HEADERS)
    response.raise_for_status()
    articles = []
    for item in ElementTree.fromstring(response.content).findall(".//item"):
        title, link = _find_text(item, "title"), _direct_link(_find_text(item, "link"))
        published_at = _parse_date(_find_text(item, "pubDate"))
        if not title or not link or published_at is None or published_at < cutoff:
            continue
        if not _is_scpi_relevant(title, "") or not _TITLE_RE.search(_normalize(title)):
            continue
        source = _find_text(item, "source") or default_source
        articles.append({"title": title, "link": link, "source": source, "published_at": published_at})
    return articles


def _decode_google_links(articles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Resout les liens Google un par un et s'arrete au premier refus, sans insister."""
    decoded = []
    for article in articles:
        url = _resolve_article_url(article["link"])
        if not url:
            log(f"[WARN] Decodage Google News interrompu : {len(articles) - len(decoded)} article(s) ignores")
            break
        decoded.append({**article, "link": url})
        time.sleep(GOOGLE_DECODE_PAUSE_SECONDS)
    return decoded


def collect_transaction_articles() -> list[dict[str, Any]]:
    """Articles candidats des 30 derniers jours, du plus recent au plus ancien."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
    feeds = list(PUBLISHER_FEEDS)
    feeds += [("", _bing_url(query)) for query in BING_QUERIES]
    feeds += [("", _rss_url(query, LOOKBACK_DAYS * 24)) for query in GOOGLE_QUERIES]

    articles: dict[str, dict[str, Any]] = {}
    failures = 0
    for name, url in feeds:
        try:
            found = _read_feed(url, name, cutoff)
        except Exception as exc:
            failures += 1
            log(f"[WARN] Flux transactions SCPI indisponible ({url[:80]}): {exc}")
            continue
        for article in found:
            articles.setdefault(_title_key(article["title"], article["source"]), article)
    if failures == len(feeds):
        raise RuntimeError("collecte des articles de transactions indisponible")

    recent = sorted(articles.values(), key=lambda a: a["published_at"], reverse=True)
    google = [a for a in recent if "news.google.com" in a["link"]]
    direct = [a for a in recent if "news.google.com" not in a["link"]]
    unique = {a["link"]: a for a in direct + _decode_google_links(google)}
    return list(unique.values())[:MAX_ARTICLES]


def _fetch_text(url: str) -> str:
    """Texte complet, listes et tableaux compris : surfaces et loyers y figurent souvent."""
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        response.raise_for_status()
    except Exception as exc:
        log(f"[WARN] Article illisible ({url}): {exc}")
        return ""
    soup = BeautifulSoup(response.content, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
        tag.decompose()
    # Certains sites ont une balise <article> quasi vide : on elargit tant que le texte est trop court.
    text = ""
    for root in (soup.find("article"), soup.find("main"), soup.body, soup):
        if root is not None:
            text = root.get_text(" ", strip=True)
            if len(text) >= MIN_TEXT_CHARS:
                break
    return text[:MAX_TEXT_CHARS]


# ---------------------------------------------------------------------------
# Extraction et controle
# ---------------------------------------------------------------------------

_NUMBER_RE = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[   .]\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)"
    r"[   ]*(milliards?|millions?|M(?=[   ]?€)|k(?=[   ]?€))?"
)


def _numbers_in(text: str) -> set[float]:
    """Nombres ecrits dans le texte, multiplicateur (M€, millions, k€) applique."""
    values = set()
    for raw, unit in _NUMBER_RE.findall(text):
        compact = re.sub(r"[   ]", "", raw)
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", compact):
            compact = compact.replace(".", "")
        factor = {"mil": 1e6, "M": 1e6, "k": 1e3}.get(unit[:3], 1.0)
        if unit.startswith("milliard"):
            factor = 1e9
        values.add(float(compact.replace(",", ".")) * factor)
    return values


def _checked_number(value: Any, numbers: set[float]) -> float | None:
    """Garde une valeur seulement si elle est ecrite dans l'article."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value) if any(abs(value - n) <= 0.001 * value for n in numbers) else None


def _checked_text(value: Any, normalized_text: str) -> str:
    needle = _normalize(value)
    return str(value).strip() if needle and f" {needle} " in f" {normalized_text} " else ""


def _checked_date(value: Any, text: str, normalized_text: str) -> tuple[date | None, str]:
    """Retourne (fin de periode, libelle) si le mois cite figure bien dans l'article."""
    match = re.fullmatch(r"(\d{4})-(\d{2})(?:-(\d{2}))?", str(value or ""))
    if not match:
        return None, ""
    year, month, day = int(match[1]), int(match[2]), int(match[3] or 0)
    try:
        signed = date(year, month, day or calendar.monthrange(year, month)[1])
    except (ValueError, calendar.IllegalMonthError):
        return None, ""
    numeric = rf"\b\d{{1,2}}[/.]0?{month}[/.](?:{year}|{year % 100:02d})\b"
    if f" {MONTHS[month - 1]} " not in f" {normalized_text} " and not re.search(numeric, text):
        return None, ""
    return signed, signed.strftime("%d/%m/%Y" if day else "%m/%Y")


def _parse_response(response: str) -> list[dict[str, Any]]:
    """Lit le JSON du LLM, meme entoure d'un bloc de code. ValueError s'il est invalide."""
    start, end = response.find("{"), response.rfind("}")
    data = json.loads(response[start : end + 1])
    items = data.get("transactions")
    if not isinstance(items, list):
        raise ValueError("cle 'transactions' absente")
    return [item for item in items if isinstance(item, dict)]


def _clean_transaction(
    item: dict[str, Any], article: dict[str, Any], text: str, today: date
) -> dict[str, Any] | None:
    """Valide une operation extraite ; None si elle est inexploitable ou hors periode."""
    normalized = _normalize(text)
    scpi = _checked_text(re.sub(r"^\s*SCPI\s+", "", str(item.get("scpi") or ""), flags=re.I), normalized)
    operation = item.get("operation")
    if not scpi or operation not in ("Acquisition", "Cession"):
        return None

    signed, date_label = _checked_date(item.get("date"), text, normalized)
    if item.get("recapitulatif"):
        # Un bulletin reprend des operations anciennes : sans date recente, on ecarte.
        if signed is None or signed < today - timedelta(days=LOOKBACK_DAYS):
            return None
    elif signed and signed < today - timedelta(days=MAX_SIGNING_AGE_DAYS):
        return None

    published = article["published_at"].date()
    if signed and len(date_label) == 10 and abs((published - signed).days) <= 1:
        # Date du jour de parution : c'est celle de l'annonce, pas d'une signature averee.
        signed, date_label = None, ""

    numbers = _numbers_in(text)
    price = _checked_number(item.get("prix_eur"), numbers)
    yield_pct = _checked_number(item.get("rendement_pct"), numbers)
    result = {
        "scpi": scpi,
        "operation": operation,
        "sort_date": min(signed, today) if signed else published,
        "date_label": date_label or f"Annonce {published.strftime('%d/%m/%Y')}",
        "date_is_signing": bool(signed),
        "typologie": str(item.get("typologie") or "").strip(),
        "adresse": _checked_text(item.get("adresse"), normalized),
        "ville": _checked_text(item.get("ville"), normalized),
        "pays": str(item.get("pays") or "").strip(),
        "surface": _checked_number(item.get("surface_m2"), numbers),
        "prix": price,
        "base_prix": item.get("base_prix") if price and item.get("base_prix") in ("acte en mains", "hors droits") else "",
        "loyer": _checked_number(item.get("loyer_annuel_eur"), numbers),
        "rendement": yield_pct if yield_pct and yield_pct < 20 else None,
        "link": article["link"],
    }
    # Sans lieu, surface ni prix, la ligne n'apporte rien a la veille.
    return result if result["ville"] or result["surface"] or result["prix"] else None


def _extract_from_article(article: dict[str, Any], today: date) -> list[dict[str, Any]] | None:
    """Transactions d'un article ; None si l'article est illisible ou la reponse du LLM inexploitable."""
    body = _fetch_text(article["link"])
    if not body:
        return None
    text = f"{article['title']}\n{body}"
    response = chat_completion(
        EXTRACTION_PROMPT,
        f"Article publie le {article['published_at']:%d/%m/%Y}.\n\n{text}",
        max_tokens=4000,
    )
    if not response:
        return None
    try:
        items = _parse_response(response)
    except ValueError as exc:
        log(f"[WARN] Extraction illisible ({article['title'][:60]}): {exc}")
        return None
    cleaned = [_clean_transaction(item, article, text, today) for item in items]
    return [item for item in cleaned if item]


# ---------------------------------------------------------------------------
# Dedoublonnage
# ---------------------------------------------------------------------------

def _close(a: float | None, b: float | None) -> bool | None:
    """True/False si les deux valeurs existent, None si la comparaison est impossible."""
    return abs(a - b) <= 0.05 * max(a, b) if a and b else None


def _same_transaction(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a["operation"] != b["operation"] or _normalize(a["scpi"]) != _normalize(b["scpi"]):
        return False
    comparisons = (_close(a["surface"], b["surface"]), _close(a["prix"], b["prix"]))
    if False in comparisons:
        return False
    if a["ville"] and b["ville"]:
        return _normalize(a["ville"]) == _normalize(b["ville"])
    return True in comparisons


def deduplicate(transactions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fusionne les reprises d'une meme operation ; chaque article complete les champs vides."""
    merged: list[dict[str, Any]] = []
    for item in transactions:
        match = next((known for known in merged if _same_transaction(known, item)), None)
        if match is None:
            merged.append(dict(item))
            continue
        if item["date_is_signing"] and not match["date_is_signing"]:
            for key in ("sort_date", "date_label", "date_is_signing"):
                match[key] = item[key]
        if not match["prix"]:
            match["base_prix"] = item["base_prix"]
        for key in ("typologie", "adresse", "ville", "pays", "surface", "prix", "loyer", "rendement"):
            match[key] = match[key] or item[key]
    return sorted(merged, key=lambda t: t["sort_date"], reverse=True)


def collect_scpi_transactions() -> list[dict[str, Any]]:
    """Transactions dedoublonnees. RuntimeError si aucune extraction n'a abouti."""
    articles = collect_transaction_articles()
    today = datetime.now().date()
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(lambda article: _extract_from_article(article, today), articles))
    failed = sum(result is None for result in results)
    log(f"Transactions SCPI : {len(articles)} articles, {failed} extraction(s) en echec")
    if failed and not any(results):
        raise RuntimeError("extraction des transactions indisponible")
    return deduplicate([item for result in results for item in result or []])


# ---------------------------------------------------------------------------
# Rendu HTML
# ---------------------------------------------------------------------------

def _format_number(value: float, decimals: int = 0) -> str:
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",")


def _format_amount(value: float | None) -> str:
    if not value:
        return "–"
    if value >= 1e6:
        return f"{_format_number(value / 1e6, 2)} M€"
    return f"{_format_number(value / 1e3)} k€"


def _row_cells(item: dict[str, Any]) -> list[str]:
    surface, price, rent = item["surface"], item["prix"], item["loyer"]
    price_m2 = f"{_format_number(price / surface)} €*" if price and surface else "–"
    if item["rendement"]:
        yield_label = f"{_format_number(item['rendement'], 2)} %"
    elif rent and price and item["operation"] == "Acquisition":
        yield_label = f"{_format_number(100 * rent / price, 2)} %*"
    else:
        yield_label = "–"
    basis = {"acte en mains": " AEM", "hors droits": " HD"}.get(item["base_prix"], "")
    place = ", ".join(part for part in (item["adresse"], item["ville"], item["pays"]) if part)
    name = (
        f'<a href="{escape(item["link"])}" style="color:{AURA_COLOR};font-weight:bold;">{escape(item["scpi"])}</a>'
        f'<br>{escape(item["operation"])}'
    )
    return [
        name,
        escape(item["date_label"]),
        escape(item["typologie"].capitalize() or "–"),
        escape(place or "–"),
        f"{_format_number(surface)} m²" if surface else "–",
        _format_amount(price) + basis,
        price_m2,
        _format_amount(rent),
        yield_label,
    ]


def generate_transactions_html(transactions: list[dict[str, Any]]) -> str:
    """Bloc "Transactions SCPI des 30 derniers jours" de la newsletter hebdomadaire."""
    title = (
        f'<h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">'
        f"4. Transactions SCPI des {LOOKBACK_DAYS} derniers jours</h2>"
    )
    text_style = f"font-family:{FONT};font-size:12px;line-height:17px;color:#555555;margin:8px 0 0 0;"
    if not transactions:
        return f'{title}<p style="{text_style}">Aucune transaction détectée dans la presse sur la période.</p>'

    headers = ("Transaction", "Date", "Typologie", "Adresse", "Surface", "Prix", "Prix/m²", "Loyer annuel", "Rdt")
    cell = f"font-family:{FONT};font-size:10px;line-height:14px;padding:6px 4px;border-bottom:1px solid #eeeeee;"
    head_html = "".join(
        f'<th align="{"left" if i < 4 else "right"}" bgcolor="{AURA_COLOR}" '
        f'style="{cell}background-color:{AURA_COLOR};color:#ffffff;">{label}</th>'
        for i, label in enumerate(headers)
    )
    rows_html = "".join(
        "<tr>"
        + "".join(
            f'<td valign="top" align="{"left" if i < 4 else "right"}" style="{cell}color:#333333;">{value}</td>'
            for i, value in enumerate(_row_cells(item))
        )
        + "</tr>"
        for item in transactions
    )
    return f"""
    {title}
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;border:1px solid #eeeeee;">
        <tr>{head_html}</tr>
        {rows_html}
    </table>
    <p style="{text_style}">
        Opérations annoncées dans la presse, liste non exhaustive. « – » : donnée non publiée. * : valeur calculée.
        AEM : acte en mains. HD : hors droits. « Annonce » : date de l'article, date de signature non publiée.
    </p>
    """
