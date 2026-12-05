# API du serveur local (contrat serveur ↔ PWA)

Serveur : `http://127.0.0.1:8766`. La PWA est servie à `/` (fichiers de `pwa/`).

**Toute requête POST** doit porter l'en-tête `X-Equipe: 1` et un corps JSON
(`Content-Type: application/json`). Sans cet en-tête : 403. C'est une protection
contre les pages web qui essaieraient de piloter les agents.

## Lecture

### `GET /api/projets`
```json
[{"nom": "essai2", "etat": "termine", "controle": "marche",
  "tokens": {"entree": 5900, "sortie": 2800}, "dernier": "2026-12-03T17:38:14.145+00:00",
  "en_cours": false, "objectif": "Crée un module…", "rapport": "Les deux fichiers sont créés…"}]
```
- `etat` : statut du dernier événement de l'agent racine (`""` si aucun événement).
- `controle` : `marche` | `pause` | `stop`.
- `en_cours` : un essai lancé par ce serveur tourne encore.
- `objectif` : première tâche de l'agent racine (300 caractères au plus, `""` si aucune).
- `rapport` : début du dernier rapport final de l'agent racine (400 caractères au plus, `""` si aucun).

### `GET /api/projets/{p}/flux` (Server-Sent Events, à lire avec `EventSource`)
- `event: evenement` : `data` = un événement du journal (JSON, voir plus bas). Tout
  l'historique est envoyé d'abord, puis les nouveaux en direct. `id` = position
  dans le fichier (reprise automatique d'`EventSource` par `Last-Event-ID`).
- `event: controle` : `data` = état de contrôle (format de `GET .../controle`),
  envoyé à la connexion puis à chaque changement.

### `GET /api/projets/{p}/controle`
```json
{"etat": "marche",
 "messages": [{"id": "m1", "horodatage": "…", "texte": "…", "lu": false}],
 "validations": [{"id": "v1", "sujet": "Publier sur GitHub Pages", "explication": "Ce qui va se passer si tu valides : …",
                 "demande": "…", "valide": null, "refuse": null}],
 "questions": [{"id": "q1", "question": "Nouveau projet ou reprise ?", "demande": "…", "reponse": null}]}
```
`valide` vaut `null` tant que l’utilisateur n'a pas validé, sinon un horodatage ; `refuse` de même pour un refus (définitif). `explication` : ce qui se passera, en mots simples (écrit par l'orchestrateur, sans IA), affiché avant le détail technique.
Une question dont `reponse` vaut `null` attend l’utilisateur : son prochain message (POST `.../message`) est la réponse.

### `GET /api/projets/{p}/rapports/{fichier}` → texte Markdown (`text/plain`)
`{fichier}` = nom simple, par ex. `executant_1.md` (le champ `rapport` des
événements vaut `rapports/executant_1.md`).

## Actions (POST, en-tête `X-Equipe: 1`)
| Route | Corps | Effet |
|---|---|---|
| `/api/projets` | `{"nom": "demo", "objectif": "…", "suite": false}` | lance un essai (chef général). `"suite": true` : relance d'un projet existant, le chef de projet démarre seul avec son dernier rapport (404 si le projet n'existe pas). 409 si déjà en cours. |
| `/api/projets/{p}/controle` | `{"action": "pause" \| "reprendre" \| "stop"}` | change l'état |
| `/api/projets/{p}/message` | `{"texte": "…"}` | message pour le chef général (ou réponse à sa question) |
| `/api/projets/{p}/valider` | `{"id": "v1"}` | valide une demande en attente |
| `/api/projets/{p}/refuser` | `{"id": "v1"}` | refuse une demande sans arrêter le projet (l'agent reçoit « refusé ») |

Réponse : l'état de contrôle à jour (format de `GET .../controle`), ou `{"ok": true}`.

## Événement du journal
Champs toujours présents : `horodatage` (ISO), `projet`, `agent`, `parent`
(`""` pour l'agent racine), `tache`, `modele` (`opus` | `sonnet` | `haiku`),
`tokens_entree`, `tokens_sortie`, `statut`, `message`.

`statut` ∈ `en_attente`, `actif`, `reflexion`, `termine`, `echec`, `escalade`, `bloque`, `stoppe`.

Champs facultatifs :
- `role` : rôle de l'agent (`chef_projet`, `executant`…).
- `type` : `reflexion` (pensée résumée), `texte` (texte de l'agent), `outil`
  (appel d'outil ; nom dans `outil`), `validation` (demande de validation : `id`,
  `sujet`), `question` (statut `en_attente` : question du chef général dans
  `message` ; statut `actif` : réponse reçue), `pause`.
- `cache_lu`, `rapport` (chemin relatif au projet) : sur les événements de fin
  `termine` / `echec` / `stoppe`.

Un agent apparaît pour la première fois avec un événement `actif`, message
« démarrage » ; son `parent` donne l'arbre. Les tokens d'un agent sont ceux de
son événement de fin (pas une somme des événements intermédiaires, qui valent 0).
Un même agent peut redémarrer (nouvelle tentative ou escalade : `modele` change).
