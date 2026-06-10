# PLAN_ACTION.md — Automatisation email Marchés / Taux / SCPI

## Objectif

Créer une automatisation propre qui génère un seul email structuré contenant :

1. Synthèse des marchés financiers
2. Marché des taux
3. Synthèse des marchés SCPI

L’objectif est de remplacer plusieurs scripts / scénarios séparés par une architecture plus maintenable.

---

## Architecture cible

```text
Cron GitHub Actions
↓
Script Python principal
↓
Collecte des données :
- marchés financiers
- marché des taux
- news SCPI
↓
Génération d’un email HTML unique
↓
Envoi du HTML à un webhook Make
↓
Make envoie l’email via Gmail
```

---

## Rôle de chaque outil

### Python

Python doit gérer :

* récupération des données ;
* nettoyage des données ;
* génération des blocs HTML ;
* assemblage de l’email final ;
* envoi du payload vers Make.

### Make

Make doit rester simple :

```text
Custom Webhook
↓
Gmail Send Email
```

Make ne doit pas contenir toute la logique métier.

### GitHub Actions

GitHub Actions doit lancer le script automatiquement via un cron.

Exemple :

```text
Tous les lundis matin
ou
Tous les jours ouvrés
```

---

## Structure recommandée

```text
repo/
├── main.py
├── requirements.txt
├── .env.example
├── README.md
├── PLAN_ACTION.md
├── modules/
│   ├── marche_taux.py
│   ├── marches_financiers.py
│   └── news_scpi.py
├── templates/
│   └── email_template.html
└── .github/
    └── workflows/
        └── report.yml
```

---

## Étape 1 — Nettoyer le script marché des taux

Objectif : transformer le script existant pour qu’il ne fasse plus d’envoi Gmail directement.

À faire :

* retirer les identifiants Gmail du code ;
* retirer `smtplib` si possible ;
* supprimer l’envoi direct de mail ;
* faire retourner un bloc HTML propre ;
* conserver la récupération des indicateurs ;
* conserver les graphiques si possible ;
* gérer les erreurs proprement.

Sortie attendue :

```python
html_taux = generate_taux_html()
```

---

## Étape 2 — Créer le module SCPI

Objectif : reprendre le scénario Make actuel de synthèse SCPI, mais le sortir dans un module Python ou dans une fonction dédiée.

Le module doit produire :

```python
html_scpi = generate_scpi_html()
```

Contenu attendu :

* dernières news SCPI ;
* faits importants ;
* impacts potentiels ;
* synthèse courte ;
* sources si disponibles.

---

## Étape 3 — Créer le module marchés financiers

Objectif : ajouter une section macro / marchés financiers.

Le module doit produire :

```python
html_marches = generate_financial_markets_html()
```

Contenu possible :

* CAC 40 ;
* S&P 500 ;
* Nasdaq ;
* Euro Stoxx 50 ;
* VIX ;
* pétrole ;
* EUR/USD ;
* principaux mouvements macro.

---

## Étape 4 — Assembler l’email final

Créer une fonction :

```python
generate_final_email_html(
    html_marches,
    html_taux,
    html_scpi
)
```

Structure obligatoire de l’email :

```text
1. Synthèse des marchés financiers
2. Marché des taux
3. Synthèse des marchés SCPI
```

Contraintes :

* HTML compatible Gmail ;
* design sobre ;
* titres clairs ;
* pas trop long ;
* ton professionnel ;
* pas d’invention de données ;
* afficher un warning si une section échoue.

---

## Étape 5 — Envoyer à Make

Créer une fonction :

```python
send_to_make_webhook(subject, html)
```

Payload envoyé :

```json
{
  "subject": "Synthèse marchés, taux & SCPI - DATE",
  "html": "<html>...</html>",
  "generated_at": "timestamp",
  "status": "success"
}
```

Make récupère :

* `subject` pour l’objet Gmail ;
* `html` pour le corps du mail.

---

## Étape 6 — Créer le workflow GitHub Actions

Créer un fichier :

```text
.github/workflows/report.yml
```

Objectif :

* lancer le script automatiquement ;
* permettre aussi un lancement manuel ;
* utiliser les secrets GitHub.

Secrets nécessaires :

```text
MAKE_WEBHOOK_URL
OPENAI_API_KEY
```

Le cron doit être défini en UTC.

---

## Étape 7 — Sécurité

À respecter absolument :

* aucun mot de passe dans le code ;
* aucun webhook visible dans le repo public ;
* aucun token API dans GitHub ;
* utiliser `.env` en local ;
* utiliser GitHub Secrets en production ;
* ajouter `.env` dans `.gitignore`.

---

## Étape 8 — Gestion des erreurs

Le script ne doit pas planter entièrement si une section échoue.

Exemple :

```text
Si marché des taux échoue :
- l’email est quand même envoyé
- la section affiche : "Données temporairement indisponibles"
- un warning est ajouté au payload
```

Structure recommandée :

```python
warnings = []
```

---

## Étape 9 — Tests minimum

Prévoir des tests simples :

* le script se lance sans erreur ;
* le HTML final contient les 3 titres ;
* le webhook Make reçoit bien le payload ;
* Gmail affiche bien le HTML ;
* aucune variable sensible n’est affichée dans les logs.

---

## Ordre de développement recommandé

1. Créer le repo propre.
2. Ajouter le script taux nettoyé.
3. Faire générer un email HTML localement.
4. Ajouter l’envoi vers webhook Make.
5. Configurer Make avec Webhook + Gmail.
6. Ajouter GitHub Actions.
7. Ajouter module SCPI.
8. Ajouter module marchés financiers.
9. Améliorer le design HTML.
10. Ajouter logs, warnings et tests.

---

## Résultat attendu final

À la fin, on doit avoir :

```text
Un repo GitHub maintenable
+
Un script Python unique
+
Un déclenchement automatique par cron
+
Un webhook Make
+
Un seul email Gmail propre et structuré
```

Email final :

```text
Objet : Synthèse marchés, taux & SCPI - JJ/MM/AAAA

1. Synthèse des marchés financiers
2. Marché des taux
3. Synthèse des marchés SCPI
```
