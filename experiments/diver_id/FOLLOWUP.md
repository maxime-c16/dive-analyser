# DiverID avec suivi du plongeur

## Ce qui a été rejoué

Le premier lot reprend les 111 clips de la comparaison visuelle initiale. Un second lot réserve les rangs 25 à 42 de chaque enregistrement qui en contient assez, soit 61 clips. Les deux lots sont disjoints. Les séquences ont été extraites en lecture seule depuis les clips gardés de l’app. Les labels sont les attributions humaines finales. L’évaluation intra-séance utilise seulement des références situées avant le clip cible sur la chronologie de la vidéo. La galerie interséance contient uniquement des références liées à des comptes actifs, filmées à une date antérieure.

Deux méthodes proposent un sujet en vol. La première assemble des composantes mobiles en imposant une descente continue. La seconde impose aussi une détection de personne par YOLO11s. Des extraits vérifiés sur une petite planche contact montrent que le suivi par mouvement peut accrocher de l’eau, tandis que le détecteur de personnes donne visuellement des recadrages plus plausibles. La réalité terrain du sujet suivi n’est pas annotée image par image. Le détecteur strict fournit un suivi sur 74 des 111 clips du premier lot.

## Premier lot

Sur les 74 clips avec suivi de personne, classer les recadrages par similarité DINOv2 donne 37,8 % de premiers choix corrects. Comparer les images une par une donne 32,4 %, ajuster un classifieur de séance donne 37,8 %, et apprendre la similarité sur les autres séances donne 41,9 %. La rotation seule atteint 59,5 %. Le regroupement des clips mutuellement les plus proches donne 10 bonnes paires sur 15 en DINOv2 et 14 sur 20 par la couleur. Ces paires demandent une vérification.

Les résultats suivants portent sur les 50 clips suivis dont le compte correct figure dans une galerie antérieure. Il s’agit d’un sous-ensemble favorable.

| Méthode | Premier | Dans les trois |
|---|---:|---:|
| Fréquence dans la galerie | 12/50 | 41/50 |
| Prototypes DINOv2 des séances passées | 24/50 | 41/50 |
| Classifieur DINOv2 sur la galerie antérieure | 27/50 | 41/50 |
| Similarité apprise uniquement sur des séances antérieures | 25/50 | 44/50 |
| Similarité apprise sur toutes les autres séances, dates ultérieures incluses | 30/50 | 44/50 |
| Rotation | 32/50 | 41/50 |
| Rotation et complément de liste par le classifieur visuel | 34/50 | 48/50 |

La similarité apprise avec des dates ultérieures est un test de faisabilité rétrospectif. La version entraînée uniquement sur le passé est celle qui correspond à un lancement.

Sur les 429 clips du replay temporel, utiliser une durée de tour par plongeur donne 40,3 % de premiers choix corrects et utiliser les deux plongeurs précédents donne 46,6 %. La rotation actuelle rejouée donne 47,8 %.

## Second lot réservé

YOLO a produit une trajectoire exploitable sur 36 des 61 clips. Les 25 autres sont inclus dans la comparaison de la file. Les références du second lot sont exclues de la galerie et des modèles ajustés. Dans le scénario avec rotation, les confirmations obtenues avant le clip dans la même séance restent disponibles, comme pendant le tri.

| Situation sur les 61 clips | Premier | Dans les trois |
|---|---:|---:|
| Rotation et noms récents rejoués | 31/61 | 53/61 |
| Rotation, complément visuel et noms récents rejoués | 31/61 | 53/61 |
| Aucune confirmation dans la séance, noms récents de dates antérieures | 11/61 | 28/61 |
| Aucune confirmation dans la séance, galerie visuelle puis noms récents | 20/61 | 29/61 |

La comparaison à froid masque toutes les confirmations de la séance pour chacun des 61 clips, y compris ceux filmés tard. Les noms récents sont reconstruits à partir des 12 dernières identités distinctes confirmées, dans l’ordre vidéo. La liste locale exacte du navigateur et son ordre réel d’attribution ne sont pas disponibles. Le résultat mesure un effet sur la position du premier nom et ne mesure pas un gain de temps. La galerie visuelle seule atteint 13 bons premiers choix sur 22 cas où le compte est déjà représenté dans des séances antérieures. Les 61 clips viennent de séances déjà présentes dans le premier lot. Les références visuelles de chaque cible sont néanmoins limitées aux dates précédentes.

## Décision proposée

La galerie visuelle mérite un pilote ciblé au démarrage d’une séance, quand la rotation ne connaît personne. Afficher une suggestion visuelle à confirmer et tester si elle fait gagner du temps par rapport aux noms récents. Les trois premiers changent très peu, donc la mesure doit porter sur le premier choix et le temps de confirmation. Une fois la rotation renseignée, le second lot ne montre aucun gain à ajouter cette galerie au classement. Pour décider d’étendre le pilote, tester sur de nouvelles séances avec changement de tenue, angles variés et plongeurs absents de la galerie.

## Reproduction

Utiliser l’[export en lecture seule](export.sql) et la sélection décrite dans le [premier rapport](README.md). Pour cette série, extraire 3,4 secondes de vidéo à partir de `hit - (cut_start ou t) - 3.0`, avec `fps=10,scale=640:640:force_original_aspect_ratio=decrease`. Vérifier que ce début tombe bien dans le clip source. Écrire un JSONL privé `[id_du_clip, flux_MJPEG_en_base64]`. Ne conserver que les résultats agrégés dans le dépôt.

```sh
python3 experiments/diver_id/sequence_replay.py /chemin/prive/clips.csv
python3 experiments/diver_id/track_replay.py /chemin/prive/clips.csv /chemin/prive/galerie.npz \
  --frames /chemin/prive/galerie.jsonl --dino-source /chemin/prive/dinov2 \
  --weights /chemin/prive/dinov2_vits14.pth --person-weights /chemin/prive/yolo11s.pt
```

Utiliser le même appel sur le second lot pour son fichier de vecteurs, puis passer ce fichier par `--queries` lors de la relecture depuis `galerie.npz`. Indiquer `--cohort` avec un ID par ligne pour inclure au dénominateur les clips où YOLO ne produit pas de trajectoire. Les vecteurs restent privés. Sources des modèles utilisés. [DINOv2 ViT-S/14](https://github.com/facebookresearch/dinov2) · [YOLO11s](https://docs.ultralytics.com/models/yolo11/)
