# Équipe d'agents

> **Projet archivé (décembre 2026).** Il n'est plus maintenu.
>
> Sur une même tâche de taille moyenne (un seul essai de chaque côté), l'équipe a mis 19 minutes et environ 189 000 tokens, contre 2 min 30 et 85 000 tokens pour un agent Claude Code seul, qui a en plus obtenu un résultat mieux noté à l'aveugle. Les outils officiels proposent désormais la délégation à des sous-agents avec une interface soignée.
>
> Le code reste disponible pour ses idées : bac à sable macOS pour les commandes des agents, publication soumise à validation, agents qui gardent leur mémoire pendant tout un projet.

Une équipe d'agents IA hiérarchique qui construit ou améliore une application, avec un suivi en direct dans le navigateur.

- **Chef général** (Opus) : lance ou reprend un projet avec l'utilisateur.
- **Chef de projet** (Opus) : découpe le travail, délègue, vérifie et rend compte.
- **Exécutants** (Haiku) : réalisent des tâches précises. Ils sont gardés tout le projet et se souviennent de leur travail.
- **Relecteur** (Sonnet) : relit le travail sans avoir vu sa construction.
- **Publication** (Sonnet) : seul agent autorisé à publier sur GitHub (commit, push, pull request), et seulement après l'accord de l'utilisateur.
- **Gemini** (facultatif) : fait une relecture croisée, en lecture seule.

Construit avec le [Claude Agent SDK](https://docs.claude.com/en/docs/agent-sdk/overview) (Python).

## Ce qu'on voit

L'interface web est une PWA servie sur `http://127.0.0.1:8766`. Pour chaque projet, elle montre :

- l'arbre des agents en temps réel, dont la couleur indique l'état ;
- les réflexions et le rapport de chaque agent ;
- la chronologie des délégations et la consommation de tokens ;
- les boutons **Pause**, **Stop** et **Valider** ;
- un champ pour écrire au chef ou à un agent précis, puis pour relancer le projet ;
- « Voir la bêta » : l'application du projet est lancée et ouverte dans un nouvel onglet.

## Sécurité

- **Les agents n'ont pas de terminal.** Les commandes du projet (installation, tests, lancement) passent par des outils internes et s'exécutent dans un bac à sable macOS (`sandbox-exec`) :
  - écriture seulement dans le dossier du projet ;
  - pas de lecture du dossier personnel ;
  - réseau coupé, sauf vers la machine elle-même (localhost) ;
  - délai maximal, puis tout le groupe de processus est arrêté.
- Un agent ne peut écrire que dans `projets/<nom>/code/`.
- Pour reprendre un projet existant, l'équipe travaille **sur une copie**, jamais sur l'original. Les secrets probables sont laissés de côté.
- La publication passe par une liste blanche de commandes `git` et `gh` : jamais de force, de suppression ni de fusion.
- Le serveur n'écoute que sur la machine elle-même, et ses requêtes POST sont protégées contre les autres pages web.

## Prérequis

- **macOS**, car le bac à sable repose sur `sandbox-exec`.
- Python 3 récent (développé avec 3.15).
- [Claude Code](https://docs.claude.com/en/docs/claude-code/overview), connecté à un compte Claude. L'Agent SDK utilise cette connexion.
- Facultatif : `gh` (GitHub CLI) pour la publication ; pour Gemini, un script `~/.claude/bin/agy-delegate` (voir `orchestrateur/gemini.py`).

## Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

## Utilisation

Démarrer le serveur et la PWA :

```bash
.venv/bin/python -m serveur
```

Ouvrir ensuite http://127.0.0.1:8766.

En ligne de commande :

```bash
.venv/bin/python -m orchestrateur.cli essai <projet> "<objectif>"
.venv/bin/python -m orchestrateur.cli conso <projet>
```

## Réglages

Tous les chiffres sont dans `config/regles.yaml` : modèles, budgets de tokens par agent, nombre d'agents en parallèle, escalade après deux échecs, délais et compte GitHub de publication. Le prompt de chaque rôle est dans `roles/<rôle>.md`.

## Organisation

```
config/regles.yaml   réglages
roles/               un prompt système par rôle
orchestrateur/       agents, journal, budgets, bac à sable, publication, ligne de commande
serveur/             FastAPI + flux SSE (contrat : serveur/API.md)
pwa/                 interface web
projets/<nom>/       code de travail, rapports, journal events.jsonl (non publié)
tests/
```
