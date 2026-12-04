# DiverID pour le tri des clips

Les essais de suivi du corps, de galerie DINOv2 et de démarrage de séance sont documentés dans le [second rapport](FOLLOWUP.md).

Le [test « Mes clips »](SELF.md) évalue un profil binaire sur des dates réservées, avec et sans exemples de la séance.

## Décision proposée

Faire de DiverID une aide à la confirmation par séance. Le meilleur premier essai produit est une file **À revoir** qui remet en haut les clips passés dont les nouvelles attributions autour ont changé les suggestions. Garder les trois noms accessibles, le choix libre et le rejet. Chaque attribution demande une confirmation. Réutiliser le classement par rotation et les associations OWNER déjà présentes dans l’app.

Proposer un filtre de séance **Comptes uniquement** quand le trieur sait que la séance est réservée à ces membres. Sur les séances ouvertes, garder les autres fiches dans la recherche. Les associations compte–plongeur sont des liens explicites et plusieurs fiches peuvent exister pour un même compte. Une présence dans les données historiques ne vaut pas présence dans la séance.

## Données et protocole

Lecture de la base de production le 4 décembre 2026. Le stock contenait 432 clips gardés sur sept enregistrements et cinq séances, pour 17 fiches plongeur, dont cinq liées à un compte actif. Après exclusion des attributions supplémentaires, du synchro et des doublons exacts de timestamp, le replay porte sur 429 clips. Les attributions humaines finales servent de référence. Les requêtes étaient en lecture seule et les échantillons vidéo ont été traités localement.

La télémétrie de l’app a enregistré 313 attributions. Le plongeur retenu était premier dans 155 cas (49,5 %) et dans les trois premiers dans 255 cas (81,5 %). Médianes observées de 3,05 s quand il était premier, 3,67 s en deuxième ou troisième position, et 6,48 s hors des trois. Ces écarts mélangent l’effet du classement et la facilité des clips. La télémétrie contient aussi 744 clips distincts passés au moins une fois, dont cinq ont une attribution ultérieure enregistrée. Au moment du relevé, 890 clips en attente portaient un statut « passé » et 1 058 étaient dans la file active.

## Replays de tri

| Méthode | Clips évalués | Bon nom premier | Bon nom dans les trois |
|---|---:|---:|---:|
| Fréquence dans les 15 dernières minutes | 429 | 12,8 % | 52,2 % |
| Rotation actuelle avec les confirmations antérieures | 429 | 47,8 % | 82,3 % |
| Transition depuis le dernier plongeur confirmé | 429 | 41,3 % | 75,1 % |
| Rotation avec tous les autres clips connus | 429 | 70,2 % | 96,3 % |
| 80 % des confirmations, contexte antérieur uniquement | 429 | 49,2 % | 75,8 % |
| 80 % des confirmations, contexte avant et après | 429 | 67,4 % | 93,9 % |
| Rotation sur les clips de comptes actifs, liste complète | 292 | 52,4 % | 86,6 % |
| Rotation sur ces mêmes clips, liste limitée aux comptes | 292 | 60,3 % | 90,4 % |

Le replay à 80 % masque un clip sur cinq et répète les cinq décalages de sorte que chaque cible soit testée une fois. Le passage par quelques confirmations espacées fonctionne mal. Avec un clip confirmé sur trois, on obtient 24,4 % en tête, puis 21,6 % avec un sur cinq et 20,2 % avec un sur huit. L’accord entre la rotation et la transition donne 55,4 % en tête sur 231 clips sur 429. Ce niveau justifie une suggestion visible et une validation humaine.

Le replay utilise la chronologie des vidéos. La file réelle inclut également les fausses détections, des clips non attribués, des passages manuels et un ordre de travail variable. Le masquage périodique représente une séance déjà bien avancée. Les vrais clips passés peuvent être plus difficiles. Le filtre comptes exclurait de la liste de suggestions 137 clips de référence sur 429 s’il était appliqué globalement.

## Comparaison visuelle

Les 111 clips échantillonnés sont les 24 premiers clips éligibles de chaque enregistrement qui en a autant. Six enregistrements renseignent le point de détection. Les frames sont prises de 1,6 s avant à environ 0,4 s après ce point, à cinq images par seconde, en 480 × 270. Ce redimensionnement étire les vidéos verticales et limite l’interprétation du signal de forme. La comparaison porte sur les 110 clips où un avant-plan mobile a pu être isolé. Le découpage automatique prend la plus grande zone mobile autour du passage. Il peut capter un autre mouvement dans l’image.

| Signal sur les mêmes 110 clips | Bon nom premier | Bon nom dans les trois |
|---|---:|---:|
| Rotation seule | 56,4 % | 78,2 % |
| Décor seul, contrôle | 9,1 % | 47,3 % |
| Couleur de la zone mobile | 39,1 % | 62,7 % |
| Position, dimensions et forme de la zone mobile | 23,6 % | 57,3 % |
| Vecteur MobileNet V3 Small | 29,1 % | 55,5 % |
| Rotation et couleur | 52,7 % | 78,2 % |
| Rotation et MobileNet | 45,5 % | 74,5 % |

Les comparaisons visuelles intra-enregistrement utilisent uniquement les clips antérieurs échantillonnés. La fusion additionne des contributions inversement proportionnelles au rang des deux listes. Quand le premier nom est le même pour la rotation et la couleur, il est correct sur 29 des 45 accords. Ce signal est insuffisant pour une action automatique. [Poids MobileNet ImageNet de Torchvision](https://docs.pytorch.org/vision/stable/models/generated/torchvision.models.mobilenet_v3_small.html)

Entre séances, sur 69 clips de comptes actifs avec au moins une référence du même plongeur d’une date antérieure, couleur et MobileNet donnent tous deux 34,8 % de premiers choix corrects. Le classement par simple fréquence dans la galerie atteint 20,3 % en tête et 85,5 % dans les trois premiers, devant la couleur (82,6 %) et MobileNet (78,3 %) sur ce dernier critère. C’est une évaluation en galerie fermée, qui écarte les inconnus. Le petit nombre de comptes, les séances répétées et l’absence d’annotation du sujet limitent la généralisation.

Le coût du prochain test visuel est mieux investi dans un petit jeu de recadrages du bon plongeur, vérifiés sur l’appel, avec plusieurs séances et changements de maillot. Ce test isolerait la qualité de reconnaissance de celle du suivi du sujet. Le dépôt a déjà obtenu des recouvrements entre similarités « même personne » et « personnes différentes » avec OSNet sur un autre protocole. [Rapport antérieur](../../docs/science/DIVE_ANALYZER_SUBJECT_RESOLUTION_V1.md)

## Reproduction

Exporter les labels avec [export.sql](export.sql) dans un répertoire privé. Exécuter `python3 experiments/diver_id/replay.py /chemin/prive/clips.csv` pour le replay temporel. Pour ajouter les images, fournir un JSONL privé dont chaque ligne contient `[id_du_clip, flux_MJPEG_en_base64]`. Appliquer à chaque clip solo confirmé et gardé avec point de détection le filtre FFmpeg `fps=5,scale=480:270` pendant deux secondes à partir de `max(0, hit - (cut_start ou t) - 1.6)` dans le fichier découpé. Utiliser les 24 premiers clips éligibles par enregistrement, dans l’ordre du temps vidéo. Ajouter le JSONL et `--mobilenet` à la commande. Le mode visuel nécessite NumPy et OpenCV. MobileNet utilise PyTorch et Torchvision. Le script ne contacte pas l’app et affiche uniquement les métriques agrégées.

## Critère pour le pilote

Sur de nouvelles séances, comparer la file actuelle et la reprise avec le nouveau classement. Mesurer le nombre d’attributions correctes par minute en incluant les rejets et les secondes lectures, le temps médian de confirmation, la part des clips passés récupérés et les erreurs d’attribution corrigées. Pour le lancement, viser au moins 20 % de temps gagné sur les clips repris et surveiller toute hausse des corrections. Valider aussi sur une séance avec des plongeurs sans compte et sur une séance où l’ordre change en cours d’entraînement.
