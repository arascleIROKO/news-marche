#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Synthese macro hebdomadaire redigee par LLM pour la newsletter complete.

Construite exclusivement a partir des donnees chiffrees collectees par les
modules marches financiers et taux, plus les titres SCPI de la semaine.
Sans cle OPENAI_API_KEY, la section est simplement omise.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from modules.email_builder import FONT, dark_header
from modules.llm import chat_completion, synthesis_text_to_html

AURA_COLOR = "#071429"

MACRO_SYSTEM_PROMPT = """Tu es stratégiste macro senior dans une société de gestion française.
Tu rédiges chaque semaine la synthèse macro d'une newsletter destinée à des professionnels de l'épargne immobilière (SCPI).

Règles impératives :
- Tu t'appuies EXCLUSIVEMENT sur les données chiffrées et titres fournis. Tu n'inventes jamais un chiffre, un événement ou une décision de banque centrale qui n'y figure pas.
- Quand tu cites un taux ou une variation, tu reprends exactement la valeur fournie (mêmes décimales, variations en points de base). Un indicateur absent des données n'est pas mentionné.
- Tu relies les points entre eux : actions, taux directeurs, taux courts (Euribor, €STR), taux longs (OAT), devises, volatilité (VIX), pétrole — et ce que cela implique pour l'immobilier et les SCPI (coût du financement, attractivité relative des rendements, collecte).
- Tu écris en français professionnel, fluide, lisible par un non-spécialiste des marchés.
- Vise 300 à 500 mots.

Format de sortie (texte brut) :
- Sous-titres de section sur une ligne seule, préfixés par "### " (2 à 4 sections, par exemple : vue d'ensemble, taux et financement, implications pour l'immobilier).
- Paragraphes séparés par une ligne vide."""


def _format_markets_lines(markets_data: list[dict[str, Any]]) -> list[str]:
    lines = []
    for item in markets_data or []:
        lines.append(
            f"- {item['label']} : {item['value']:.2f} "
            f"(variation séance {item['variation_pct']:+.2f}%, "
            f"variation semaine {item.get('weekly_variation_pct', item['variation_pct']):+.2f}%)"
        )
    return lines


def _format_taux_lines(taux_data: list[dict[str, Any]]) -> list[str]:
    """Seules les valeurs verifiees sont transmises au modele, avec leur date et leur source."""
    from modules.marche_taux import format_change, format_value, verified

    lines = []
    for item in verified(taux_data):
        date = f" au {item['as_of']:%d/%m/%Y}" if item.get("as_of") else ""
        lines.append(f"- {item['label']} : {format_value(item)}{date} (variation 7 jours : {format_change(item)})")
    return lines


def _format_scpi_lines(scpi_news: list[dict[str, Any]]) -> list[str]:
    lines = []
    for item in (scpi_news or [])[:10]:
        lines.append(f"- [{item['category_label']}] {item['source']} : {item['title']}")
    return lines


def generate_macro_synthesis_text(
    markets_data: list[dict[str, Any]],
    taux_data: list[dict[str, Any]],
    scpi_news: list[dict[str, Any]],
) -> str | None:
    if not markets_data and not taux_data:
        return None

    date_fr = datetime.now().strftime("%d/%m/%Y")
    corpus_parts = [f"Date : {date_fr}.", ""]
    market_lines = _format_markets_lines(markets_data)
    if market_lines:
        corpus_parts.append("Indices et marchés (niveaux et variations) :")
        corpus_parts.extend(market_lines)
        corpus_parts.append("")
    taux_lines = _format_taux_lines(taux_data)
    if taux_lines:
        corpus_parts.append("Taux et devises (niveaux et variations 7 jours) :")
        corpus_parts.extend(taux_lines)
        corpus_parts.append("")
    scpi_lines = _format_scpi_lines(scpi_news)
    if scpi_lines:
        corpus_parts.append("Titres SCPI récents (contexte) :")
        corpus_parts.extend(scpi_lines)

    return chat_completion(
        MACRO_SYSTEM_PROMPT,
        "Voici les données de la semaine. Rédige la synthèse macro de la newsletter.\n\n"
        + "\n".join(corpus_parts),
        max_tokens=1200,
    )


def generate_macro_synthesis_html(
    markets_data: list[dict[str, Any]],
    taux_data: list[dict[str, Any]],
    scpi_news: list[dict[str, Any]],
) -> str:
    """Retourne la section HTML de synthese macro, ou une chaine vide sans LLM."""
    text = generate_macro_synthesis_text(markets_data, taux_data, scpi_news)
    if not text:
        return ""

    body = synthesis_text_to_html(text, FONT, AURA_COLOR)
    return f"""
    <div style="font-family:{FONT};">
        {dark_header("Synthèse macro de la semaine")}
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;border:1px solid #eeeeee;">
            <tr><td style="padding:16px 18px;">{body}</td></tr>
        </table>
    </div>
    """
