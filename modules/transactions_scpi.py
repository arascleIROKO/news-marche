#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Tableau des transactions SCPI annoncees sur les 30 derniers jours (newsletter hebdo).

Chaine de traitement :
1. recherche web par un modele OpenAI (API Responses, outil web_search) des articles et
   communiques decrivant des transactions, completee par des flux RSS (Bing News, editeurs,
   Google News) ;
2. lecture du texte complet de chaque page par notre code ;
3. extraction structuree par LLM, un appel par page ;
4. controle deterministe : toute valeur absente de la page lue est supprimee ;
5. recherche web ciblee des champs manquants de chaque operation, controlee de la meme facon ;
6. filtre sur la periode, dedoublonnage, calculs (prix/m2, loyer, rendement), rendu HTML.

Le modele de recherche ne fournit que des liens : aucun chiffre qu'il ecrit n'est repris tel quel.
"""

from __future__ import annotations

import calendar
import json
import os
import re
import sys
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from html import escape
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlencode, urlparse, urlunparse
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup

from modules.email_builder import FONT
from modules.llm import chat_completion
from modules.news_scpi import AURA_COLOR, _find_text, _is_scpi_relevant, _parse_date, _rss_url
from modules.scpi_daily import HEADERS, _resolve_article_url

OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"
# Modeles surchargeables par variables d'environnement.
SEARCH_MODEL = os.getenv("TRANSACTIONS_SEARCH_MODEL", "gpt-6.2-sol")
EXTRACT_MODEL = os.getenv("TRANSACTIONS_EXTRACT_MODEL", "gpt-5.4-mini")
MAX_ENRICHED_ROWS = 20
MAX_URLS_PER_OPERATION = 3

LOOKBACK_DAYS = 30
# Au-dela, une date citee par un article recent releve de l'historique de l'actif.
MAX_SIGNING_AGE_DAYS = 45
MAX_ARTICLES = 60
MAX_TOTAL_ARTICLES = 100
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
- "scpi" : nom exact de la SCPI qui achete ou qui vend, sans le mot "SCPI" ; jamais le nom de la contrepartie
  (vendeur, acquereur non SCPI, conseil) ni de la societe de gestion seule ; si l'article ne nomme pas la SCPI,
  ignore l'operation ;
- "operation" : "Acquisition" ou "Cession", du point de vue de la SCPI ;
- "date" : date de signature de l'operation, "AAAA-MM-JJ" ou "AAAA-MM", seulement si elle est ecrite dans l'article (la date du communique ou de l'annonce n'est pas une date de signature) ;
- "recapitulatif" : true si l'article est un bilan de plusieurs mois (bulletin trimestriel, bilan annuel), false s'il annonce une operation recente ;
- "typologie" : bureaux, commerce, logistique, sante, hotellerie, activite, residentiel, mixte... ;
- "adresse" : rue ou quartier, seulement si ecrit ;
- "ville" : ville, telle qu'ecrite dans l'article ;
- "pays" : pays ;
- "surface_m2" : surface batie ou locative en m2 (nombre), jamais la surface du terrain ou du foncier ;
- "prix_eur" : prix en euros (nombre entier, 27,8 M€ = 27800000) ;
- "base_prix" : "acte en mains" ou "hors droits", seulement si ecrit ;
- "loyer_annuel_eur" : loyer annuel total en euros (nombre) ;
- "rendement_pct" : rendement immobilier a l'acquisition en % (nombre) ;
- "locataire" : nom propre du ou des locataires (enseigne ou societe), separes par des virgules ;
  null si l'article ne donne qu'une description ("un operateur logistique", "une multinationale") ;
- "duree_bail_ans" : duree ferme ou residuelle du bail en annees (nombre).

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


# ---------------------------------------------------------------------------
# Sources fiables : seules ces pages sont lues
# ---------------------------------------------------------------------------

# Hierarchie reprise du prompt de la daily : institutionnel, presse, sites specialises.
TRUSTED_DOMAINS = {
    # Institutionnel
    "aspim.fr": "ASPIM", "amf-france.org": "AMF", "ieif.fr": "IEIF",
    # Presse economique et patrimoniale
    "lesechos.fr": "Les Echos", "investir.lesechos.fr": "Investir", "lerevenu.com": "Le Revenu",
    "boursorama.com": "Boursorama", "ideal-investisseur.fr": "Ideal Investisseur",
    "mieuxvivre-votreargent.fr": "Mieux Vivre Votre Argent", "lefigaro.fr": "Le Figaro",
    "capital.fr": "Capital", "challenges.fr": "Challenges", "latribune.fr": "La Tribune",
    # Presse immobiliere professionnelle
    "businessimmo.com": "Business Immo", "immoweek.fr": "Immoweek", "cfnewsimmo.net": "CFNews Immo",
    "pierrepapier.fr": "Pierrepapier", "club-patrimoine.com": "Club Patrimoine", "zoominvest.fr": "Zoom Invest",
    "refrance.fr": "RE France", "lemoniteur.fr": "Le Moniteur", "journaldelagence.com": "Journal de l'Agence",
    # Sites specialises SCPI (biais distributeur possible)
    "francetransactions.com": "France Transactions", "weelim.fr": "Weelim", "meilleurescpi.com": "MeilleureSCPI",
    "france-scpi.com": "France SCPI", "primaliance.com": "Primaliance", "centraledesscpi.com": "La Centrale des SCPI",
    "portail-scpi.fr": "Portail SCPI",
}

# Sites des societes de gestion (communiques officiels), reconnus par un mot du nom de domaine.
SGP_DOMAIN_WORDS = {
    "corum": "Corum", "iroko": "Iroko", "sofidy": "Sofidy", "perial": "Perial", "praemia": "Praemia REIM",
    "lafrancaise": "La Française", "amundi": "Amundi", "aew": "AEW", "atland": "Atland Voisin",
    "remake": "Remake", "arkea": "Arkéa REIM", "paref": "Paref", "alderan": "Alderan", "sogenial": "Sogenial",
    "epsicap": "Epsicap REIM", "edmond": "Edmond de Rothschild", "norma": "Norma Capital", "advenis": "Advenis",
    "theoreim": "Theoreim", "wemo": "Wemo REIM", "euryale": "Euryale", "kyaneos": "Kyaneos", "atream": "Atream",
    "swisslife": "Swiss Life AM", "fiducial": "Fiducial Gérance", "novaxia": "Novaxia", "consultim": "Consultim",
    "mnk": "MNK Partners", "aestiam": "Aestiam", "voisin": "Atland Voisin", "otoktone": "Otoktone",
    "intergestion": "Inter Gestion", "matacapital": "Mata Capital", "upeka": "Upeka", "greenman": "Greenman",
}


def source_name(url: str) -> str:
    """Nom de la source si le site est juge fiable, chaine vide sinon."""
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    for domain, name in TRUSTED_DOMAINS.items():
        if host == domain or host.endswith("." + domain):
            return name
    words = set(re.split(r"[.\-]", host)) | {host.split(".")[-2] if host.count(".") >= 1 else host}
    for word, name in SGP_DOMAIN_WORDS.items():
        if word in words or host.split(".")[-2].replace("-", "") == word:
            return f"{name} (communiqué)"
    return ""


SPECIALIZED_SOURCES = {
    "France Transactions", "Weelim", "MeilleureSCPI", "France SCPI", "Primaliance", "La Centrale des SCPI", "Portail SCPI",
}


def source_tier(url: str) -> int:
    """0 : communique de la societe de gestion, 1 : institution ou presse, 2 : site specialise SCPI."""
    name = source_name(url)
    if name.endswith("(communiqué)"):
        return 0
    return 2 if name in SPECIALIZED_SOURCES else 1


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


def _checked_names(value: Any, normalized_text: str) -> str:
    """Garde, parmi une liste de noms separes par des virgules, ceux ecrits dans la page."""
    names = [name.strip() for name in re.split(r",|;| et ", str(value or "")) if name.strip()]
    # Un nom propre est court et porte une majuscule ; une description generique est ecartee.
    names = [n for n in names if len(n) <= 60 and re.search(r"[A-Z]", n) and not re.match(r"(un|une|des|le|la|les) ", n)]
    return ", ".join(name for name in names if _checked_text(name, normalized_text))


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


def _parse_response(response: str, key: str = "transactions") -> list[dict[str, Any]]:
    """Lit le JSON du LLM, meme entoure de texte ou d'un bloc de code. ValueError s'il est invalide."""
    start, end = response.find("{"), response.rfind("}")
    data = json.loads(response[start : end + 1])
    items = data.get(key)
    if not isinstance(items, list):
        raise ValueError(f"cle '{key}' absente")
    if key == "urls":
        return [item for item in items if isinstance(item, str)]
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
        "locataire": _checked_names(item.get("locataire"), normalized),
        "bail": _checked_number(item.get("duree_bail_ans"), numbers),
        "link": article["link"],
        "links": [article["link"]],
    }
    # Sans lieu, surface ni prix, la ligne n'apporte rien a la veille.
    return result if result["ville"] or result["surface"] or result["prix"] else None


def _responses(model: str, instructions: str, user: str, web_search: bool = False) -> str:
    """Appel a l'API Responses d'OpenAI ; texte de la reponse. Leve une exception en cas d'echec."""
    payload: dict[str, Any] = {"model": model, "instructions": instructions, "input": user}
    if web_search:
        payload["tools"] = [{"type": "web_search"}]
    response = requests.post(
        OPENAI_RESPONSES_URL,
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
        json=payload,
        timeout=600,
    )
    response.raise_for_status()
    texts = [
        block.get("text", "")
        for item in response.json().get("output", [])
        if item.get("type") == "message"
        for block in item.get("content", [])
        if block.get("type") == "output_text"
    ]
    return "".join(texts).strip()


def _llm_text(instructions: str, user: str) -> str | None:
    """Extraction par EXTRACT_MODEL, repli sur le client partage (gpt-4o) en cas d'echec."""
    if os.getenv("OPENAI_API_KEY"):
        try:
            return _responses(EXTRACT_MODEL, instructions, user) or None
        except Exception as exc:
            log(f"[WARN] {EXTRACT_MODEL} indisponible pour l'extraction : {exc}")
    return chat_completion(instructions, user, max_tokens=4000)


def _clean_url(url: str) -> str:
    """Retire les parametres de suivi (utm_*) ajoutes par la recherche web."""
    parsed = urlparse(url)
    query = [(k, v) for k, v in parse_qs(parsed.query).items() if not k.startswith("utm_")]
    return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))


def _extract_from_article(article: dict[str, Any], today: date) -> list[dict[str, Any]] | None:
    """Transactions d'un article ; None si l'article est illisible ou la reponse du LLM inexploitable."""
    if not source_name(article["link"]):
        return []  # Site non reconnu comme fiable : la page n'est pas lue.
    body = _fetch_text(article["link"])
    if not body:
        return None
    if " scpi " not in f" {_normalize(body)} ":
        return []  # Une page qui ne parle pas de SCPI ne decrit pas une transaction de SCPI.
    # Le titre n'est ajoute que s'il vient de la page (flux RSS), jamais d'une recherche web.
    text = f"{article['title']}\n{body}" if article.get("title") else body
    response = _llm_text(
        EXTRACTION_PROMPT,
        f"Article publie le {article['published_at']:%d/%m/%Y}.\n\n{text}",
    )
    if not response:
        return None
    try:
        items = _parse_response(response)
    except ValueError as exc:
        log(f"[WARN] Extraction illisible ({article['title'][:60]}): {exc}")
        return None
    cleaned = [t for t in (_clean_transaction(item, article, text, today) for item in items) if t]
    # Un meme prix attribue a plusieurs immeubles d'une page est le prix global du lot : on l'ecarte.
    counts = Counter(t["prix"] for t in cleaned if t["prix"])
    for t in cleaned:
        if t["prix"] and counts[t["prix"]] > 1:
            t["prix"], t["base_prix"] = None, ""
    return cleaned


# ---------------------------------------------------------------------------
# Recherche web (modele OpenAI) : decouverte et complement des operations
# ---------------------------------------------------------------------------

SEARCH_SEGMENTS = (
    "immeubles situes en France : bureaux, commerces, locaux d'activite, logistique, sante, hotels, residentiel",
    "immeubles situes en Europe hors France : Allemagne, Espagne, Italie, Portugal, Pays-Bas, Belgique, "
    "Irlande, Royaume-Uni, Pologne, pays nordiques",
    "immeubles situes hors d'Europe (Amerique du Nord, Asie, autres) achetes par des SCPI francaises",
    "cessions et arbitrages d'immeubles par des SCPI : ventes, plus-values, moins-values",
    "operations des societes de gestion : Corum, Sofidy, Praemia REIM, Perial, La Francaise, Amundi, "
    "BNP Paribas REIM, AEW, Atland Voisin, Remake, Iroko, Arkea REIM, Paref, Alderan, Sogenial, Epsicap, "
    "Edmond de Rothschild REIM, Norma Capital, Advenis, Inter Gestion, Mata Capital, Theoreim, Euryale, "
    "Kyaneos, MNK Partners, Atream, Swiss Life AM, Fiducial, Novaxia, Consultim, Osmo, Lazard",
)

DISCOVERY_PROMPT = """Tu es charge de veille sur les transactions immobilieres des SCPI.
Fais autant de recherches web que necessaire : communiques des societes de gestion, des vendeurs et des
conseils, presse specialisee (Pierrepapier, Business Immo, Immoweek, Club Patrimoine, Zoom Invest,
France Transactions, MeilleureSCPI, Les Echos, Weelim) et presse locale ou etrangere.

Reponds uniquement en JSON :
{"operations": [{"scpi": "...", "operation": "Acquisition|Cession", "ville": "...",
"date_annonce": "AAAA-MM-JJ", "urls": ["...", "..."]}]}

Regles :
- Seulement les acquisitions ou cessions d'immeubles par une SCPI, annoncees dans la periode demandee.
- Pour chaque operation, jusqu'a 3 URL de pages qui la decrivent, la plus detaillee d'abord (de preference
  le communique d'origine). Jamais d'URL inventee.
- N'ajoute aucun chiffre : seules les URL sont utilisees."""

ENRICH_PROMPT = """Tu completes une fiche de transaction immobiliere d'une SCPI.
Cherche sur le web les pages qui donnent les informations manquantes : communique de la societe de
gestion, du vendeur ou du conseil, presse specialisee, bulletin trimestriel de la SCPI, presse locale.
Reponds uniquement en JSON : {"urls": ["...", "..."]}, au plus 4 URL, jamais inventees.
Liste vide si rien n'est trouve."""


def discover_articles(segment: str, start: date, end: date) -> list[dict[str, Any]]:
    """Articles trouves par le modele de recherche pour un segment de marche."""
    user = (
        f"Periode : du {start:%d/%m/%Y} au {end:%d/%m/%Y}.\n"
        f"Perimetre de cette recherche : {segment}.\n"
        "Liste toutes les operations trouvees."
    )
    operations = _parse_response(_responses(SEARCH_MODEL, DISCOVERY_PROMPT, user, web_search=True), "operations")
    articles = []
    for operation in operations:
        announced = _parse_iso_date(operation.get("date_annonce"))
        if announced and not start <= announced.date() <= end:
            continue
        for url in [u for u in operation.get("urls") or [] if isinstance(u, str)][:MAX_URLS_PER_OPERATION]:
            if url.startswith("http"):
                articles.append(
                    {
                        "title": "",
                        "link": _clean_url(url),
                        "source": urlparse(url).hostname or "",
                        "published_at": announced or datetime.combine(end, datetime.min.time(), timezone.utc),
                    }
                )
    return articles


def _parse_iso_date(value: Any) -> datetime | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


MISSING_LABELS = {
    "prix": "prix", "surface": "surface", "loyer": "loyer annuel", "rendement": "rendement a l'acquisition",
    "locataire": "locataire", "bail": "duree du bail", "adresse": "adresse precise",
}


def _missing_fields(item: dict[str, Any]) -> list[str]:
    return [label for key, label in MISSING_LABELS.items() if not item[key]]


def enrich_transaction(item: dict[str, Any], today: date) -> dict[str, Any]:
    """Cherche les champs manquants d'une operation ; seules les valeurs lues dans les pages sont gardees."""
    missing = _missing_fields(item)
    if not missing:
        return item
    known = {k: item[k] for k in ("scpi", "operation", "typologie", "ville", "pays", "surface", "prix") if item[k]}
    user = (
        f"Operation : {json.dumps(known, ensure_ascii=False)}, annoncee vers le {item['sort_date']:%d/%m/%Y}.\n"
        f"Informations manquantes : {', '.join(missing)}.\n"
        f"Pages deja lues (a ne pas redonner) : {', '.join(item['links'])}"
    )
    try:
        urls = _parse_response(_responses(SEARCH_MODEL, ENRICH_PROMPT, user, web_search=True), "urls")
    except Exception as exc:
        log(f"[WARN] Complement impossible ({item['scpi']} {item['ville']}): {exc}")
        return item
    published = datetime.combine(item["sort_date"], datetime.min.time(), timezone.utc)
    found = []
    for url in [u for u in urls if isinstance(u, str) and u.startswith("http")][:4]:
        url = _clean_url(url)
        if url in item["links"]:
            continue
        article = {"title": "", "link": url, "source": urlparse(url).hostname or "", "published_at": published}
        found += [t for t in _extract_from_article(article, today) or [] if _same_transaction(item, t)]
    return deduplicate([item] + found)[0] if found else item


# ---------------------------------------------------------------------------
# Dedoublonnage
# ---------------------------------------------------------------------------

def _close(a: float | None, b: float | None) -> bool | None:
    """True/False si les deux valeurs existent, None si la comparaison est impossible."""
    return abs(a - b) <= 0.05 * max(a, b) if a and b else None


_GENERIC_NAME_TOKENS = {
    "scpi", "reim", "am", "sa", "sas", "real", "estate", "investment", "investments", "managers", "management",
}
_NAME_ALIASES = {"edr": "edmond de rothschild"}


def _name_tokens(name: str) -> set[str]:
    words = " ".join(_NAME_ALIASES.get(w, w) for w in _normalize(name).split()).split()
    # Pluriels ramenes au singulier : "Murs" et "Mur" designent la meme SCPI.
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words} - _GENERIC_NAME_TOKENS


def _compatible_names(a: str, b: str) -> bool:
    """"Iroko" et "Iroko Atlas", "EdR Europa" et "Edmond de Rothschild Europa" designent la meme SCPI."""
    ta, tb = _name_tokens(a), _name_tokens(b)
    return bool(ta and tb) and (ta <= tb or tb <= ta)


def _same_city(a: str, b: str) -> bool:
    """Tolere les graphies : "Dresde"/"Dresden", "Kalwaria"/"Gora Kalwaria"."""
    na, nb = _normalize(a), _normalize(b)
    return na in nb or nb in na or (min(len(na), len(nb)) >= 5 and na[:5] == nb[:5])


def _same_transaction(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a["operation"] != b["operation"] or not _compatible_names(a["scpi"], b["scpi"]):
        return False
    sa, sb = a["surface"], b["surface"]
    if sa and sb and min(sa, sb) >= 500 and abs(sa - sb) <= 0.005 * max(sa, sb):
        # Surface identique au m2 pres : meme immeuble, meme si une source donne un autre prix.
        return True
    comparisons = (_close(sa, sb), _close(a["prix"], b["prix"]))
    if False in comparisons:
        return False
    if True in comparisons:
        return True
    if a["ville"] and b["ville"] and _same_city(a["ville"], b["ville"]):
        return True
    # Meme locataire principal : meme immeuble, meme si la commune est nommee differemment.
    return bool(_first_tenant(a) and _first_tenant(a) == _first_tenant(b))


def _first_tenant(item: dict[str, Any]) -> str:
    words = _normalize(item["locataire"].split(",")[0]).split()
    return " ".join(words[:2])


VOTED_FIELDS = ("typologie", "adresse", "ville", "pays", "surface", "prix", "base_prix", "loyer", "rendement", "locataire", "bail")


def _vote(values: list[Any]) -> Any:
    """Valeur donnee par le plus grand nombre de sources ; a egalite, la premiere."""
    present = [v for v in values if v]
    return Counter(present).most_common(1)[0][0] if present else values[0]


def _merge_group(group: list[dict[str, Any]]) -> dict[str, Any]:
    # Les sources les plus fiables d'abord : communique officiel, puis presse, puis sites specialises.
    group = sorted(group, key=lambda g: min(source_tier(link) for link in g["links"]))
    best_tier = min(source_tier(link) for link in group[0]["links"])
    merged = dict(group[0])
    merged["scpi"] = max((g["scpi"] for g in group), key=len)
    for key in VOTED_FIELDS:
        # Une valeur publiee par la source la plus fiable l'emporte ; sinon, la plus citee.
        official = [g[key] for g in group if g[key] and min(source_tier(l) for l in g["links"]) == best_tier]
        merged[key] = official[0] if official else _vote([g[key] for g in group])
    if merged["prix"] and merged["base_prix"] not in [g["base_prix"] for g in group if g["prix"] == merged["prix"]]:
        merged["base_prix"] = ""
    dated = [g for g in group if g["date_is_signing"]]
    if dated:
        for key in ("sort_date", "date_label", "date_is_signing"):
            merged[key] = dated[0][key]
    merged["links"] = sorted(dict.fromkeys(link for g in group for link in g["links"]), key=source_tier)
    merged["link"] = merged["links"][0]
    return merged


def deduplicate(transactions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Regroupe les reprises d'une meme operation ; chaque champ retient la valeur la plus citee."""
    groups: list[list[dict[str, Any]]] = []
    for item in transactions:
        group = next((g for g in groups if any(_same_transaction(known, item) for known in g)), None)
        if group is None:
            groups.append([item])
        else:
            group.append(item)
    merged = [_merge_group(group) for group in groups]
    return sorted(merged, key=lambda t: t["sort_date"], reverse=True)


def _search_all_segments(today: date) -> list[dict[str, Any]]:
    """Decouverte par recherche web, segments en parallele ; liste vide si l'API est indisponible."""
    if not os.getenv("OPENAI_API_KEY"):
        return []
    start = today - timedelta(days=LOOKBACK_DAYS)

    def run(segment: str) -> list[dict[str, Any]]:
        try:
            return discover_articles(segment, start, today)
        except Exception as exc:
            log(f"[WARN] Recherche web impossible ({segment[:40]}): {exc}")
            return []

    with ThreadPoolExecutor(max_workers=len(SEARCH_SEGMENTS)) as pool:
        return [article for found in pool.map(run, SEARCH_SEGMENTS) for article in found]


def collect_scpi_transactions() -> list[dict[str, Any]]:
    """Transactions dedoublonnees et completees. RuntimeError si aucune extraction n'a abouti."""
    today = datetime.now().date()
    with ThreadPoolExecutor(max_workers=2) as pool:
        searched = pool.submit(_search_all_segments, today)
        rss = pool.submit(collect_transaction_articles)
        try:
            rss_articles = rss.result()
        except RuntimeError as exc:
            log(f"[WARN] {exc}")
            rss_articles = []
        searched_articles = searched.result()
    if not rss_articles and not searched_articles:
        raise RuntimeError("aucune source de transactions disponible")
    articles = list({a["link"]: a for a in searched_articles + rss_articles}.values())[:MAX_TOTAL_ARTICLES]

    with ThreadPoolExecutor(max_workers=WORKERS * 2) as pool:
        results = list(pool.map(lambda article: _extract_from_article(article, today), articles))
    failed = sum(result is None for result in results)
    log(
        f"Transactions SCPI : {len(articles)} pages ({len(searched_articles)} par recherche web), "
        f"{failed} illisible(s) ou en echec"
    )
    if failed and not any(results):
        raise RuntimeError("extraction des transactions indisponible")
    transactions = deduplicate([item for result in results for item in result or []])

    if searched_articles:
        to_enrich = [t for t in transactions if _missing_fields(t)][:MAX_ENRICHED_ROWS]
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            enriched = {id(t): e for t, e in zip(to_enrich, pool.map(lambda t: enrich_transaction(t, today), to_enrich))}
        transactions = deduplicate([enriched.get(id(t), t) for t in transactions])
    return [t for t in transactions if _informative(t)]


INFORMATIVE_FIELDS = ("surface", "prix", "loyer", "rendement", "locataire", "bail")
MIN_INFORMATIVE_FIELDS = 3


def _informative(item: dict[str, Any]) -> bool:
    """Une ligne n'est affichee que si au moins 3 informations sont publiees."""
    return sum(1 for key in INFORMATIVE_FIELDS if item[key]) >= MIN_INFORMATIVE_FIELDS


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
    surface, price, rent, yield_pct = item["surface"], item["prix"], item["loyer"], item["rendement"]
    acquisition = item["operation"] == "Acquisition"
    price_label = _format_amount(price)
    rent_label = _format_amount(rent)
    if not price and rent and yield_pct and acquisition:
        price = 100 * rent / yield_pct
        price_label = _format_amount(price) + "*"
    if not rent and price and yield_pct and acquisition:
        rent_label = _format_amount(price * yield_pct / 100) + "*"
    price_m2 = f"{_format_number(price / surface)} €*" if price and surface else "–"
    if yield_pct:
        yield_label = f"{_format_number(yield_pct, 2)} %"
    elif rent and price and acquisition:
        yield_label = f"{_format_number(100 * rent / price, 2)} %*"
    else:
        yield_label = "–"
    basis = {"acte en mains": " AEM", "hors droits": " HD"}.get(item["base_prix"], "")
    parts = []
    for part in (item["adresse"], item["ville"], item["pays"]):
        # Evite "Hattersley, Hattersley" quand l'adresse se resume a la ville.
        if part and not any(_normalize(part) in _normalize(p) for p in parts):
            parts.append(part)
    place = ", ".join(parts)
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
        price_label + basis,
        price_m2,
        rent_label,
        yield_label,
    ]


def _summary(transactions: list[dict[str, Any]]) -> str:
    """Phrase de synthese : nombre d'operations, montant investi publie, rendement moyen publie."""
    acquisitions = [t for t in transactions if t["operation"] == "Acquisition"]
    sales = len(transactions) - len(acquisitions)
    parts = [f"<strong>{len(acquisitions)} acquisition(s)</strong>"]
    if sales:
        parts.append(f"<strong>{sales} cession(s)</strong>")
    text = " et ".join(parts)
    priced = [t["prix"] for t in acquisitions if t["prix"]]
    if priced:
        text += f", dont {_format_amount(sum(priced))} investis sur les {len(priced)} au prix publié"
    yields = [t["rendement"] for t in acquisitions if t["rendement"]]
    if yields:
        text += f" ; rendement moyen publié : <strong>{_format_number(sum(yields) / len(yields), 2)}\u00a0%</strong>"
    return text + "."


def _compact_row(item: dict[str, Any], cell: str) -> str:
    """Une ligne par operation : date, SCPI et actif, surface, prix, rendement."""
    cells = _row_cells(item)
    place = ", ".join(p for p in (item["ville"], item["pays"]) if p)
    asset = " · ".join(p for p in (item["typologie"].capitalize(), place) if p)
    tenant = " · ".join(
        p for p in (
            escape(item["locataire"]),
            f"bail {_format_number(item['bail'], 1).removesuffix(',0')}\u00a0ans" if item["bail"] else "",
        ) if p
    )
    official = ' <span style="color:#039855;font-weight:bold;">✓</span>' if source_tier(item["link"]) == 0 else ""
    sale = ' <span style="color:#b54708;font-weight:bold;">Cession</span>' if item["operation"] == "Cession" else ""
    date_label = item["date_label"].removeprefix("Annonce ")
    date_label = date_label[:5] if len(date_label) == 10 else date_label
    description = (
        f'<a href="{escape(item["link"])}" style="color:{AURA_COLOR};font-weight:bold;">{escape(item["scpi"])}</a>'
        f'{official}{sale} · {escape(asset)}'
        + (f'<br><span style="color:#777777;">{tenant}</span>' if tenant else "")
    )
    values = [date_label, description, cells[4], cells[5], cells[8]]
    return "<tr>" + "".join(
        f'<td valign="top" align="{"left" if i < 2 else "right"}" style="{cell}color:#333333;'
        f'{"white-space:nowrap;" if i != 1 else ""}">{value}</td>'
        for i, value in enumerate(values)
    ) + "</tr>"


def generate_transactions_html(transactions: list[dict[str, Any]]) -> str:
    """Bloc "Transactions SCPI des 30 derniers jours" de la newsletter hebdomadaire."""
    title = (
        f'<h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">'
        f"4. Transactions SCPI des {LOOKBACK_DAYS} derniers jours</h2>"
    )
    text_style = f"font-family:{FONT};font-size:12px;line-height:17px;color:#555555;margin:8px 0 0 0;"
    if not transactions:
        return f'{title}<p style="{text_style}">Aucune transaction détectée dans la presse sur la période.</p>'

    cell = f"font-family:{FONT};font-size:11px;line-height:15px;padding:5px 5px;border-bottom:1px solid #eeeeee;"
    headers = ("Date", "SCPI · actif · locataire", "Surface", "Prix", "Rdt")
    head_html = "".join(
        f'<th align="{"left" if i < 2 else "right"}" bgcolor="{AURA_COLOR}" '
        f'style="{cell}background-color:{AURA_COLOR};color:#ffffff;">{label}</th>'
        for i, label in enumerate(headers)
    )
    rows_html = "".join(_compact_row(item, cell) for item in transactions)
    return f"""
    {title}
    <p style="{text_style}margin:0 0 10px 0;font-size:13px;color:#333333;">{_summary(transactions)}</p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;border:1px solid #eeeeee;">
        <tr>{head_html}</tr>
        {rows_html}
    </table>
    <p style="{text_style}font-size:11px;line-height:15px;">
        Opérations publiées par une société de gestion ou un titre de presse reconnu, avec au moins trois
        informations connues ; chaque chiffre provient de la source en lien (nom de la SCPI). ✓ : confirmé par le
        communiqué de la société de gestion, dont les chiffres priment. Liste non exhaustive.
        « – » : non publié. * : calculé. AEM : acte en mains. HD : hors droits. Date d'annonce, ou de signature si publiée.
    </p>
    """
