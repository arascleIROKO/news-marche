# Automatisation email Marches / Taux / SCPI

Ce projet genere deux newsletters HTML :

1. **Newsletter complete** (`main.py`) avec synthese macro hebdomadaire, marches financiers, marche des taux et synthese SCPI hebdomadaire.
2. **Daily SCPI** (`main_scpi_daily.py`) : edition quotidienne dediee au marche SCPI, avec article editorial redige par LLM, sources du jour, chiffres cles, toutes les news 24h par rubrique, radar des societes de gestion ; fenetre elargie a 72h le lundi pour couvrir le week-end.

Chaque script collecte les donnees, assemble le HTML, puis envoie le payload a son webhook Make dedie. Make envoie ensuite l'email via Gmail.

## Installation locale

```bash
python -m venv .venv
pip install -r requirements.txt
copy .env.example .env
```

Renseigner `MAKE_WEBHOOK_URL`, `MAKE_WEBHOOK_URL_SCPI_DAILY` et `OPENAI_API_KEY` dans `.env`.

## Tester sans envoyer

```bash
python main.py --dry-run --output email_preview.html
python main_scpi_daily.py --dry-run --output daily_scpi_preview.html
```

Tester uniquement l'assemblage sans collectes reseau :

```bash
python main.py --dry-run --offline --output email_preview.html
```

## Envoyer a Make

```bash
python main.py
python main_scpi_daily.py
```

## Declenchement automatique

Les scenarios s'enclenchent via GitHub Actions. Pour les activer :

1. Pousser ce repo sur GitHub.
2. Ajouter les secrets du repo GitHub (`Settings > Secrets and variables > Actions`) :
   - `MAKE_WEBHOOK_URL`
   - `MAKE_WEBHOOK_URL_SCPI_DAILY`
   - `OPENAI_API_KEY`
3. Verifier que les workflows sont actifs dans l'onglet `Actions`.

Les plannings actuels sont :

- Newsletter complete : chaque lundi a 06:00 UTC.
- Daily SCPI : du lundi au vendredi a 05:30 UTC.

Les deux workflows peuvent aussi etre lances manuellement avec `workflow_dispatch` dans l'onglet `Actions`.

Payload envoye :

```json
{
  "subject": "Synthese marches, taux & SCPI - JJ/MM/AAAA",
  "html": "<html>...</html>",
  "generated_at": "timestamp UTC",
  "status": "success",
  "warnings": [],
  "newsletter_type": "weekly_markets_scpi"
}
```

## Secrets GitHub Actions

Ajouter ces secrets dans le repo GitHub :

- `MAKE_WEBHOOK_URL`
- `MAKE_WEBHOOK_URL_SCPI_DAILY` (obligatoire pour le Daily SCPI ; aucun fallback vers `MAKE_WEBHOOK_URL`)
- `OPENAI_API_KEY` pour les syntheses editoriales LLM (daily SCPI, macro hebdo, SCPI hebdo)

## Routage Make

Le projet utilise deux chemins separes :

- Newsletter hebdomadaire : `main.py` -> `MAKE_WEBHOOK_URL`, payload `newsletter_type: "weekly_markets_scpi"`.
- Daily SCPI : `main_scpi_daily.py` -> `MAKE_WEBHOOK_URL_SCPI_DAILY`, payload `newsletter_type: "daily_scpi"`.

Le Daily SCPI annule l'envoi si aucune source SCPI n'est collectee, afin d'eviter toute newsletter vide.

## Structure

```text
main.py                  # newsletter complete (marches / taux / SCPI)
main_scpi_daily.py       # newsletter quotidienne Daily SCPI
modules/
  email_builder.py
  marche_taux.py
  marches_financiers.py
  make_webhook.py
  news_scpi.py
  scpi_daily.py
  synthese_macro.py
  weekly_scpi.py
templates/
  email_template.html
.github/workflows/report.yml      # cron newsletter complete
.github/workflows/scpi_daily.yml  # cron Daily SCPI (05:30 UTC, lun-ven)
```
