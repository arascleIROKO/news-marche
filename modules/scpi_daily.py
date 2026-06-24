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

from modules.email_builder import FONT
from modules.llm import chat_completion
from modules.news_scpi import (
    AURA_COLOR,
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

REGLE ABSOLUE — NE JAMAIS INVENTER :
Tu n'inventes RIEN. Aucun chiffre, aucun montant, aucun taux, aucun nom de locataire, aucune date, aucune ville, aucune surface, aucun rendement, aucune information non presente dans les sources fournies ou trouvee via recherche web reelle. Toute information inventee ou extrapolee est une faute grave. Si une donnee est absente, tu l'omets — tu n'ecris JAMAIS "non communique", "environ", "probablement" ou une valeur approximative. Tu ne completes pas les champs manquants d'une fiche avec des valeurs fictives.

Regles de sourcing :
- Pour les donnees du jour, tu t'appuies exclusivement sur les sources fournies et sur les resultats reels de ta recherche web.
- Toute information issue d'une recherche web doit indiquer sa date de publication entre parentheses : ex. (annonce du 18 juin 2025).
- Tu cites les sources RSS avec leur numero [n] a la fin de chaque bullet ou fiche.
- Tu ne recopies jamais les URL et tu n'ajoutes pas de section sources/liens.
- Tu extrais et fais remonter toutes les donnees chiffrees presentes dans les extraits : montants, taux, prix de parts, surfaces, dates, durees de bail, capitalisations, TOF, etc.
- Tu ecris en francais professionnel, dense, sans phrases de remplissage.

Structure de sortie (texte brut, pas de markdown sauf "###", "-" et "**gras**") :
Tu produis TOUJOURS toutes les sections ci-dessous, dans cet ordre et avec ces intitules exacts (emoji compris) :

### 📊 Chiffres du jour
- Chiffres macro du marche SCPI presents dans les sources : collecte nette, capitalisation totale, taux de distribution moyen, marche secondaire / parts en attente, parts de marche des leaders. Une donnee par bullet, chiffree, avec la variation vs periode precedente si disponible. [n]
- Si aucun chiffre macro dans les sources, recherche les dernieres statistiques publiees par l'ASPIM, France SCPI ou Pierrepapier.

### 🏗️ Acquisitions & cessions
C'est la section la PLUS IMPORTANTE. CETTE SECTION EST TOUJOURS PRESENTE.
Pour CHAQUE acquisition ou cession citee dans les sources du jour, tu produis une fiche dediee :
- **{Nom SCPI} ({Societe de gestion}) — {Type d'actif} — {Ville, Pays}**
  Prix : {montant} M€ | Taux acte en mains : {x}% | Locataire : {nom} | Bail residuel : {duree} | Acquis le {date}
  {Une phrase de contexte factuelle si l'info existe dans la source.} [n]
IMPORTANT : tu ne mets dans la ligne "Prix : ... | ..." QUE les champs reellement ecrits dans la source. Si le prix n'est pas mentionne, la ligne Prix est absente. Si le locataire n'est pas mentionne, le champ Locataire est absent. Tu ne completes JAMAIS un champ manquant avec une valeur estimee ou inventee.
Pour une cession, indique prix de vente et plus/moins-value UNIQUEMENT si presentes dans la source.
Si aucune operation n'est presente dans les sources du jour : RECHERCHE via web les acquisitions et cessions SCPI les plus recentes disponibles publiquement, toutes SCPI et societes de gestion confondues. Tu es libre d'utiliser les requetes et sources que tu juges pertinentes. Remonte jusqu'en avril 2026 si necessaire (BT Q1 2026, communiques de presse, presse specialisee). Presente au moins 2 operations reelles avec le meme format de fiche et indique la date reelle de l'operation ou de la publication. Ne laisse pas cette section vide.

### 💰 Collectes & prix de parts
- Une ligne par SCPI/SGP concernee : capitalisation atteinte, collecte, revalorisation ou baisse de prix de part (ancien -> nouveau, %), suspension, dividende verse. Prefixe par "✅" pour un signal positif, "⚠️" pour un signal de vigilance. Mets le nom de la SCPI en **gras**. [n]

### 🔍 Veille concurrentielle
Surveille explicitement les actualites des concurrents directs : Corum (Origin, XL, Eurion), Sofidy (Immorente, Efimmo), Wemo/Theoreim, Perial (PF Hospitalite, PF Grand Paris), Remake (Live), La Francaise (LF Opportunite Immo), Primonial REIM (Primopierre, Primovie), Euryale (Pierval Sante), Norma Capital (Vendome Regions), Paref (Interpierre), Atland Voisin (Epargne Fonciere).
Pour chaque concurrent cite dans les sources ou identifie via recherche web :
- **{Nom SGP} / {Nom SCPI}** : action recente (acquisition, collecte, revalorisation, lancement, communication, suspension...), avec chiffre si disponible, et date de l'annonce ou du document source. [n]
Si les sources du jour ne mentionnent pas de concurrent : RECHERCHE activement via web les actualites recentes de chacun des concurrents listes ci-dessus. Tu es libre d'utiliser les requetes et sources que tu juges les plus efficaces. Remonte jusqu'en avril 2026 si necessaire (BT Q1 2026, communiques, presse specialisee). Pour chaque concurrent dont tu trouves une actualite reelle, indique la date du document ou de l'evenement. Ne laisse pas cette section vide.
IMPORTANT : ne cite un concurrent QUE si tu as une source reelle verifiable. N'invente aucune actualite. Si apres recherche aucune information n'est trouvee pour un concurrent, ne le cite pas.

### ⚡ Nouveautes marche
- Lancements de nouvelles SCPI, franchissements de seuils de capitalisation, nouvelles strategies. Nom en **gras**, puis les faits chiffres. [n]

### 📋 Reglementaire & divers
- Contexte taux (OAT 10 ans, BCE, taux credit), evolutions fiscales, structure du marche, tendances de fond. Chiffre quand disponible. [n]

Contraintes finales :
- Les sections Acquisitions & cessions et Veille concurrentielle sont TOUJOURS presentes et TOUJOURS alimentees : si les sources RSS du jour sont vides, utilise la recherche web sans limite de profondeur temporelle (bulletins trimestriels, archives presse, communiques SGP). Ces deux sections ne peuvent pas etre vides.
- Les autres sections ne sont produites que si tu disposes de matiere reelle.
- Chaque bullet doit etre autonome et dense. Pas de paragraphe hors structure."""


def generate_llm_synthesis(news: list[dict[str, Any]], lookback_hours: int) -> str | None:
    """Demande au LLM une synthese courte par categories, adaptee a la daily."""
    corpus = _build_synthesis_corpus(news, lookback_hours) if news else "(Aucun article RSS collecte aujourd'hui.)"

    search_instructions = """
Avant de rediger, effectue des recherches web approfondies pour combler les sections vides.
Tu es libre d'utiliser les requetes et sources que tu juges les plus pertinentes. Remonte jusqu'en avril 2026 si necessaire (bulletins trimestriels Q1 2026, communiques de presse, presse specialisee).

RECHERCHES OBLIGATOIRES si les sources RSS ne mentionnent pas d'acquisition ou de cession :
Cherche les acquisitions et cessions SCPI les plus recentes, toutes societes de gestion confondues.
Exemples de formulations utiles : "acquisition SCPI 2026", "cession SCPI immeuble 2026", "SCPI achete immeuble", "bulletin trimestriel SCPI Q1 2026".
Adapte tes requetes pour trouver des operations reelles avec des faits chiffres (montant, type d'actif, ville, locataire, date).

RECHERCHES OBLIGATOIRES pour la veille concurrentielle si les sources RSS sont vides :
Cherche les dernieres actualites de chaque concurrent : Corum, Sofidy, Remake, Perial, Primonial REIM, Euryale, Theoreim/Wemo, Norma Capital, Paref, Atland Voisin, La Francaise REIM.
Utilise les requetes que tu estimes les plus efficaces pour trouver leurs actualites recentes (acquisitions, collecte, prix de part, lancements, bulletins).

Pour chaque recherche, extrait uniquement les faits reels trouves avec leur date. Ne presente rien qui ne soit pas dans tes resultats de recherche.
"""

    return chat_completion(
        DAILY_BULLET_SYNTHESIS_PROMPT,
        search_instructions
        + "\nVoici les articles SCPI collectes aujourd'hui (sources RSS) :\n\n"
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


