#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Generation de la newsletter quotidienne dediee au marche SCPI.

Edition enrichie :
- fenetre de collecte elargie le lundi pour couvrir le week-end ;
- recuperation du contenu des articles (best effort) ;
- synthese de marche longue redigee par LLM a partir des articles collectes,
  avec repli deterministe si OPENAI_API_KEY est absent ou en erreur ;
- les articles sont presentes en fin d'email comme simples sources ;
- radar des societes de gestion les plus citees.
"""

from __future__ import annotations

import base64
import json
import re
import sys
from datetime import datetime
from html import escape
from typing import Any

import requests
from bs4 import BeautifulSoup

from modules.email_builder import FONT, dark_header, highlight_box
from modules.llm import chat_completion
from modules.news_scpi import (
    AURA_COLOR,
    SCPI_CATEGORIES,
    _build_news_rows,
    _build_watchlist_html,
    _format_date,
    _group_by_category,
    collect_scpi_news,
)

DAILY_MAX_ITEMS_PER_CATEGORY = 10
WEEKDAY_LOOKBACK_HOURS = 24
MONDAY_LOOKBACK_HOURS = 72
MAX_ARTICLES_TO_FETCH = 20
MAX_EXTRACT_CHARS = 5000

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0 Safari/537.36"
    )
}

SGP_WATCHLIST = (
    "Iroko",
    "Corum",
    "Primonial",
    "Perial",
    "Remake",
    "Euryale",
    "Aestiam",
    "La Française",
    "Paref",
    "Sofidy",
    "Norma Capital",
    "Alderan",
    "Atland Voisin",
    "Arkéa REIM",
    "Advenis",
    "Sogenial",
    "Epargne Pierre",
    "Sofidynamic",
)

SYNTHESIS_SYSTEM_PROMPT = """Tu es analyste senior du marché des SCPI (sociétés civiles de placement immobilier) en France.
Tu rédiges chaque matin l'article éditorial principal d'une newsletter quotidienne SCPI pour des professionnels de la gestion d'actifs. Le lecteur doit pouvoir comprendre l'état réel du marché sans ouvrir tous les liens.

Règles impératives :
- Tu t'appuies en priorité sur les articles fournis. Tu exploites au maximum leur contenu : chiffres de collecte, taux de distribution, prix de parts, montants d'acquisitions, noms de SCPI et de SGP.
- Si l'actualité du jour est mince (peu d'articles ou articles peu substantiels), tu complètes avec une recherche web pour trouver les dernières actualités SCPI du jour, puis tu intègres ces informations dans ta synthèse.
- Tu cites les sources dans le texte avec leur numéro quand tu reprends une information des articles fournis, par exemple [1] ou [2]. Les liens complets sont listés sous l'article.
- Tu ne recopies jamais les URL dans l'article et tu n'ajoutes pas de section "sources" ou "liens" : la newsletter ajoute déjà le tableau de sources après ton texte.
- Tu écris en français professionnel, fluide et précis, sans jargon inutile.
- Vise impérativement 900 à 1400 mots. Ne t'arrête pas avant 900 mots même si l'actualité semble mince — utilise la recherche web pour compléter.
- Tu dresses un état du marché argumenté : collecte, prix de parts, rendements, liquidité, réglementation, acquisitions/cessions, stratégies des SGP, concurrence et signaux faibles.
- Tu hiérarchises l'information : commence par la lecture de marché, puis développe les faits importants, puis explique les implications pour les professionnels.
- Tu relies les articles entre eux quand c'est possible, mais tu distingues clairement ce qui est factuel de ce qui est une lecture de marché.

Format de sortie (texte brut, pas de markdown autre que ces conventions) :
- Sous-titres de section sur une ligne seule, préfixés par "### " (3 à 6 sections, choisis des intitulés adaptés à l'actualité du jour).
- Commence par une section "État du marché" qui donne la lecture d'ensemble de la journée en 2 à 4 paragraphes.
- Termine par une section courte "Ce qu'il faut suivre" avec les points de vigilance issus des articles.
- Paragraphes séparés par une ligne vide."""


def log(message: str) -> None:
    print(message, file=sys.stderr)


def daily_lookback_hours(now: datetime | None = None) -> int:
    """72h le lundi pour couvrir le week-end, 24h les autres jours."""
    now = now or datetime.now()
    return MONDAY_LOOKBACK_HOURS if now.weekday() == 0 else WEEKDAY_LOOKBACK_HOURS


def collect_scpi_daily_news() -> list[dict[str, Any]]:
    return collect_scpi_news(
        lookback_hours=daily_lookback_hours(),
        max_items_per_category=DAILY_MAX_ITEMS_PER_CATEGORY,
    )


# ---------------------------------------------------------------------------
# Recuperation du contenu des articles (best effort)
# ---------------------------------------------------------------------------

# Cookies pre-validant le bandeau de consentement Google (sinon redirection consent.google.com).
GOOGLE_CONSENT_COOKIES = {
    "CONSENT": "YES+cb.20240101-00-p0.fr+FX+667",
    "SOCS": "CAESEwgDEgk2NzM5OTg0NDUaAmZyIAEaBgiAtLS7Bg",
}


def _decode_google_news_url(article_id: str) -> str | None:
    """Decode un identifiant d'article Google News via l'API interne batchexecute."""
    page = requests.get(
        f"https://news.google.com/articles/{article_id}",
        headers=HEADERS,
        cookies=GOOGLE_CONSENT_COOKIES,
        timeout=15,
    )
    page.raise_for_status()
    soup = BeautifulSoup(page.content, "html.parser")
    div = soup.select_one("c-wiz > div[data-n-a-sg][data-n-a-ts]")
    if div is None:
        return None
    signature = div.get("data-n-a-sg")
    timestamp = div.get("data-n-a-ts")

    inner_request = (
        '["garturlreq",[["X","X",["X","X"],null,null,1,1,"FR:fr",null,1,null,null,null,null,null,0,1],'
        f'"X","X",1,[1,1,1],1,1,null,0,0,null,0],"{article_id}",{timestamp},"{signature}"]'
    )
    payload = "f.req=" + requests.utils.quote(json.dumps([[["Fbv4je", inner_request]]]))
    response = requests.post(
        "https://news.google.com/_/DotsSplashUi/data/batchexecute",
        headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
        cookies=GOOGLE_CONSENT_COOKIES,
        data=payload,
        timeout=15,
    )
    response.raise_for_status()
    envelope = json.loads(response.text.split("\n\n")[1])
    for entry in envelope:
        if isinstance(entry, list) and len(entry) > 2 and entry[0] == "wrb.fr":
            decoded = json.loads(entry[2])
            url = decoded[1]
            if isinstance(url, str) and url.startswith("http"):
                return url
    return None


def _resolve_article_url(link: str) -> str | None:
    """Resout l'URL editeur derriere un lien Google News RSS."""
    if "news.google.com" not in link:
        return link

    try:
        article_id = link.split("/articles/")[1].split("?")[0]
    except IndexError:
        return None

    # Ancien format : l'URL est directement encodee en base64 dans l'identifiant.
    try:
        padded = article_id + "=" * (-len(article_id) % 4)
        raw = base64.urlsafe_b64decode(padded)
        match = re.search(rb'https?://[^\x00-\x20"\\]+', raw)
        if match:
            candidate = match.group(0).decode("utf-8", errors="ignore")
            if "google.com" not in candidate:
                return candidate
    except Exception:
        pass

    # Nouveau format : decodage via l'API interne de Google News.
    try:
        return _decode_google_news_url(article_id)
    except Exception as exc:
        log(f"Decodage Google News impossible: {exc}")
        return None


def _fetch_article_text(url: str, max_chars: int = MAX_EXTRACT_CHARS) -> str:
    """Extrait le texte principal d'une page article (best effort)."""
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
            tag.decompose()
        paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        text = " ".join(p for p in paragraphs if len(p) > 60)
        return text[:max_chars]
    except Exception:
        return ""


def enrich_news_with_extracts(news: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ajoute un extrait du contenu de chaque article (limite aux premiers articles)."""
    for item in news[:MAX_ARTICLES_TO_FETCH]:
        if item.get("extract"):
            continue
        resolved = _resolve_article_url(item["link"])
        if resolved:
            item["link"] = resolved
        extract = _fetch_article_text(resolved) if resolved else ""
        item["extract"] = extract
        log(f"Extrait article ({len(extract)} car.) : {item['title'][:60]}")
    return news


# ---------------------------------------------------------------------------
# Synthese LLM
# ---------------------------------------------------------------------------

def _build_synthesis_corpus(news: list[dict[str, Any]], lookback_hours: int) -> str:
    date_fr = datetime.now().strftime("%d/%m/%Y")
    lines = [f"Date du jour : {date_fr}. Fenêtre de veille : {lookback_hours} heures.", ""]
    for index, item in enumerate(news, start=1):
        lines.append(f"--- Source [{index}] ---")
        lines.append(f"Rubrique : {item['category_label']}")
        lines.append(f"Titre : {item['title']}")
        lines.append(f"Source : {item['source']}")
        lines.append(f"Lien : {item['link']}")
        lines.append(f"Publié : {_format_date(item['published_at'])}")
        extract = (item.get("extract") or "").strip()
        if extract:
            lines.append(f"Extrait : {extract}")
        else:
            lines.append("Extrait : (contenu non récupéré, seul le titre est disponible)")
        lines.append("")
    return "\n".join(lines)


def generate_llm_synthesis(news: list[dict[str, Any]], lookback_hours: int) -> str | None:
    """Demande au LLM une synthese longue du marche SCPI a partir des articles."""
    if not news:
        return None
    corpus = _build_synthesis_corpus(news, lookback_hours)
    return chat_completion(
        SYNTHESIS_SYSTEM_PROMPT,
        "Voici les articles SCPI collectés aujourd'hui. "
        "Rédige l'article éditorial quotidien du marché SCPI, en citant les sources par numéro. "
        "Si l'actualité du jour est mince, complète avec ta connaissance du marché SCPI et des tendances récentes "
        "pour atteindre les 900 à 1400 mots demandés.\n\n" + corpus,
        max_tokens=6000,
    )


# ---------------------------------------------------------------------------
# Synthese deterministe (repli sans LLM)
# ---------------------------------------------------------------------------

def generate_scpi_daily_commentary(
    news: list[dict[str, Any]], lookback_hours: int
) -> tuple[str, list[str]]:
    grouped = _group_by_category(news)
    active = [(label, items) for label, items in grouped.items() if items]
    window = f"{lookback_hours}h"

    if not active:
        return (
            f"Aucune actualité SCPI publiée dans les dernières {window} n'a été détectée dans les flux suivis. "
            "Journée calme sur le front des annonces publiques.",
            [],
        )

    total = len(news)
    sources = {item["source"] for item in news}
    most_active = max(active, key=lambda entry: len(entry[1]))
    intro = (
        f"{total} actualité(s) SCPI détectée(s) sur les dernières {window}, "
        f"issues de {len(sources)} source(s). "
        f"La rubrique la plus active est « {most_active[0]} » ({len(most_active[1])} news)."
    )

    bullets = []
    for label, items in active:
        first = items[0]
        bullets.append(f"{label} : {first['source']} - {first['title']}")
    return intro, bullets


# ---------------------------------------------------------------------------
# Blocs HTML
# ---------------------------------------------------------------------------

def _sgp_mentions(news: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compte les mentions de chaque SGP / vehicule suivi dans les titres collectes."""
    mentions = []
    for sgp in SGP_WATCHLIST:
        needle = sgp.lower()
        hits = [item for item in news if needle in f"{item['title']} {item['source']}".lower()]
        if hits:
            hits.sort(key=lambda item: item["published_at"], reverse=True)
            mentions.append({"sgp": sgp, "count": len(hits), "latest": hits[0]})
    mentions.sort(key=lambda entry: entry["count"], reverse=True)
    return mentions


def _build_key_figures_html(news: list[dict[str, Any]], lookback_hours: int) -> str:
    grouped = _group_by_category(news)
    sources = {item["source"] for item in news}
    figures = [
        ("News détectées", str(len(news))),
        ("Sources distinctes", str(len(sources))),
        ("Rubriques actives", f"{sum(1 for items in grouped.values() if items)}/{len(SCPI_CATEGORIES)}"),
        ("Fenêtre de veille", f"{lookback_hours}h"),
    ]
    cells = ""
    for label, value in figures:
        cells += f"""
        <td width="25%" align="center" bgcolor="#f9f9f9" style="background-color:#f9f9f9;padding:12px 6px;border:1px solid #eeeeee;font-family:{FONT};">
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                <tr><td align="center" style="font-family:{FONT};font-size:22px;line-height:28px;font-weight:bold;color:{AURA_COLOR};">{escape(value)}</td></tr>
                <tr><td align="center" style="font-family:{FONT};font-size:11px;line-height:16px;color:#666666;text-transform:uppercase;">{escape(label)}</td></tr>
            </table>
        </td>
        """
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;margin-bottom:16px;">
        <tr>{cells}</tr>
    </table>
    """


def _build_sgp_radar_html(news: list[dict[str, Any]]) -> str:
    mentions = _sgp_mentions(news)
    if not mentions:
        rows = f"""
        <tr>
            <td colspan="3" style="padding:10px;font-family:{FONT};color:#555555;">
                Aucune société de gestion suivie n'est citée dans les actualités du jour.
            </td>
        </tr>
        """
    else:
        rows = ""
        for entry in mentions:
            latest = entry["latest"]
            rows += f"""
            <tr>
                <td style="padding:8px 10px;border-bottom:1px solid #eeeeee;font-family:{FONT};font-weight:bold;">{escape(entry["sgp"])}</td>
                <td align="center" style="padding:8px 10px;border-bottom:1px solid #eeeeee;font-family:{FONT};color:#555555;">{entry["count"]}</td>
                <td style="padding:8px 10px;border-bottom:1px solid #eeeeee;font-family:{FONT};">
                    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                        <tr>
                            <td style="font-family:{FONT};font-size:13px;line-height:19px;">
                                <a href="{escape(latest["link"])}" style="font-family:{FONT};color:{AURA_COLOR};text-decoration:none;">{escape(latest["title"])}</a>
                            </td>
                        </tr>
                        <tr>
                            <td style="font-family:{FONT};font-size:11px;line-height:16px;color:#888888;padding-top:2px;">
                                {escape(latest["source"])} - {_format_date(latest["published_at"])}
                            </td>
                        </tr>
                    </table>
                </td>
            </tr>
            """

    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;margin-top:20px;">
        <tr><td>{dark_header("Radar sociétés de gestion")}</td></tr>
    </table>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;font-family:{FONT};font-size:13px;border:1px solid #eeeeee;">
        <tr>
            <th align="left" bgcolor="#f9f9f9" style="background-color:#f9f9f9;font-family:{FONT};padding:8px 10px;border-bottom:1px solid #dddddd;">SGP / véhicule</th>
            <th align="center" bgcolor="#f9f9f9" style="background-color:#f9f9f9;font-family:{FONT};padding:8px 10px;border-bottom:1px solid #dddddd;">Mentions</th>
            <th align="left" bgcolor="#f9f9f9" style="background-color:#f9f9f9;font-family:{FONT};padding:8px 10px;border-bottom:1px solid #dddddd;">Dernière actualité</th>
        </tr>
        {rows}
    </table>
    """


def _daily_section_header(title: str) -> str:
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;">
        <tr>
            <td bgcolor="{AURA_COLOR}" style="background-color:{AURA_COLOR};padding:9px 12px;font-family:{FONT};font-size:14px;line-height:18px;font-weight:bold;color:#ffffff;">
                {escape(title)}
            </td>
        </tr>
    </table>
    """


def _daily_article_text_to_html(text: str) -> str:
    rows = []
    skip_section = False
    for raw_block in re.split(r"\n\s*\n", text):
        block = raw_block.strip()
        if not block:
            continue
        if block.startswith("### "):
            title = block[4:].strip()
            normalized_title = title.lower()
            skip_section = any(word in normalized_title for word in ("source", "sources", "lien", "liens"))
            if skip_section:
                continue
            rows.append(
                f"""
                <tr>
                    <td style="padding:16px 0 6px 0;font-family:{FONT};font-size:16px;line-height:21px;font-weight:bold;color:{AURA_COLOR};">
                        {escape(title)}
                    </td>
                </tr>
                """
            )
            continue

        if skip_section:
            continue

        block = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", block)
        block = re.sub(r"https?://\S+", "", block)
        block_text = block.replace("\n", " ")
        rows.append(
            f"""
            <tr>
                <td style="padding:0 0 12px 0;font-family:{FONT};font-size:14px;line-height:21px;color:#333333;">
                    {escape(block_text)}
                </td>
            </tr>
            """
        )

    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;">
        {''.join(rows)}
    </table>
    """


def _build_daily_fallback_html(news: list[dict[str, Any]], lookback_hours: int) -> str:
    commentary, bullets = generate_scpi_daily_commentary(news, lookback_hours)
    bullet_rows = ""
    for item in bullets:
        bullet_rows += f"""
        <tr>
            <td width="16" valign="top" style="padding:0 0 7px 0;font-family:{FONT};font-size:14px;line-height:20px;color:{AURA_COLOR};">-</td>
            <td valign="top" style="padding:0 0 7px 0;font-family:{FONT};font-size:14px;line-height:20px;color:#333333;">{escape(item)}</td>
        </tr>
        """

    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#f7fbf7" style="background-color:#f7fbf7;border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;">
        <tr>
            <td width="4" bgcolor="#00C982" style="background-color:#00C982;font-size:0;line-height:0;">&nbsp;</td>
            <td style="padding:14px 16px;font-family:{FONT};">
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                    <tr>
                        <td style="font-family:{FONT};font-size:12px;line-height:18px;font-weight:bold;color:#00C982;text-transform:uppercase;padding-bottom:6px;">
                            Synthese du jour
                        </td>
                    </tr>
                    <tr>
                        <td style="font-family:{FONT};font-size:14px;line-height:21px;color:#333333;padding-bottom:10px;">
                            {escape(commentary)}
                        </td>
                    </tr>
                    <tr>
                        <td>
                            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                                {bullet_rows}
                            </table>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
    """


def _build_daily_sources_html(news: list[dict[str, Any]]) -> str:
    if not news:
        return f"""
        <tr>
            <td style="padding:10px 0;font-family:{FONT};font-size:13px;line-height:19px;color:#555555;">
                Aucune source detectee sur la fenetre de veille.
            </td>
        </tr>
        """

    rows = ""
    for index, item in enumerate(news, start=1):
        rows += f"""
        <tr>
            <td valign="top" width="32" style="padding:10px 0;border-bottom:1px solid #eeeeee;font-family:{FONT};font-size:12px;line-height:18px;color:#666666;">
                [{index}]
            </td>
            <td valign="top" style="padding:10px 0;border-bottom:1px solid #eeeeee;font-family:{FONT};">
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
                    <tr>
                        <td style="font-family:{FONT};font-size:13px;line-height:19px;">
                            <a href="{escape(item["link"])}" style="font-family:{FONT};font-size:13px;line-height:19px;color:{AURA_COLOR};font-weight:bold;text-decoration:none;">{escape(item["title"])}</a>
                        </td>
                    </tr>
                    <tr>
                        <td style="font-family:{FONT};font-size:12px;line-height:18px;color:#777777;padding-top:2px;">
                            {escape(item["source"])} - {_format_date(item["published_at"])}
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        """
    return rows


DAILY_BULLET_SYNTHESIS_PROMPT = """Tu es analyste senior du marche des SCPI en France.
Tu rediges la synthese quotidienne d'une newsletter interne lue par le directeur des investissements et les professionnels de la gestion d'actifs.
Le lecteur doit comprendre l'etat reel du marche et le detail des operations SANS ouvrir un seul lien : la synthese doit etre dense, factuelle et chiffree.

Regles imperatives :
- Tu t'appuies EXCLUSIVEMENT sur les sources fournies. Tu n'inventes JAMAIS un chiffre, un taux, un montant, un nom, une date ou un locataire qui n'y figure pas.
- Tu extrais et fais remonter le maximum de donnees chiffrees presentes dans les extraits : montants, taux, prix de parts, surfaces, dates, durees de bail, capitalisations, TOF, etc.
- Si une donnee n'est pas dans les sources, tu l'OMETS simplement (tu n'ecris jamais "non communique" ni une valeur inventee).
- Tu cites les sources avec leur numero, par exemple [1] ou [2], a la fin de chaque ligne ou fiche concernee.
- Tu ne recopies jamais les URL et tu n'ajoutes pas de section sources/liens.
- Tu ecris en francais professionnel, dense, sans phrases de remplissage.

Structure de sortie (texte brut, pas de markdown sauf "###", "-" et "**gras**") :
Tu produis UNIQUEMENT les sections ci-dessous pour lesquelles tu disposes de matiere. Tu respectes cet ordre et ces intitules exacts (emoji compris) :

### 📊 Chiffres du jour
- Chiffres macro du marche SCPI presents dans les sources : collecte nette, capitalisation totale, taux de distribution moyen, marche secondaire / parts en attente, parts de marche des leaders. Une donnee par bullet, chiffree, avec la variation vs periode precedente si disponible. [n]

### 🏗️ Acquisitions & cessions
C'est la section la PLUS IMPORTANTE. Pour CHAQUE acquisition ou cession citee dans les sources, tu produis une fiche dediee au format suivant (1 fiche = 1 bullet "-" avec une ligne de titre en gras, puis des lignes de detail en dessous) :
- **{Nom SCPI} ({Societe de gestion}) — {Type d'actif} — {Ville, Pays}**
  Prix : {montant} M€ | Taux acte en mains : {x}% | Locataire : {nom} | Bail residuel : {duree} | Acquis le {date}
  {Une phrase de contexte factuelle si l'info existe : role de l'actif, TOF du portefeuille, importance pour la SCPI.} [n]
Tu ne mets dans la ligne "Prix : ... | ..." que les champs reellement presents dans la source, separes par " | ". Pour une cession, indique le prix de vente et l'eventuelle plus/moins-value. S'il n'y a aucune operation dans les sources, ecris une seule bullet : "- Aucune acquisition ou cession publiee dans la veille du jour."

### 💰 Collectes & prix de parts
- Une ligne par SCPI/SGP concernee : capitalisation atteinte, collecte, revalorisation ou baisse de prix de part (ancien -> nouveau, %), suspension, dividende verse. Prefixe par "✅" pour un signal positif, "⚠️" pour un signal de vigilance. Mets le nom de la SCPI en **gras**. [n]

### ⚡ Nouveautes marche
- Lancements de nouvelles SCPI, franchissements de seuils de capitalisation, nouvelles strategies. Nom en **gras**, puis les faits chiffres. [n]

### 📋 Reglementaire & divers
- Contexte taux (OAT 10 ans, BCE, taux credit), evolutions fiscales, structure du marche, tendances de fond. Chiffre quand disponible. [n]

Contraintes finales :
- N'invente pas de section. Si une section n'a aucune matiere dans les sources, supprime-la entierement.
- Chaque bullet doit etre autonome et dense. Pas de paragraphe hors structure."""


def generate_llm_synthesis(news: list[dict[str, Any]], lookback_hours: int) -> str | None:
    """Demande au LLM une synthese courte par categories, adaptee a la daily."""
    if not news:
        return None
    corpus = _build_synthesis_corpus(news, lookback_hours)
    return chat_completion(
        DAILY_BULLET_SYNTHESIS_PROMPT,
        "Voici les articles SCPI collectes aujourd'hui. "
        "Redige la synthese quotidienne en suivant exactement la structure de sections imposee, "
        "en privilegiant le detail chiffre des acquisitions/cessions, et en citant les sources par numero.\n\n"
        + corpus,
        max_tokens=6000,
    )


def _md_inline(text: str) -> str:
    """Echappe le texte puis reintroduit le gras **...** en <strong>."""
    rendered = escape(text)
    return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", rendered)


def _daily_bullet_text_to_html(text: str) -> str:
    rows = []
    skip_section = False
    bullet_lines: list[str] = []

    def flush_bullet() -> None:
        if not bullet_lines:
            return
        if len(bullet_lines) == 1:
            content = bullet_lines[0]
        else:
            inner_rows = "".join(
                f"""<tr><td style="padding:0 0 3px 0;font-family:{FONT};font-size:14px;line-height:21px;color:#333333;">{line}</td></tr>"""
                for line in bullet_lines
            )
            content = f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">{inner_rows}</table>"""
        rows.append(
            f"""
            <tr>
                <td width="16" valign="top" style="padding:0 0 10px 0;font-family:{FONT};font-size:14px;line-height:21px;color:{AURA_COLOR};">-</td>
                <td valign="top" style="padding:0 0 10px 0;font-family:{FONT};font-size:14px;line-height:21px;color:#333333;">
                    {content}
                </td>
            </tr>
            """
        )
        bullet_lines.clear()

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            flush_bullet()
            continue

        if line.startswith("### "):
            flush_bullet()
            title = line[4:].strip()
            normalized_title = title.lower()
            skip_section = any(word in normalized_title for word in ("source", "sources", "lien", "liens"))
            if skip_section:
                continue
            rows.append(
                f"""
                <tr>
                    <td colspan="2" style="padding:18px 0 8px 0;font-family:{FONT};font-size:15px;line-height:20px;font-weight:bold;color:{AURA_COLOR};">
                        {_md_inline(title)}
                    </td>
                </tr>
                """
            )
            continue

        if skip_section:
            continue

        line = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", line)
        line = re.sub(r"https?://\S+", "", line).strip()
        if not line:
            continue

        if line.startswith(("- ", "* ")):
            flush_bullet()
            bullet_lines.append(_md_inline(line[2:].strip()))
        else:
            # Ligne de detail rattachee a la fiche (bullet) en cours.
            bullet_lines.append(_md_inline(line))

    flush_bullet()

    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;">
        {''.join(rows)}
    </table>
    """


def _fallback_category_bullets(news: list[dict[str, Any]], lookback_hours: int) -> str:
    grouped = _group_by_category(news)
    rows = [
        f"""
        <tr>
            <td colspan="2" style="padding:0 0 7px 0;font-family:{FONT};font-size:15px;line-height:20px;font-weight:bold;color:{AURA_COLOR};">
                Lecture rapide
            </td>
        </tr>
        <tr>
            <td width="16" valign="top" style="padding:0 0 7px 0;font-family:{FONT};font-size:14px;line-height:20px;color:{AURA_COLOR};">-</td>
            <td valign="top" style="padding:0 0 7px 0;font-family:{FONT};font-size:14px;line-height:20px;color:#333333;">
                {len(news)} actualite(s) SCPI detectee(s) sur les dernieres {lookback_hours}h.
            </td>
        </tr>
        """
    ]
    for label, items in grouped.items():
        if not items:
            continue
        rows.append(
            f"""
            <tr>
                <td colspan="2" style="padding:16px 0 7px 0;font-family:{FONT};font-size:15px;line-height:20px;font-weight:bold;color:{AURA_COLOR};">
                    {escape(label)}
                </td>
            </tr>
            """
        )
        for item in items[:3]:
            rows.append(
                f"""
                <tr>
                    <td width="16" valign="top" style="padding:0 0 7px 0;font-family:{FONT};font-size:14px;line-height:20px;color:{AURA_COLOR};">-</td>
                    <td valign="top" style="padding:0 0 7px 0;font-family:{FONT};font-size:14px;line-height:20px;color:#333333;">
                        {escape(item["title"])} ({escape(item["source"])})
                    </td>
                </tr>
                """
            )
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;">
        {''.join(rows)}
    </table>
    """


def generate_scpi_daily_html(news: list[dict[str, Any]] | None = None) -> str:
    lookback = daily_lookback_hours()
    live_collection = news is None
    if live_collection:
        news = collect_scpi_daily_news()
        news = enrich_news_with_extracts(news)

    date_fr = datetime.now().strftime("%d/%m/%Y")
    llm_synthesis = generate_llm_synthesis(news, lookback) if live_collection else None
    synthesis_section = (
        _daily_bullet_text_to_html(llm_synthesis)
        if llm_synthesis
        else _fallback_category_bullets(news, lookback)
    )
    source_rows = _build_daily_sources_html(news)

    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;">
        <tr>
            <td style="padding:0 0 6px 0;font-family:{FONT};font-size:20px;line-height:26px;font-weight:bold;color:{AURA_COLOR};">
                Synthese quotidienne du marche SCPI
            </td>
        </tr>
        <tr>
            <td style="padding:0 0 16px 0;font-family:{FONT};font-size:13px;line-height:19px;color:#555555;">
                Actualites publiques publiees dans les <strong>dernieres {lookback}h</strong>, relevees au <strong>{date_fr}</strong>.
            </td>
        </tr>
        <tr>
            <td style="padding:0 0 12px 0;">{_daily_section_header("Synthese de marche")}</td>
        </tr>
        <tr>
            <td style="padding:0 0 20px 0;">{synthesis_section}</td>
        </tr>
        <tr>
            <td style="padding:0 0 10px 0;">{_daily_section_header("Sources du jour")}</td>
        </tr>
        <tr>
            <td>
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;">
                    {source_rows}
                </table>
            </td>
        </tr>
    </table>
    """


def _generate_scpi_daily_html_legacy(news: list[dict[str, Any]] | None = None) -> str:
    lookback = daily_lookback_hours()
    live_collection = news is None
    if live_collection:
        news = collect_scpi_daily_news()
        news = enrich_news_with_extracts(news)

    date_fr = datetime.now().strftime("%d/%m/%Y")
    grouped = _group_by_category(news)
    key_figures_html = _build_key_figures_html(news, lookback)
    news_rows = _build_news_rows(grouped)
    sgp_radar_html = _build_sgp_radar_html(news)
    watchlist_html = _build_watchlist_html(grouped)

    llm_synthesis = generate_llm_synthesis(news, lookback) if live_collection else None
    if llm_synthesis:
        synthesis_html = synthesis_text_to_html(llm_synthesis, FONT, AURA_COLOR)
    else:
        commentary, bullets = generate_scpi_daily_commentary(news, lookback)
        bullet_html = "".join(
            f"<li style=\"margin-bottom:6px;\">{escape(item)}</li>" for item in bullets
        )
        synthesis_html = highlight_box(
            "Synthèse du jour",
            f"""
            {escape(commentary)}
            <ul style="font-family:{FONT};font-size:13px;line-height:18px;color:#333333;margin:10px 0 0 18px;padding:0;">
                {bullet_html}
            </ul>
            """,
        )

    if llm_synthesis:
        synthesis_section = f"""
        {dark_header("Synthèse de marché")}
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;border:1px solid #eeeeee;margin-bottom:20px;">
            <tr><td style="padding:16px 18px;">{synthesis_html}</td></tr>
        </table>
        """
    else:
        synthesis_section = synthesis_html

    if not news_rows:
        news_rows = f"""
        <tr>
            <td style="padding:10px;font-family:{FONT};color:#555555;">
                Aucune actualité SCPI datée des dernières {lookback}h n'a été trouvée dans les flux suivis.
            </td>
        </tr>
        """

    return f"""
    <div style="font-family:{FONT};">
        <h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">Synthèse quotidienne du marché SCPI</h2>
        <p style="font-family:{FONT};font-size:13px;color:#555555;margin:0 0 16px 0;">
            Actualités publiques publiées dans les <strong>dernières {lookback}h</strong>,
            relevées au <strong>{date_fr}</strong>.
        </p>
        {key_figures_html}
        {synthesis_section}
        {dark_header("Sources du jour")}
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;font-family:{FONT};font-size:13px;border:1px solid #eeeeee;">
            {news_rows}
        </table>
        {sgp_radar_html}
        {watchlist_html}
    </div>
    """
