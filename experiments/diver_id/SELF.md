# DiverID personnel • test « Mes clips »

## Résultat

Un classement binaire pour une personne connue fonctionne mieux ici que la reconnaissance multiclasses. Sur les deux dates réservées, le profil appris sur les trois dates précédentes a donné **19 bons clips sur 21 suggestions**. Il a fait remonter 19 des 34 clips de la personne. Le seuil a été choisi sur les séances précédentes. Ce résultat porte sur les candidats déjà attribués, avec tous les autres plongeurs disponibles aux deux dates de test.

| Cas d’usage | Suggestions correctes | Clips personnels remontés |
|---|---:|---:|
| Rotation seule, personne en tête | 22/36 | 22/34 |
| Couleurs de l’avant-plan, calibrées par enregistrement, sans exemple du jour | 19/21 | 19/34 |
| Même méthode, deux clips personnels et deux témoins par séance | 18/20 | 18/30 |
| Même méthode, deux clips personnels et deux témoins par enregistrement | 15/15 | 15/24 |

Les deux lignes avec exemples évaluent les clips situés après la phase de collecte des exemples. Elles ont des dénominateurs différents. Il peut falloir regarder plus de quatre clips pour trouver deux exemples de chaque classe avec un suivi exploitable. Les résultats varient selon le jour. Au seuil fixe de 0,75, le modèle sans exemple du jour obtient 4/6 le premier jour et 16/16 le second. Le seuil calibré sur les dates précédentes est utilisé dans le tableau.

Le meilleur premier usage est une file courte **Mes clips probables** à confirmer, classée par un profil binaire couleur. Démarrer avec l’historique, puis demander des exemples seulement lorsque l’angle est nouveau ou les suggestions peu convaincantes. Garder les autres clips disponibles dans le tri. Le test ne mesure pas combien de temps prend cette vérification dans l’interface et ne couvre pas les faux positifs du détecteur dans la file active. Les deux dates réservées donnent un résultat prometteur pour cette personne, avec une couverture différente selon le cadrage.

## Mesure et contrôles

90 clips solo confirmés appartiennent à la personne sur sept enregistrements et cinq séances. 88 avaient une fenêtre assez longue autour du point de détection. Le test a traité 292 clips au total. Sur les trois dates de développement, chaque clip personnel est associé à un témoin proche dans le même enregistrement lorsque possible, puis la sélection est complétée par un témoin aléatoire par clip personnel avec une graine fixe. Sur les deux dates réservées, tous les clips solo confirmés sont inclus. Les seuils de la comparaison principale ont été fixés sur les dates précédentes avec des prédictions hors séance. En cas de manque de trajectoire, le système s’abstient. La couverture de trajectoire sur le lot réservé est de 94/130.

La caractéristique la plus simple exploite les pixels chauds du corps en mouvement et la palette de l’avant-plan. Pour réduire l’effet de l’exposition, elle mesure la couleur par rapport à une zone claire et peu saturée du fond, puis ajoute un écart à la médiane des clips du même enregistrement, sans utiliser leurs labels. La palette peut aussi capter le maillot, la lumière et le cadrage. L’expérience mesure le profil visuel individuel dans ces clips. Elle ne permet pas de mesurer la contribution propre du teint. [Principe de la référence neutre](https://library.imaging.org/cic/articles/12/1/art00008)

La détection du corps est effectuée sur l’image entière et sur un zoom dans le couloir de descente. Si les deux aboutissent, le chemin avec davantage de détections est retenu. Sur les 130 clips réservés, le détecteur entier fournit 88 suivis, le zoom seul 62 et les deux réunis 94. Le zoom sert de récupération ponctuelle. Avec le même budget des 20 premiers clips à vérifier, l’approche couleur sans exemples du jour place 19 clips personnels en haut, DINOv2 en place 17 et la géométrie seule en place 10. Les vecteurs DINOv2 ne sont pas requis par la méthode couleur retenue.

## Deux pistes différentes

- **Empreinte audio des exports déjà classés.** Six références ont été comparées à 31 candidats d’un même enregistrement. L’empreinte brute retrouve cinq des six vrais clips, avec trois faux rapprochements dus aux fenêtres voisines qui partagent le même son. Exiger que l’entrée détectée tombe à l’intérieur de la référence alignée donne deux bons rapprochements sur deux et laisse quatre vrais clips de côté. Cette piste sert à retrouver un passage déjà filmé, avec prudence si les fenêtres se chevauchent.
- **Marqueur temporel du filmeur.** Sur 89 entrées personnelles connues, le replay décale virtuellement un bouton autour de l’entrée de ±2 secondes et l’associe à la détection la plus proche. Avec abstention quand les deux meilleurs clips sont séparés par moins d’une seconde en distance au marqueur, 94,3 % des associations rendues sont correctes. Tous décalages et abstentions confondus, 83,7 % retrouvent le bon clip. Avec une marge de ±5 secondes, la précision tombe à 79,2 %. Ce sont des simulations de clics, pas une mesure de terrain.

Le rapprochement de la date de capture de la bibliothèque n’a trouvé aucun passage à ±8 secondes. Sur le premier enregistrement, plusieurs exports déjà classés partageaient l’heure de démarrage de l’enregistrement entier.

## Reproduction

Utiliser l’[export privé en lecture seule](self_export.sql). Dédupliquer les clips supplémentaires et le synchro avec les filtres SQL, puis vérifier que le point de détection est situé au moins trois secondes après le début du clip et à au moins 0,15 s de la fin. Extraire par FFmpeg les 3,4 s autour du point de détection à partir de `hit - (cut_start ou t) - 3.0`, avec `fps=10,scale=640:640:force_original_aspect_ratio=decrease`. Pour chaque clip, écrire un JSONL privé `[id, flux_MJPEG_en_base64]`.

[Le script d’extraction](self_replay.py) utilise YOLO11s via `--person-weights`. Réexécuter avec `--zoom` pour la variante du couloir. Conserver, pour chaque clip, les caractéristiques du trajet qui a le plus de détections, en préférant l’image entière à égalité. [Le script chronologique](self_holdout.py) fixe la coupure sur les dates précédentes. [Le replay toutes séances](self_evaluate.py) compare les descripteurs dans un autre protocole. Pour le [replay audio](exact_audio_match.py), exporter des fenêtres privées au format PCM mono 4 kHz et produire un JSONL `[type, id, PCM_en_base64]`, où type vaut `reference` ou `candidate`. Garder les médias, identifiants de clips et caractéristiques de profil hors du dépôt.
