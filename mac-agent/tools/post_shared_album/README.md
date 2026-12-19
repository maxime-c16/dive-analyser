# Publier un clip de plongeon dans un album partagé iCloud

La commande utilise l’interface de Photos sur iCloud.com dans Chromium. Sur le
Mac média, l’album « King Louis » est accessible sur le site. La photothèque
Photos locale, sous macOS Sequoia, ne contient pas cet album.

## Installation sur le Mac média

Installé hors du dépôt, dans `/Users/Shared/services/data/diveanalyzer/scratch/post_shared_album/`
(fichiers de ce dossier + `venv` Python 3.12 avec `playwright==1.61.0`, et le
Chromium de Playwright dans `browsers/` : `PLAYWRIGHT_BROWSERS_PATH=browsers venv/bin/playwright install chromium`).
`session.json` et `receipts/` ne sont jamais versionnés.

## Configuration sur le Mac média

Le dossier contient un environnement Python et le Chromium de Playwright. Pour
ouvrir une nouvelle session iCloud, déverrouiller le Mac et lancer la commande
suivante depuis SSH. Terminer la connexion Apple dans la fenêtre Chrome qui
s’ouvre sur le Mac média. La commande enregistre la session dans un fichier
accessible uniquement par le compte d’exécution et ferme la fenêtre.

~~~sh
ssh diveanalyzer-mac '/Users/Shared/services/data/diveanalyzer/scratch/post_shared_album/post_shared_album --login'
~~~

Relancer cette étape si Apple expire la session ou exige une nouvelle
authentification. Le fichier `session.json` contient la session iCloud et
doit rester dans ce dossier privé.

## Vérifier l’accès

~~~sh
ssh diveanalyzer-mac "/Users/Shared/services/data/diveanalyzer/scratch/post_shared_album/post_shared_album --check 'King Louis'"
~~~

## Publier

Exécuter sur le Mac média avec les chemins locaux du MP4 et du commentaire UTF-8.
La commande accepte aussi un appel depuis SSH lorsque l’écran est verrouillé.

~~~sh
/Users/Shared/services/data/diveanalyzer/scratch/post_shared_album/post_shared_album \
  '/chemin/clip.mp4' '/chemin/commentaire.txt' 'King Louis'
~~~

Le code de sortie est nul après vérification du clip et du commentaire dans
l’album. Le script ajoute une empreinte au nom du fichier téléversé pour
retrouver précisément la vidéo dans l’interface iCloud. Il conserve un reçu
privé par album et contenu vidéo. Si Apple a reçu le fichier mais qu’une étape
échoue, relancer avec la même vidéo et le même commentaire reprend la
vérification sans renvoyer le fichier. Si le reçu est en attente et que la vidéo
est introuvable, la commande échoue. Vérifier l’album avant toute reprise
manuelle.

L’automatisation dépend des libellés de l’interface anglophone d’iCloud Photos et
de la session Apple. Elle confirme le résultat dans iCloud.com, puisque Photos
sur ce Mac n’affiche pas « King Louis ».
