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
DEFAULT_MODEL = "gpt-5"
FALLBACK_MODEL = "gpt-4o"


def log(message: str) -> None:
    print(message, file=sys.stderr)


def _call_model(api_key: str, model: str, system_prompt: str, user_prompt: str, max_tokens: int) -> str | None:
    response = requests.post(
        OPENAI_API_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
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


def chat_completion(system_prompt: str, user_prompt: str, max_tokens: int = 1800) -> str | None:
    """Retourne le texte genere, ou None si cle absente / erreur (le repli est gere par l'appelant)."""
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        log("OPENAI_API_KEY absent — synthese LLM desactivee")
        return None

    model = os.getenv("OPENAI_MODEL", DEFAULT_MODEL)
    log(f"LLM: appel {model} (max_tokens={max_tokens})")
    try:
        result = _call_model(api_key, model, system_prompt, user_prompt, max_tokens)
        log(f"LLM: succes {model} ({len(result or '')} car.)")
        return result
    except Exception as exc:
        log(f"LLM: echec {model} — {exc}")
        if model == FALLBACK_MODEL:
            return None
        log(f"LLM: fallback vers {FALLBACK_MODEL}")
        try:
            result = _call_model(api_key, FALLBACK_MODEL, system_prompt, user_prompt, max_tokens)
            log(f"LLM: succes fallback {FALLBACK_MODEL} ({len(result or '')} car.)")
            return result
        except Exception as exc2:
            log(f"LLM: echec fallback {FALLBACK_MODEL} — {exc2}")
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
