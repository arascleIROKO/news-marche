#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Section SCPI hebdomadaire redigee pour la newsletter complete."""

from __future__ import annotations

from datetime import datetime
from html import escape
from typing import Any

from modules.email_builder import FONT, highlight_box
from modules.llm import chat_completion, synthesis_text_to_html
from modules.news_scpi import (
    AURA_COLOR,
    SCPI_CATEGORIES,
    _build_news_rows,
    _group_by_category,
    collect_scpi_news,
)
from modules.scpi_daily import _resolve_article_url

WEEKLY_LOOKBACK_HOURS = 168
WEEKLY_MAX_ITEMS_PER_CATEGORY = 8

WEEKLY_SCPI_SYSTEM_PROMPT = """Tu es analyste senior du marche des SCPI en France.
Tu rediges la section SCPI d'une newsletter hebdomadaire destinee a des professionnels de l'epargne immobiliere.

Regles imperatives :
- Tu t'appuies exclusivement sur les titres, sources et dates fournis.
- Tu n'inventes aucun chiffre, evenement, tendance ou nom qui n'est pas dans les sources.
- Tu cites les sources dans le texte avec leur numero, par exemple [1] ou [2]. Les liens complets sont listes sous la synthese.
- Tu ne recopies jamais les URL dans l'article et tu n'ajoutes pas de section "sources" ou "liens" : la newsletter ajoute deja le tableau de sources apres ton texte.
- Tu ecris comme un article de newsletter, pas comme une liste de puces.
- Tu expliques ce que l'actualite suggere pour le marche SCPI : collecte, prix de parts, liquidite, rendement, acquisitions, reglementation, concurrence et strategies des societes de gestion.
- Vise 500 a 800 mots si la matiere le permet. Si la semaine est pauvre, dis-le clairement.

Format de sortie :
- Sous-titres de section sur une ligne seule, prefixes par "### " (3 a 5 sections).
- Commence par "### Lecture de marche".
- Termine par "### Points de vigilance".
- Paragraphes separes par une ligne vide."""


def collect_weekly_scpi_news() -> list[dict[str, Any]]:
    """Collecte les actualites SCPI sur 168h et resout l'URL editeur des 30 premiers articles."""
    news = collect_scpi_news(
        lookback_hours=WEEKLY_LOOKBACK_HOURS,
        max_items_per_category=WEEKLY_MAX_ITEMS_PER_CATEGORY,
    )
    for item in news[:30]:
        resolved = _resolve_article_url(item["link"])
        if resolved:
            item["link"] = resolved
    return news


def _format_date(value: Any) -> str:
    if not value:
        return "Date non precisee"
    return value.astimezone().strftime("%d/%m/%Y %H:%M")


def _build_corpus(news: list[dict[str, Any]]) -> str:
    date_fr = datetime.now().strftime("%d/%m/%Y")
    lines = [f"Date : {date_fr}. Fenetre de veille : {WEEKLY_LOOKBACK_HOURS} heures.", ""]
    for index, item in enumerate(news, start=1):
        lines.append(f"--- Source [{index}] ---")
        lines.append(f"Rubrique : {item['category_label']}")
        lines.append(f"Titre : {item['title']}")
        lines.append(f"Source : {item['source']}")
        lines.append(f"Lien : {item['link']}")
        lines.append(f"Publie : {_format_date(item['published_at'])}")
        lines.append("")
    return "\n".join(lines)


def generate_weekly_scpi_synthesis(news: list[dict[str, Any]]) -> str | None:
    """Demande au LLM la synthese editoriale hebdomadaire ; retourne None si aucune actualite (repli gere par l'appelant)."""
    if not news:
        return None
    return chat_completion(
        WEEKLY_SCPI_SYSTEM_PROMPT,
        "Voici les actualites SCPI de la semaine. Redige la synthese editoriale hebdomadaire, "
        "en citant les sources par numero.\n\n"
        + _build_corpus(news),
        max_tokens=2200,
    )


def _build_watchlist_html(grouped: dict[str, list[dict[str, Any]]]) -> str:
    items_html = ""
    for category in SCPI_CATEGORIES:
        count = len(grouped.get(category["label"], []))
        status = f"{count} news detectee(s)" if count else "aucune news 168h detectee"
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
            <th align="right" bgcolor="#f9f9f9" style="background-color:#f9f9f9;font-family:{FONT};padding:8px 9px;border-bottom:1px solid #dddddd;">Signal 168h</th>
        </tr>
        {items_html}
    </table>
    """


def _fallback_synthesis(news: list[dict[str, Any]]) -> str:
    grouped = _group_by_category(news)
    active = [(label, items) for label, items in grouped.items() if items]
    if not active:
        return highlight_box(
            "A retenir",
            "Aucune actualite SCPI publiee dans les dernieres 168h n'a ete detectee dans les flux suivis.",
        )

    active_labels = [label for label, _ in active[:3]]
    bullets = []
    for label, items in active:
        first = items[0]
        bullets.append(f"{label} : {first['source']} - {first['title']}")
    bullet_html = "".join(f"<li style=\"margin-bottom:6px;\">{escape(item)}</li>" for item in bullets[:6])
    return highlight_box(
        "A retenir",
        f"""
        {len(news)} actualite(s) SCPI publiee(s) dans les dernieres 168h ont ete detectee(s).
        Les signaux les plus visibles concernent : {escape(", ".join(active_labels))}.
        <ul style="font-family:{FONT};font-size:13px;line-height:18px;color:#333333;margin:10px 0 0 18px;padding:0;">
            {bullet_html}
        </ul>
        """,
    )


def generate_weekly_scpi_html(news: list[dict[str, Any]] | None = None, transactions_html: str = "") -> str:
    """Genere le bloc HTML "Synthese hebdomadaire SCPI" : synthese LLM (ou repli), liste d'articles et watchlist par rubrique."""
    if news is None:
        news = collect_weekly_scpi_news()

    date_fr = datetime.now().strftime("%d/%m/%Y")
    grouped = _group_by_category(news)
    news_rows = _build_news_rows(grouped)
    watchlist_html = _build_watchlist_html(grouped)

    if not news_rows:
        news_rows = """
        <tr>
            <td style="padding:10px;color:#555555;">
                Aucune actualite SCPI datee des dernieres 168h n'a ete trouvee dans les flux suivis.
            </td>
        </tr>
        """

    llm_synthesis = generate_weekly_scpi_synthesis(news)
    if llm_synthesis:
        synthesis_html = f"""
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;border:1px solid #eeeeee;margin-bottom:20px;">
            <tr><td style="padding:16px 18px;">{synthesis_text_to_html(llm_synthesis, FONT, AURA_COLOR)}</td></tr>
        </table>
        """
    else:
        synthesis_html = _fallback_synthesis(news)

    return f"""
    <div style="font-family:{FONT};">
        <h2 style="font-family:{FONT};color:{AURA_COLOR};font-size:20px;margin:0 0 8px 0;">3. Synthese hebdomadaire SCPI</h2>
        <p style="font-family:{FONT};font-size:13px;color:#555555;margin:0 0 16px 0;">
            Actualites publiques publiees dans les <strong>dernieres 168h</strong>, relevees au <strong>{date_fr}</strong>.
        </p>
        {synthesis_html}
        {transactions_html}
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;font-family:{FONT};font-size:13px;border:1px solid #eeeeee;">
            {news_rows}
        </table>
        {watchlist_html}
    </div>
    """
