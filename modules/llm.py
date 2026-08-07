#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Client OpenAI partage par toutes les syntheses redigees (daily SCPI, macro hebdo, SCPI hebdo).

Deux API OpenAI sont supportees de facon transparente pour l'appelant :

- **Chat Completions** (`/v1/chat/completions`) pour les modeles standards ;
- **Responses** (`/v1/responses`) pour les modeles `*-search-preview`, qui
  disposent de la recherche web integree (outil `web_search_preview`).

Le modele est choisi via la variable d'environnement `OPENAI_MODEL`
(defaut : `DEFAULT_MODEL`). En cas d'echec, un repli automatique tente
`FALLBACK_MODEL`. `chat_completion()` retourne toujours `None` plutot que de
lever une exception : chaque appelant possede son propre rendu de repli
deterministe, de sorte qu'une panne LLM ne casse jamais la newsletter.
"""

from __future__ import annotations

import os
import re
import sys
from html import escape

import requests

OPENAI_CHAT_URL = "https://api.openai.com/v1/chat/completions"
OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"

DEFAULT_MODEL = "gpt-4.5-preview"
FALLBACK_MODEL = "gpt-4o"

# Modeles qui utilisent l'API Responses (web search integre)
RESPONSES_API_MODELS = {"gpt-4o-mini-search-preview", "gpt-4o-search-preview"}


def log(message: str) -> None:
    print(message, file=sys.stderr)


def _call_responses_model(api_key: str, model: str, system_prompt: str, user_prompt: str, max_tokens: int) -> str | None:
    """Appel via API Responses (modeles search-preview avec web_search_preview tool)."""
    response = requests.post(
        OPENAI_RESPONSES_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "instructions": system_prompt,
            "input": user_prompt,
            "max_output_tokens": max_tokens,
            "tools": [{"type": "web_search_preview"}],
        },
        timeout=120,
    )
    response.raise_for_status()
    data = response.json()
    for item in data.get("output", []):
        if item.get("type") == "message":
            for content_block in item.get("content", []):
                if content_block.get("type") == "output_text":
                    text = content_block.get("text", "").strip()
                    return text or None
    output_types = [i.get("type") for i in data.get("output", [])]
    raise ValueError(f"Responses API: aucun bloc message dans la reponse (types: {output_types})")


def _call_chat_model(api_key: str, model: str, system_prompt: str, user_prompt: str, max_tokens: int) -> str | None:
    """Appel via API Chat Completions (modeles standard)."""
    response = requests.post(
        OPENAI_CHAT_URL,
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


def _call_model(api_key: str, model: str, system_prompt: str, user_prompt: str, max_tokens: int) -> str | None:
    if model in RESPONSES_API_MODELS:
        return _call_responses_model(api_key, model, system_prompt, user_prompt, max_tokens)
    return _call_chat_model(api_key, model, system_prompt, user_prompt, max_tokens)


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
