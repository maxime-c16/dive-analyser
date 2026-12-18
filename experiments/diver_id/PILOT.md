# Pilote Mes clips probables

> Pilote retiré le 18/12/2026 : le classement automatique DiverID le remplace. L’application, le backend et le worker Mac n’exposent plus cette liste. Ce document reste comme trace de l’expérience.

Dans **Détails des plongeons**, **Mes clips probables** ouvre la liste privée et permet de regarder chaque aperçu. **Passer** avance dans la liste sans changer le clip. **Confirmer et compléter** reprend l’attribution normale et ouvre le clip dans l’éditeur de détails. La publication passe ensuite par le contrôle habituel.

Le pilote s’active uniquement pour le compte dont le fichier de suggestions existe et qui possède toujours le profil plongeur ciblé. Le backend recoupe chaque suggestion avec les droits de gestion de la vidéo, l’état en attente, l’ETag de l’enregistrement, la révision de coupe, la fenêtre et le point de détection. La confirmation refait ces vérifications sous les mêmes verrous que l’attribution courante. Une suggestion périmée retourne un conflit ou disparaît de la liste. Une liste chargée compte au plus 200 candidats et se parcourt par pages de 12.

## Produire une liste à la demande

1. Exporter les labels historiques avec [self_export.sql](self_export.sql) en lecture seule. Constituer un historique avec exemples personnels et témoins sur au moins trois séances. Exporter la file avec [pilot_queue_export.sql](pilot_queue_export.sql). Pour poursuivre le parcours, reprendre après le dernier ID du lot précédent.
2. Suivre la [recette d’extraction](SELF.md#reproduction) pour produire les caractéristiques historiques et les caractéristiques de la file. Les aperçus existants sont sous `session-clip-previews/<id%256 en hexadécimal>/<id>-<début en ms>-<fin en ms>-v2.mp4` dans le cache. Pour un aperçu, les 3,4 s sont prises à partir de `hit - t - 3.0`, avec `t` le début de l’aperçu en secondes dans l’enregistrement source. Traiter les aperçus entiers et la variante `--zoom`. Les tâches de décodage et d’inférence tournent sur un poste opérateur, hors service web.
3. Exécuter [build_personal_snapshot.py](build_personal_snapshot.py) avec l’historique, la file, les deux paires de caractéristiques, l’ID du compte, l’ID de son profil plongeur et le chemin de sortie privé. Le script fixe le seuil à partir de prédictions historiques hors séance et arrête le lot si le seuil de précision visé ne peut être calibré. L’instantané contient les références de clips proposées, classées, et expire après sept jours.

```sh
python3 experiments/diver_id/build_personal_snapshot.py \
  --history /repertoire-prive/history.csv --queue /repertoire-prive/queue.csv \
  --history-features /repertoire-prive/history_full.jsonl /repertoire-prive/history_zoom.jsonl \
  --queue-features /repertoire-prive/queue_full.jsonl /repertoire-prive/queue_zoom.jsonl \
  --owner-user-id "$pilot_owner_id" --diver-id "$pilot_diver_id" \
  --output /repertoire-prive/pilot-snapshot.json
```

## Lot de validation du 4 décembre 2026

Le modèle reprenait les trois dates historiques du [test personnel](SELF.md). Il a traité 180 aperçus pris dans la file réelle, dont 100 donnaient une trajectoire utilisable. Au seuil historique de 0,920, 11 candidats ressortent. Une lecture finale de la base et des chemins d’aperçu a confirmé que les 11 étaient encore non attribués, visibles pour le compte pilote et associés à un aperçu disponible. L’identité de ces candidats attend la confirmation humaine.

## Activer le lot

Déployer frontend et backend par le [flux du dépôt](../../docs/REPO_WORKFLOW.md). Aucune migration et aucun déploiement Mac supplémentaires. Poser l’instantané en dehors du dépôt, sous `triage-pilot/<id du compte>.json` dans le cache média du backend, avec lecture pour l’utilisateur du backend uniquement. Utiliser un fichier temporaire privé et un renommage atomique dans ce répertoire déjà protégé. L’interface apparaît uniquement lorsque le lot contient un aperçu encore disponible pour ce compte et ce filtre de séance.

Le frontend, la liste et la confirmation font partie du pilote. Le calcul du lot s’exécute à la demande. Retirer le fichier d’instantané pour arrêter le pilote. Conserver les vidéos, les identifiants et les descripteurs du profil hors du dépôt.

## Alimenter le lot depuis le Mac serveur

Le worker utilise le rendu d’aperçu déjà déclenché par la détection. Il collecte les couleurs dans la fenêtre autour de l’entrée. Quand huit aperçus exploitables sont disponibles sur le même enregistrement, il recalcule la référence claire et le profil relatif à cette caméra. Les résultats passent par l’API du worker et sont stockés en PostgreSQL avant acquittement. La liste les parcourt par pages de 12 après le lot manuel. Quand un aperçu est évincé du cache, le tri lit la fenêtre correspondante dans l’enregistrement autorisé. Ils apparaissent à la suite des suggestions du lot initial. Le Mac conserve une fenêtre bornée de caractéristiques de calcul et une file locale bornée de suggestions non acquittées en SQLite (`MAX_UNSENT = 200`). Si cette file atteint sa limite pendant une panne du backend, le worker diffère les nouveaux aperçus personnels (les candidats restent non rendus côté serveur et donc reprenables) jusqu’à la reprise de la livraison. Les médias temporaires suivent le nettoyage habituel des aperçus.

L’[export de profil](train_mac_profile.py) utilise les mêmes caractéristiques et le même seuil que la [génération du lot](build_personal_snapshot.py). Sur le Mac serveur, sous le compte du worker, installer avec des permissions privées les deux fichiers suivants dans `~/.diveanalyzer/personal-clip/`.

- `person.onnx`, export ONNX de YOLO11s pour entrée 640 × 640, opset 17, sans NMS intégré. Le worker applique le filtre de classe et le NMS avec OpenCV.
- `profile.json`, sortie de l’export avec l’historique annoté de l’utilisateur, liée explicitement à `owner_user_id` et `diver_id` (le backend rejette en `409` toute livraison dont le couple ne correspond pas à `automation.json`). Le poids officiel et le profil personnalisé restent hors Git.

Appliquer la migration additive [add_personal_clip_suggestions.sql](../../backend/migrations/add_personal_clip_suggestions.sql) avant la fusion de la PR d’automatisation. Déployer frontend et backend, puis Mac avec `ci/ship.sh server --dry-run` et `ci/ship.sh mac --dry-run` avant leurs commandes effectives. Une fois les deux versions vérifiées, ajouter à la racine du lot privé côté backend `automation.json`, contenant `agent_id`, `owner_user_id`, `diver_id` et `start_after_id` (dernier candidat connu au moment de l’activation). Ce fichier autorise un worker déclaré pour un seul profil. Le seuil d’activation laisse la file historique au lot manuel. Pour arrêter la génération automatique, désactiver ce fichier, puis retirer le profil du worker si nécessaire.
