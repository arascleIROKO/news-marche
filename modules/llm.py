#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Appel OpenAI partage par les syntheses redigees (daily SCPI, macro hebdo)."""

from __future__ import annotations

import os
import re
import sys
from html import escape

import requests

OPENAI_API_URL = "https://api.openai.com/v1/chat/completions"
DEFAULT_MODEL = "gpt-4o-mini"


def log(message: str) -> None:
    print(message, file=sys.stderr)


def chat_completion(system_prompt: str, user_prompt: str, max_tokens: int = 1800) -> str | None:
    """Retourne le texte genere, ou None si cle absente / erreur (le repli est gere par l'appelant)."""
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return None

    try:
        response = requests.post(
            OPENAI_API_URL,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": os.getenv("OPENAI_MODEL", DEFAULT_MODEL),
                "temperature": 0.3,
                "max_tokens": max_tokens,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
            timeout=120,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"].strip()
        return content or None
    except Exception as exc:
        log(f"Erreur appel LLM: {exc}")
        return None


def synthesis_text_to_html(text: str, font: str, title_color: str) -> str:
    """Convertit la sortie LLM (paragraphes + '### ' pour les sous-titres) en HTML email."""
    blocks_html = []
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
            blocks_html.append(
                f'<h3 style="font-family:{font};font-size:15px;color:{title_color};'
                f'margin:18px 0 6px 0;">{escape(title)}</h3>'
            )
        else:
            if skip_section:
                continue
            block = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", block)
            block = re.sub(r"https?://\S+", "", block)
            content = escape(block.replace("\n", " "))
            blocks_html.append(
                f'<p style="font-family:{font};font-size:14px;line-height:21px;'
                f'color:#333333;margin:0 0 12px 0;">{content}</p>'
            )
    return "".join(blocks_html)
