# Ateliers OGIA : inscription automatique aux périodes 5 et 6

Programme Windows qui vous inscrit à vos ateliers dès l'ouverture, le **30/01/2027 à 12:00**, puis se supprime de
votre PC. Vous choisissez de 2 à 4 ateliers pour la période 5 et de 2 à 4 pour la période 6, du lundi au vendredi.

Avant de l'utiliser, vérifiez que votre lycée autorise les inscriptions automatiques : il pourrait annuler les vôtres.

## Ce qu'il vous faut

- Windows 10 ou 11.
- [Python](https://www.python.org/downloads/) 3.8 ou plus récent, avec Tcl/Tk (coché par défaut à l'installation).
  Aucun paquet à ajouter.
- Votre identifiant et votre mot de passe keewi.

## Installation

Placez le programme dans un dossier qui ne contient rien d'autre, car il y supprime ses propres fichiers à la fin.
Le chemin du dossier ne doit pas contenir d'apostrophe.

1. Récupérez le code (bouton **Code > Download ZIP** sur GitHub, ou `git clone`).
2. Ouvrez PowerShell dans le dossier.
3. Lancez l'installation :

```powershell
python ateliers.py installer
```

Saisissez l'identifiant puis le mot de passe. Le mot de passe ne s'affiche pas pendant la frappe. Les deux sont
chiffrés par Windows (DPAPI) dans `identifiants.bin`, lisible uniquement avec votre compte Windows sur ce PC.

L'installation vérifie la connexion, lit la liste des ateliers sans vous inscrire, puis crée deux tâches Windows.

## Choisir vos ateliers

La liste est visible avant l'ouverture des inscriptions. Vous pouvez choisir tout de suite :

```powershell
python ateliers.py choisir
```

Une fenêtre affiche les ateliers par période et par créneau. Cochez-en de 2 à 4 par période, puis cliquez sur
**Enregistrer mes choix**. Deux ateliers d'une même période ne peuvent pas se chevaucher.

La même fenêtre s'ouvre toute seule le **29/01 à 12:00**. Pour garder vos choix, fermez-la. Pour les changer,
modifiez les cases et enregistrez.

## Le jour de l'ouverture

À 11:55, le programme se connecte, attend 12:00 à l'heure du serveur, envoie toutes vos inscriptions, puis vérifie
qu'elles figurent dans votre grille.

Le PC doit être :

- allumé, ou en veille branché sur secteur (jamais éteint) ;
- avec votre session Windows ouverte (verrouillée convient) ;
- connecté à Internet.

| Résultat | Ce qui se passe |
|---|---|
| Toutes vos inscriptions sont confirmées | Un message les liste. Les tâches, les identifiants et les fichiers du programme sont supprimés. |
| Il en manque au moins une | Un message indique lesquelles faire à la main. Rien n'est supprimé. |

Si le site demande sa vérification anti-robot, le programme ne la contourne pas : il vous prévient et vous vous
inscrivez à la main.

La suppression ne concerne que ce PC. Une copie publiée sur GitHub reste en ligne tant que vous ne la supprimez pas.

## Commandes

| Commande | Effet |
|---|---|
| `python ateliers.py installer` | Saisir ou remplacer les identifiants, créer les tâches |
| `python ateliers.py choisir` | Choisir ou modifier les ateliers |
| `python ateliers.py essai` | Tester la connexion et la lecture, sans inscription |
| `python ateliers.py inscrire` | Lancer l'inscription à la main (à partir de 11:00 le 30/01) |
| `python ateliers.py effacer` | Supprimer les tâches, les identifiants et le programme |

## En cas de problème

- **Le détail de chaque exécution** est dans `journal.txt`.
- **« Connexion refusée »** : relancez `installer` avec le bon mot de passe.
- **Rien ne se passe à l'heure prévue** : ouvrez le Planificateur de tâches Windows et cherchez
  `Ateliers-OGIA-choix` et `Ateliers-OGIA-inscription`.
- **Vous avez déplacé le dossier** : relancez `installer`, les tâches gardent l'ancien chemin.

## Réutiliser pour d'autres périodes

Les réglages sont en tête de `ateliers.py` : `OUVERTURE` (date et heure), `PERIODES`, `MINIMUM`, `MAXIMUM` et
`CRENEAUX` (trois lettres par jour, de A à O pour lundi à vendredi). Relancez `installer` après toute modification.

## Tester sans toucher au vrai site

```powershell
python test_ateliers.py
```

Le test rejoue le parcours sur un faux site local, dans un dossier temporaire. Il ne modifie ni vos tâches Windows
ni vos fichiers. Une fenêtre de choix apparaît brièvement.
