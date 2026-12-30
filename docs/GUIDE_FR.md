# Gaston Agentic — Installation & utilisation

Une seule conversation pour piloter vos travaux de développement.

## Deux sessions IA

- **Engineering Lead** — Analyse, planifie, délègue, examine le code, pilote les tests et réalise les petites corrections.
- **Builder** — Implémente les changements importants. Le Lead vérifie les résultats de manière indépendante.

## Installation unique

Git et Python 3.10+ requis. Installez Gaston une fois par ordinateur, hors de vos projets.

Dans un terminal (PowerShell sous Windows) :

```sh
mkdir ~/tools
cd ~/tools
git clone https://github.com/GAUSST/gaston-agentic.git
cd gaston-agentic
```

**Linux / macOS**

```bash
python3 .agentic/central_install.py
```

**Windows — PowerShell**

```powershell
py -3 .agentic/central_install.py
```

Ouvrez un nouveau terminal, placez-vous à la racine du projet :

```sh
dev init
```

Dans un terminal interactif, `dev init` ouvre directement l’assistant complet de configuration (fournisseurs, rôles IA, modèles, outils et vérifications). Aucun argument `--setup` n’est nécessaire. Il examine d’abord le projet et la machine, puis affiche un seul plan : applications trouvées, assistants, modèles, base de données, outils de test et téléchargements prévus. Sans Claude Code ni Codex sur la machine, il demande d’abord pour lequel vous avez un compte, propose son installateur officiel et ouvre sa connexion ; un seul suffit. Les flèches haut et bas déplacent le curseur et Entrée choisit : la première option accepte tout le plan, « Modifier un réglage » ouvre la liste de ses lignes, Échap revient en arrière et « Annuler » quitte sans rien enregistrer. Dans les listes à cocher, Espace active ou désactive une ligne. Un terminal qui ne sait pas déplacer son curseur (`TERM=dumb`) garde les réponses à taper. Les paquets système, le réglage d’Ubuntu et la validation des hooks dans Codex sont demandés à part, au début. Le reste se fait sans question ; le détail des commandes va dans `.gaston/local/setup.log`. Contexte du projet dans `.gaston/`.

Si un outil de test ne peut pas être installé, l’assistant en donne la cause et Gaston s’ouvre quand même. Les vérifications qui en dépendent restent bloquées, jamais validées. Les suppléments (base de développement, pgAdmin ou MySQL Workbench, contrôles d’accessibilité) sont désactivés sauf si vous les ajoutez.

Un projet peut aussi commencer par un dossier vide. L’assistant n’installe alors aucun outil de test et le dit. Dès que le Lead ou le Builder ajoute une application web, mobile ou une base de données, Gaston installe les outils correspondants en arrière-plan, et le Lead vous annonce le résultat ou la cause d’un échec. Les vérifications navigateur attendent la fin de l’installation. Le prochain `dev` ouvre le navigateur du Lead et propose un nouvel essai après un échec. Pour décider vous-même à chaque fois, désactivez « pour les futures applications » dans la ligne « Outils de test » du plan.

Serena (navigation sémantique dans le code) est requis pour terminer une nouvelle configuration interactive. Gaston réutilise une installation compatible ou prévoit dans le plan une installation privée dans `.gaston/local/serena-venv`. En cas d’échec, la configuration reste incomplète ; relancez `dev init` pour reprendre. Si Serena devient indisponible plus tard sur un projet déjà configuré, l’incident est diagnostiqué et le travail continue avec les outils natifs, sans bloquer le Builder.

## Commencer à développer

```sh
dev
```

Décrivez une fonctionnalité, un bug, une capture, un test ou une règle au Lead. Aucune conversation séparée avec le Builder n’est nécessaire.

Le Builder travaille sur une tâche délimitée pendant que le Lead reste disponible pour les inspections et les tests indépendants.

## Cycle de développement

1. **Comprendre** — Analyser les besoins et l’architecture existante.
2. **Planifier** — Définir le périmètre et les critères d’acceptation.
3. **Déléguer** — Confier une tâche délimitée au Builder. Jusqu’à trois Builders peuvent travailler en même temps, chacun dans une application différente.
4. **Développer** — Implémenter les changements et corrections.
5. **Examiner** — Contrôler le code et la documentation.
6. **Valider** — Exécuter les tests pertinents.
7. **Corriger** — Renvoyer les défauts au Builder, puis retester.
8. **Rendre compte** — Résumer changements, preuves et blocages.

Répéter jusqu’à satisfaction des critères ou décision du développeur. Un test indisponible n’est pas un test réussi.

## Gérer

| Commande | Utilisation |
| --- | --- |
| `dev sessions` | Consulter les sessions, fournisseurs et activités récentes. |
| `dev models` | Modifier les modèles et le raisonnement. |
| `dev init` | Reprendre ou modifier la configuration du projet. |
| `dev uninstall` | Retirer Gaston du projet après confirmation ; conserver ou effacer son contexte. Le code applicatif est préservé. Sous Linux, avec le dernier projet, Gaston propose aussi de retirer son autorisation pour les vérifications isolées. |

## Mise à jour

Fermez les sessions Gaston actives avant la mise à jour.

```sh
dev update
```

Mise à jour signée sur confirmation ; contexte conservé. Si une nouveauté demande votre réponse, `dev update` la nomme et le prochain `dev` vous la pose une seule fois ; `dev init` permet d’y revenir. Pour revenir à la version précédente si elle est disponible :

```sh
dev update --rollback
```

## Continuité du projet

Conservez vos décisions et votre architecture dans les documents du projet. Demandez au Lead d’enregistrer les sources approuvées.

`.gaston/local/PROJECT_CONTEXT.md` : index généré automatiquement. Ne le modifiez pas manuellement. Les documents approuvés restent la référence.

## Outils de vérification

Backend : Maven/Gradle et tests du projet. Base : PostgreSQL ou MySQL isolé. API : requêtes HTTP réelles. Web : Playwright. Mobile : Maestro et tests du projet. Autres langages (Go, Rust, .NET, Ruby, Kotlin Android…) : la commande de test du projet, trouvée automatiquement quand le projet la montre.

Gaston compare chaque test avec une exécution d’avant le travail : un test qui échouait déjà est signalé sans bloquer, une nouvelle erreur doit être corrigée, et un test qui ne s’exécute plus doit être rétabli ou expliqué. Si une vérification n’est pas possible, le Lead vous demande si vous acceptez le travail sans elle ; le résumé continue de la nommer. Voir [les détails](BACKEND_VERIFICATION.md#tests-before-and-after-the-work).

Le travail n’est accepté que si rien ne reste ouvert sans décision. Les risques signalés par le Builder, le code inachevé, les tests ignorés, les règles désactivées et les sections « limites connues » sont d’abord terminés ; le Lead vous nomme ce qui doit vraiment rester ouvert, avec la raison. Chaque exigence renvoie à un test réussi qui montre le changement, et chaque correction laisse une vérification. Les vérifications propres au projet (lint, types, tests unitaires, build) doivent réussir ; les problèmes déjà présents sont signalés sans être attribués au nouveau travail. Des règles assouplies, des tests qui vérifient moins ou un nouveau projet sans règles de lint ni de types restent des points ouverts. Pour les sites Vite ou statiques, et ceux que leur configuration Playwright démarre avec `webServer`, si des écrans changent, Gaston utilise aussi l’application comme une personne : il ouvre les pages, clique, saisit des valeurs inhabituelles, revient en arrière et recharge. Il trouve des problèmes, mais ne prouve pas leur absence. Aucune modification n’est envoyée, sauf si Gaston gère le backend ou si `gaston-web-e2e.json` contient `"disposable_data": true`. Le résultat nomme les vérifications exécutées en partie ou pas du tout. Ces règles valent pour le travail commencé après la mise à jour. Gaston n’écrit plus de fichiers de rapport : ses anciens `SUMMARY.md` et enregistrements de navigateur sont supprimés au prochain `dev`, jamais vos documents.

Les vérifications backend, API et navigateur liées aux tâches s’exécutent isolées, sous Linux (WSL 2 compris) et macOS. Sous macOS, celles qui utilisent Docker exigent Linux, et un service lancé par un autre programme pendant la vérification n’est pas bloqué : Gaston arrête la vérification s’il la voit s’y connecter, mais une connexion très brève peut lui échapper. Sur Windows natif, elles ne sont pas isolées : le Lead demande votre accord avant de les lancer directement sur votre ordinateur. Elles peuvent alors joindre Internet et vos services locaux, par exemple une base de données ; utilisez uniquement des données de test. Le résultat porte toujours la mention « non isolé ». Sans votre accord, elles restent bloquées. Ubuntu 24.04 demande d’abord [une autorisation](GUIDE.md#allow-the-checks-on-ubuntu-2404) réservée à Gaston, qui laisse la protection d’Ubuntu active. `dev init` teste votre machine, affiche le résultat et propose cette autorisation si nécessaire ; rien ne change sans votre accord.

## Principes d’ingénierie

- Code simple, efficace et maintenable ; respecter le périmètre.
- Aucune donnée inventée ni hypothèse métier silencieuse.
- Vérifier le comportement réel ; distinguer succès, échecs et blocages.
- Protéger les données, secrets et opérations financières.
- Autorisation requise pour les actions sensibles ou destructrices.

**Objectif :** Le Builder implémente ; le Lead coordonne, remet en question et valide de manière indépendante.
