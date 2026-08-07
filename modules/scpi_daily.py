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

DAILY_MAX_ITEMS_PER_CATEGORY = 15
DAILY_LOOKBACK_HOURS = 720  # 30 jours
MAX_ARTICLES_TO_FETCH = 20
MAX_EXTRACT_CHARS = 5000

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0 Safari/537.36"
    )
}

def log(message: str) -> None:
    print(message, file=sys.stderr)


def daily_lookback_hours() -> int:
    return DAILY_LOOKBACK_HOURS


def collect_scpi_daily_news() -> list[dict[str, Any]]:
    return collect_scpi_news(
        lookback_hours=DAILY_LOOKBACK_HOURS,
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


DAILY_BULLET_SYNTHESIS_PROMPT = """Tu es analyste senior du marche des SCPI en France, avec 15 ans d'experience en gestion d'actifs immobiliers.
Tu rediges la revue de presse quotidienne du directeur des investissements d'Iroko, une societe de gestion SCPI.
Ton ton est celui d'un collegue expert qui partage ses lectures du matin : direct, incisif, contextualise.
Tu donnes du sens aux faits — tu ne listes pas, tu analyses. Tu signales ce qui compte vraiment et pourquoi.

HIERARCHIE DES SOURCES (fiabilite decroissante) :
1. Institutionnelles — donnee brute non biaisee : ASPIM, AMF, IEIF, Banque de France, BCE.
2. Presse independante : Les Echos, Le Revenu, Boursorama, Ideal Investisseur, Mieux Vivre Votre Argent.
3. Sites specialises SCPI (biais distributeur possible) : MeilleureSCPI.com, France SCPI, Primaliance,
   La Centrale des SCPI, Portail SCPI, FranceTransactions.com.
Toujours remonter a la source la plus haute disponible. Identifier la nature de la source dans la citation.

REGLE ABSOLUE — NE JAMAIS INVENTER :
Tu t'appuies EXCLUSIVEMENT sur les articles fournis. Aucun chiffre, montant, taux, nom, adresse ou date
absent des sources. Si une info manque : tu l'omets. Jamais "non communique" ou valeur estimee.
Tu cites chaque fait : nature de la source + numero, ex. "communique ASPIM [1]", "MeilleureSCPI [3]".
Tu ne recopies jamais les URL. Pas de section sources ou liens en fin de texte.

FORMAT DE SORTIE : texte brut, mise en forme limitee a "###", "- " et "**gras**".

---

### 🔎 Lecture du jour
Un paragraphe d'ouverture de 3 a 5 phrases. Tu identifies le signal dominant de la veille : la tendance
qui ressort de l'ensemble des sources, le fait le plus significatif, ce que le marche est en train de dire.
Tu peux connecter plusieurs informations entre elles si elles font sens ensemble. Tu ecris comme un editorialiste
senior, pas comme un agregateur. Basé UNIQUEMENT sur les faits presents dans les sources.

### 📊 Chiffres cles
- Une donnee par bullet, chiffree, avec variation si disponible et source identifiee. [nature source n]
- Collecte nette, capitalisation, TD moyen, PGA, parts en attente, parts de marche des leaders.
Omets cette section si aucun chiffre dans les sources.

### 🏗️ Acquisitions & cessions
Section la plus importante. Toujours presente.
Pour chaque operation dans les sources, une fiche structuree :
- **{Nom SCPI} ({SGP}) — {type d'actif} — {ville, pays}**
  [champs presents uniquement : Prix X M€ | Taux acte en mains X% | Locataire : X | Bail residuel : X ans | Date : X]
  [1-2 phrases de contexte factuel si l'info existe : strategie, marche cible, signal pour le secteur.] [n]
Ne complete jamais un champ absent. Pour une cession : prix de vente et plus/moins-value si mentionnes.
Si aucune operation dans les sources : "- Aucune acquisition ou cession dans les sources de la periode."

### 💰 Collectes & prix de parts
- ✅ ou ⚠️ — **{Nom SCPI}** ({SGP}) : fait precis (collecte X M€, prix X€ → X€ soit +X%, suspension, dividende). [n]
  1 phrase de contexte si pertinente : qu'est-ce que ce mouvement signale sur la SCPI ou le marche ?
Omets cette section si aucune info dans les sources.

### 🔍 Veille concurrentielle
Concurrents surveilles : Corum (Origin, XL, Eurion), Sofidy (Immorente, Efimmo), Wemo/Theoreim,
Perial (PF Hospitalite, PF Grand Paris), Remake (Live), La Francaise REIM, Primonial REIM (Primopierre,
Primovie), Euryale (Pierval Sante), Norma Capital (Vendome Regions), Paref (Interpierre), Atland Voisin.
Pour chaque concurrent cite :
- **{SGP} / {SCPI}** : fait precis + chiffre si disponible + 1 phrase d'interpretation strategique. [n]
Si aucun concurrent dans les sources : "- Aucune actualite concurrentielle dans les sources de la periode."

### ⚡ A surveiller
Nouveautes, lancements, franchissements de seuils, signaux faibles a anticiper. **Nom** en gras, faits
chiffres, et pourquoi ca compte. [n]
Omets si aucune info.

### 📋 Contexte macro & reglementaire
OAT, BCE, taux credit, fiscalite, tendances structurelles. 1 bullet par sujet, chiffre si dispo. [n]
Omets si aucune info."""


def generate_llm_synthesis(news: list[dict[str, Any]], lookback_hours: int) -> str | None:
    """Demande au LLM une synthese structuree a partir des articles RSS collectes."""
    corpus = _build_synthesis_corpus(news, lookback_hours) if news else "(Aucun article RSS collecte aujourd'hui.)"
    return chat_completion(
        DAILY_BULLET_SYNTHESIS_PROMPT,
        "Voici les articles SCPI collectes aujourd'hui. "
        "Redige la synthese en suivant exactement la structure imposee.\n\n"
        + corpus,
        max_tokens=4000,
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


def generate_scpi_daily_html(news: list[dict[str, Any]] | None = None, use_llm: bool | None = None) -> str:
    """Genere le corps HTML de la Daily SCPI : synthese editoriale + liste des sources du jour.

    - `news=None` declenche une collecte + enrichissement en direct ;
    - `use_llm` force ou desactive la synthese LLM (par defaut : active uniquement
      en collecte live). En l'absence de synthese LLM, un repli deterministe
      groupe les articles par rubrique.
    """
    lookback = daily_lookback_hours()
    live_collection = news is None
    if live_collection:
        news = collect_scpi_daily_news()
        news = enrich_news_with_extracts(news)
    if use_llm is None:
        use_llm = live_collection

    date_fr = datetime.now().strftime("%d/%m/%Y")
    llm_synthesis = generate_llm_synthesis(news, lookback) if use_llm else None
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

