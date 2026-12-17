# Automatisation email Marches / Taux / SCPI

Ce projet genere deux newsletters HTML :

1. **Newsletter complete** (`main.py`) avec synthese macro hebdomadaire, marches financiers, marche des taux, synthese SCPI hebdomadaire et tableau des transactions SCPI des 30 derniers jours.
2. **Daily SCPI** (`main_scpi_daily.py`) : edition quotidienne dediee au marche SCPI, avec article editorial redige par LLM, sources du jour, chiffres cles, toutes les news 24h par rubrique, radar des societes de gestion ; fenetre elargie a 72h le lundi pour couvrir le week-end.

Chaque script collecte les donnees, assemble le HTML, puis envoie le payload a son webhook Make dedie. Make envoie ensuite l'email via Gmail.

## Architecture

Les deux newsletters partagent le meme flux :

```text
Cron GitHub Actions
  -> main.py / main_scpi_daily.py   (point d'entree, gestion des erreurs par section)
    -> modules de collecte           (Yahoo Finance, API BCE / Fed / Banque d'Angleterre, Google News RSS)
    -> modules de generation HTML    (blocs en tableaux imbriques, compatibles Outlook)
      -> modules/llm.py              (synthese editoriale OpenAI, repli deterministe si indisponible)
    -> modules/email_builder.py      (gabarit final : en-tete Iroko + wrapper MSO)
    -> modules/make_webhook.py       (payload JSON -> webhook Make -> Gmail)
```

Principes structurants :

- **Tolerance aux pannes** : chaque section est generee via `safe_section`, une section
  en echec ajoute un warning au payload sans casser l'email complet.
- **LLM optionnel** : sans `OPENAI_API_KEY` (ou en cas d'erreur), `modules/llm.py`
  retourne `None` et chaque module bascule sur un rendu deterministe.
- **Rendu 100 % tableaux** : tout le HTML repose sur des `<table>` a styles inline
  pour un rendu fiable sur Gmail comme sur Outlook desktop (moteur Word).
- **Aucune invention de donnees** : les prompts LLM imposent de s'appuyer uniquement
  sur les sources collectees et de citer chaque fait.

## Marche des taux : sources et controles

Regle : un chiffre non verifie n'est jamais publie. Il est remplace par la mention
« Non publie cette semaine faute de donnee verifiee ». Aucune memoire locale ni
saisie manuelle ne peut remplacer une valeur.

| Indicateur | Source principale | Controles |
|---|---|---|
| Taux BCE (depot) | API BCE | fraicheur, ecart refinancement - depot = 0,15 |
| Taux Fed | Fed de New York (fourchette cible) | fraicheur, taux effectif dans la fourchette |
| €STR | API BCE | fraicheur, plage, saut anormal |
| SONIA | Banque d'Angleterre | fraicheur, plage, saut anormal |
| OAT 10 ans | CNBC | fraicheur, valeur figee, saut, moyenne mensuelle BCE, recoupement FT Markets |
| Euribor 3M/6M/12M | fixings EMMI (euribor-rates.eu) | fraicheur, valeur figee, saut, moyenne mensuelle BCE, recoupement Boursorama |
| Devises / EUR | cours de reference BCE | fraicheur, saut, recoupement Yahoo Finance |
| VIX, DXY | Yahoo Finance | fraicheur, plage |

Chaque valeur est datee (« au 16/12 ») ; la variation 7 jours est calculee sur
l'historique de la meme source, en points de base pour les taux. Un ecart entre
deux sources bloque la publication ; une 2e source injoignable est seulement
journalisee.

Controle manuel : `python -m modules.marche_taux --check`. Le workflow
`sante_taux.yml` le lance chaque matin de semaine et a chaque modification du
module : en cas d'echec, GitHub previent le proprietaire du repo par email.

## Tableau des transactions SCPI

- **Recherche** : un modele OpenAI avec recherche web (`TRANSACTIONS_SEARCH_MODEL`, defaut `gpt-6.2-sol`)
  trouve les articles et communiques, en plus des flux RSS (Bing News, Pierrepapier, Weelim, Google News).
  Il ne fournit que des liens ; une recherche ciblee complete ensuite les champs manquants de chaque ligne.
- **Sources fiables uniquement** : seules les pages des societes de gestion, des institutions et des titres
  reconnus (`TRUSTED_DOMAINS`, `SGP_DOMAIN_WORDS`) sont lues. Le communique de la societe de gestion prime
  sur la presse, qui prime sur les sites specialises SCPI ; "✓" signale une operation confirmee par la SGP.
- **Controle** : extraction par `TRANSACTIONS_EXTRACT_MODEL` (defaut `gpt-5.4-mini`) ; un nombre, une ville,
  un locataire ou un nom de SCPI absent de la page lue est supprime. "–" : donnee non publiee ; "*" : calculee.
- **Lignes affichees** : au moins trois informations parmi surface, prix, loyer, rendement, locataire, bail.
- **Duree** : environ 10 minutes ; l'hebdo attend donc 07:48 au lieu de 07:58 avant de demarrer.
- **Periode** : operations annoncees sur 30 jours. Celles reprises d'un bulletin trimestriel ne sont
  gardees que si leur date de signature tombe dans la periode.
- **Panne** : si rien n'est lisible, la section affiche "indisponible", jamais "aucune transaction".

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

- Newsletter complete : chaque lundi vers 08:00 (heure de Paris), generation lancee a 07:48.
- Daily SCPI : du lundi au vendredi vers 08:00 (heure de Paris).

Les crons GitHub partent avec plusieurs heures de retard. Chaque workflow est donc reveille toutes
les heures : le premier lancement arrive entre 03:00 et 12:00 attend l'heure d'envoi, pose un
marqueur qui bloque tout second envoi automatique du jour, puis envoie. Un envoi en echec n'est donc
pas retente : le relancer a la main (`workflow_dispatch`). Si aucun n'arrive avant 08:00, le premier suivant
envoie aussitot ; apres 12:00, rien ne part automatiquement ce jour-la.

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
main.py                  # point d'entree newsletter complete (marches / taux / SCPI hebdo)
main_scpi_daily.py       # point d'entree newsletter quotidienne Daily SCPI
modules/
  email_builder.py       # gabarits email (wrappers Gmail/Outlook, en-tete Iroko, helpers HTML)
  llm.py                 # client OpenAI partage (Chat Completions + Responses, repli auto)
  make_webhook.py        # construction du payload et envoi vers le webhook Make
  marche_taux.py         # bloc "Marche des taux" (sources officielles, controles, graphiques)
  marches_financiers.py  # bloc "Marches financiers" (indices via Yahoo Finance)
  news_scpi.py           # collecte SCPI via Google News + helpers de rendu partages
  scpi_daily.py          # bloc Daily SCPI (enrichissement articles + synthese LLM)
  synthese_macro.py      # synthese macro hebdomadaire redigee par LLM
  transactions_scpi.py   # tableau des transactions SCPI (collecte, extraction LLM controlee, dedoublonnage)
  weekly_scpi.py         # bloc "Synthese hebdomadaire SCPI" redige par LLM
tests/
  test_email_generation.py  # newsletter hebdomadaire (offline + payload)
  test_transactions_scpi.py # tableau des transactions (controle des chiffres, dedoublonnage, pannes)
  test_marche_taux.py    # garde-fous des taux (valeur figee, perimee, ecart entre sources)
  test_scpi_daily.py        # Daily SCPI (offline, LLM force, abandon si vide)
.github/workflows/report.yml      # cron newsletter complete (lundi ~08:00 Paris)
.github/workflows/scpi_daily.yml  # cron Daily SCPI (~08:00 Paris, lun-ven)
.github/workflows/sante_taux.yml  # controle quotidien des sources de taux (aucun envoi)
```
