#!/usr/bin/env python3
"""Inscription aux ateliers OGIA (périodes 5 et 6), puis suppression de ce programme.

  python ateliers.py installer   saisie des identifiants (masquée), vérification, création des tâches Windows
  python ateliers.py choisir     fenêtre de choix : 2 à 4 ateliers par période (tâche du 29/01 à 12:00)
  python ateliers.py inscrire    attend l'ouverture et inscrit (tâche du 30/01 à 11:55)
  python ateliers.py essai       connexion et lecture des ateliers, sans rien inscrire
  python ateliers.py effacer     supprime les tâches et les fichiers de ce programme
"""
import ctypes
import datetime as dt
import email.utils
import getpass
import html
import http.cookiejar
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from ctypes import wintypes

SSO = "https://steloi.keewi.net"
OGIA = "https://steloi.ogia.fr"
# 30/01/27 à 12:00, heure de Paris (UTC+1 en hiver).
OUVERTURE = dt.datetime(2027, 1, 30, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=1)))
PERIODES = ("5", "6")
MINIMUM, MAXIMUM = 2, 4  # ateliers par période
# Trois créneaux par jour : A à C = lundi, D à F = mardi, ... M à O = vendredi.
CRENEAUX = "ABCDEFGHIJKLMNO"
JOURS = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi")
HEURES = ("16h05", "16h55", "17h55")
TACHES = {"choisir": "Ateliers-OGIA-choix", "inscrire": "Ateliers-OGIA-inscription"}
DOSSIER = pathlib.Path(__file__).resolve().parent
SECRET = DOSSIER / "identifiants.bin"
CHOIX = DOSSIER / "choix.json"
JOURNAL = DOSSIER / "journal.txt"


class Bloque(Exception):
    """Le site demande quelque chose que seul l'utilisateur peut faire."""


def noter(texte):
    with JOURNAL.open("a", encoding="utf-8") as f:
        f.write(f"{dt.datetime.now():%d/%m %H:%M:%S.%f}"[:-3] + f" {texte}\n")
    if sys.stdout:
        print(texte)


def creneau(per):
    i = CRENEAUX.index(per[1])
    return f"{JOURS[i // 3]} {HEURES[i % 3]}"


# ---------- Identifiants, chiffrés par Windows pour ce seul compte ----------

class _Bloc(ctypes.Structure):
    _fields_ = [("taille", wintypes.DWORD), ("donnees", ctypes.POINTER(ctypes.c_char))]


def _dpapi(fonction, donnees):
    tampon = ctypes.create_string_buffer(donnees, len(donnees))
    entree = _Bloc(len(donnees), ctypes.cast(tampon, ctypes.POINTER(ctypes.c_char)))
    sortie = _Bloc()
    if not fonction(ctypes.byref(entree), None, None, None, None, 0, ctypes.byref(sortie)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(sortie.donnees, sortie.taille)
    finally:
        liberer = ctypes.windll.kernel32.LocalFree
        liberer.argtypes = [ctypes.c_void_p]
        liberer(ctypes.cast(sortie.donnees, ctypes.c_void_p))


def garder_identifiants(identifiant, mot_de_passe):
    SECRET.write_bytes(_dpapi(ctypes.windll.crypt32.CryptProtectData, json.dumps([identifiant, mot_de_passe]).encode()))


def lire_identifiants():
    if not SECRET.exists():
        raise Bloque("Identifiants absents : lancez d'abord « python ateliers.py installer ».")
    return json.loads(_dpapi(ctypes.windll.crypt32.CryptUnprotectData, SECRET.read_bytes()))


# ---------- Le site ----------

def lire_ateliers(page, per):
    motif = re.compile(r'<div class="ui blue label"[^>]*>(?P<cat>[^<]*)</div>|<a id="(?P<id>\d+)"[^>]*?onclick="inscription2\([^)]*?,(?P<etat>\d+)\)"[^>]*>(?P<bloc>.*?)</a>', re.S | re.I)
    categorie, liste = "", []
    for m in motif.finditer(page):
        if m["id"] is None:
            categorie = html.unescape(m["cat"]).strip()
            continue
        def champ(expression):
            trouve = re.search(expression, m["bloc"], re.S)
            return " ".join(html.unescape(trouve[1]).split()) if trouve else ""
        liste.append({"per": per, "id": m["id"], "titre": champ(r'class="\d+ header">(.*?)</div>'), "prof": champ(r'class="description"[^>]*>(.*?)</div>'),
                      "heures": int(champ(r"dure (\d+)") or 1), "categorie": categorie, "disponible": m["etat"] != "0"})
    return liste


class Site:
    def __init__(self):
        jar = http.cookiejar.CookieJar()
        self.ouvreur = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        self.ouvreur.addheaders = [("User-Agent", "ateliers-perso/1.0")]
        self.decalage = 0.0  # heure du serveur moins heure du PC, en secondes

    def demander(self, url, donnees=None):
        corps = urllib.parse.urlencode(donnees).encode() if donnees else None
        with self.ouvreur.open(url, data=corps, timeout=15) as r:
            date = r.headers.get("Date")
            if date:
                self.decalage = email.utils.parsedate_to_datetime(date).timestamp() + 0.5 - time.time()
            return r.geturl(), r.read().decode("utf-8", "replace")

    def maintenant(self):
        return time.time() + self.decalage

    def suivre(self, url, page):
        """Suit les renvois écrits dans la page (balise, script ou formulaire envoyé tout seul)."""
        for _ in range(3):
            renvoi = re.search(r'http-equiv="refresh"[^>]*url=([^">]+)', re.sub(r"<!--.*?-->", "", page, flags=re.S), re.I) \
                or re.search(r'location(?:\.href\s*=|\.replace\()\s*["\']([^"\']+)["\']', page if len(page) < 3000 else "")
            formulaire = re.search(r'<form[^>]*action="([^"]+)"[^>]*>(.*?)</form>', page, re.S | re.I)
            if renvoi:
                url, page = self.demander(urllib.parse.urljoin(url, html.unescape(renvoi[1]).replace("\\/", "/")))
            elif formulaire and ".submit()" in page:
                champs = {n: html.unescape(v) for n, v in re.findall(r'<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"', formulaire[2], re.I)}
                url, page = self.demander(urllib.parse.urljoin(url, html.unescape(formulaire[1])), champs)
            else:
                break
        return url, page

    def connexion(self):
        identifiant, mot_de_passe = lire_identifiants()
        self.demander(f"{SSO}/sso-login.php?ext=ogia")
        _, reponse = self.demander(f"{SSO}/api/?service=auth", {"action": "login", "login": identifiant, "pass": mot_de_passe, "turnstile_response": ""})
        reponse = json.loads(reponse)
        if reponse.get("error"):
            if reponse.get("outcome") == "captcha_required":
                raise Bloque("Le site demande la vérification anti-robot : connectez-vous à la main.")
            raise Bloque(f"Connexion refusée : {reponse.get('message') or 'identifiant ou mot de passe incorrect'}")
        if reponse.get("email_verify") or reponse.get("mdp_faible"):
            raise Bloque("Le site demande une action sur votre compte : connectez-vous à la main.")
        arrivee, renvoi = self.suivre(*self.demander(f"{SSO}/sso-login.php?ext=ogia&fresh=1"))
        url, page = self.demander(f"{OGIA}/etudiant.php")
        if "connexion" in url or "sso-login" in url:
            # Pour le diagnostic : la page reçue, sans les longues suites de caractères (jetons).
            noter(f"Renvoi arrivé sur {arrivee.split('?')[0]} : " + " ".join(re.sub(r"[A-Za-z0-9_+=-]{20,}", "…", renvoi).split())[:600])
            raise Bloque("La connexion a réussi chez keewi mais OGIA ne l'a pas prise en compte.")

    def grille(self, periode):
        return self.demander(f"{OGIA}/semaine.php?periode={periode}")[1]

    def eleve(self):
        trouve = re.search(r"inscription\('(\d+)'", self.grille(PERIODES[0]))
        if not trouve:
            raise Bloque("Numéro d'élève introuvable : la page des ateliers a changé ou la session est fermée.")
        return trouve[1]

    def catalogue(self, eleve):
        liste = []
        for periode in PERIODES:
            grille = self.grille(periode)
            for lettre in CRENEAUX:
                per = periode + lettre
                # Seuls les créneaux libres de la grille sont proposés.
                if re.search(rf"inscription\('\d+','{per}'", grille):
                    liste += lire_ateliers(self.demander(f"{OGIA}/choix.php?idel={eleve}&per={per}")[1], per)
        return liste

    def inscrire(self, eleve, atelier):
        """Rend le message de refus du site, ou une chaîne vide."""
        _, reponse = self.demander(f"{OGIA}/sql-fct/insc2sql.php", {"id": atelier["id"], "per": atelier["per"], "idel": eleve, "action": 1})
        morceaux = reponse.split("@@@")
        return re.sub(r"<[^>]+>", " ", html.unescape(morceaux[1])).strip() if len(morceaux) > 1 else ""

    def inscrit(self, grille, atelier):
        cible = rf"{atelier['id']}'?\s*,\s*'{atelier['per']}'"
        return re.search(rf"view\(\s*{cible}|supp\(\s*'?\d+'?\s*,\s*'?{cible}", grille) is not None


# ---------- Fenêtres ----------

def avertir(titre, texte):
    import tkinter
    from tkinter import messagebox
    racine = tkinter.Tk()
    racine.withdraw()
    racine.attributes("-topmost", True)
    messagebox.showinfo(titre, texte, parent=racine)
    racine.destroy()


def verifier(selection):
    """Rend ce qui empêche d'enregistrer la sélection, ou None."""
    for periode in PERIODES:
        choisis = [a for a in selection if a["per"][0] == periode]
        if not MINIMUM <= len(choisis) <= MAXIMUM:
            return f"Période {periode} : cochez de {MINIMUM} à {MAXIMUM} ateliers ({len(choisis)} cochés)."
        pris = []
        for a in choisis:
            jour, heure = divmod(CRENEAUX.index(a["per"][1]), len(HEURES))
            pris += [(jour, heure + h) for h in range(a["heures"])]
        if len(pris) != len(set(pris)):
            return f"Période {periode} : deux ateliers se chevauchent."
    return None


def fenetre(liste, deja, avant_boucle=None):
    import tkinter
    from tkinter import messagebox
    racine = tkinter.Tk()
    racine.title(f"Ateliers : {MINIMUM} à {MAXIMUM} par période")
    racine.attributes("-topmost", True)
    cases, resultat = [], []
    # La liste défile : avec cinq jours, elle dépasse la hauteur de l'écran.
    toile = tkinter.Canvas(racine, highlightthickness=0)
    barre = tkinter.Scrollbar(racine, orient="vertical", command=toile.yview)
    contenu = tkinter.Frame(toile)
    toile.create_window(0, 0, window=contenu, anchor="nw")
    toile.configure(yscrollcommand=barre.set)
    toile.grid(row=1, column=0)
    barre.grid(row=1, column=1, sticky="ns")
    racine.bind_all("<MouseWheel>", lambda e: toile.yview_scroll(-e.delta // 120, "units"))
    for colonne, periode in enumerate(PERIODES):
        cadre = tkinter.LabelFrame(contenu, text=f"Période {periode}", padx=8, pady=4)
        cadre.grid(row=0, column=colonne, sticky="n", padx=8, pady=8)
        dernier = None
        for a in (x for x in liste if x["per"][0] == periode):
            if a["per"] != dernier:
                dernier = a["per"]
                tkinter.Label(cadre, text=creneau(a["per"]), font=("Segoe UI", 10, "bold")).pack(anchor="w")
            coche = tkinter.BooleanVar(value=[a["per"], a["id"]] in deja)
            texte = f"{a['titre']} — {a['prof']}" + (f" ({a['heures']} h)" if a["heures"] > 1 else "") + ("" if a["disponible"] else " [complet]")
            tkinter.Checkbutton(cadre, text=texte, variable=coche, wraplength=430, justify="left", anchor="w").pack(anchor="w")
            cases.append((coche, a))

    def enregistrer():
        selection = [a for coche, a in cases if coche.get()]
        probleme = verifier(selection)
        if probleme:
            messagebox.showwarning("Choix à corriger", probleme, parent=racine)
        else:
            resultat.extend(selection)
            racine.destroy()

    tkinter.Button(racine, text="Enregistrer mes choix", command=enregistrer, padx=20, pady=6).grid(row=0, column=0, columnspan=2, pady=(10, 0))
    contenu.update_idletasks()
    hauteur = min(contenu.winfo_reqheight(), racine.winfo_screenheight() - 200)
    toile.configure(width=contenu.winfo_reqwidth(), height=hauteur, scrollregion=(0, 0, contenu.winfo_reqwidth(), contenu.winfo_reqheight()), yscrollincrement=30)
    if avant_boucle:
        avant_boucle(racine, cases, enregistrer)
    racine.mainloop()
    return resultat


def lire_choix():
    return json.loads(CHOIX.read_text(encoding="utf-8")) if CHOIX.exists() else []


def choisir():
    site = Site()
    site.connexion()
    liste = site.catalogue(site.eleve())
    if not liste:
        raise Bloque("Aucun atelier trouvé pour les périodes 5 et 6.")
    selection = fenetre(liste, [[c["per"], c["id"]] for c in lire_choix()])
    if selection:
        CHOIX.write_text(json.dumps(selection, ensure_ascii=False, indent=1), encoding="utf-8")
        noter(f"{len(selection)} choix enregistrés")
        avertir("Choix enregistrés", resume(selection) + "\n\nInscription le 30/01 à 12:00 : laissez le PC allumé (ou en veille) avec votre session ouverte.")


def resume(ateliers):
    return "\n".join(f"P{a['per'][0]} · {creneau(a['per'])} · {a['titre']}" for a in ateliers)


# ---------- Le jour de l'ouverture ----------

def attendre(site, instant):
    while (reste := instant - site.maintenant()) > 0:
        time.sleep(min(reste, 20))


def connexion_tenace(site, jusqua):
    """Réessaie tant que le réseau ou le site flanche ; un blocage du site remonte tout de suite."""
    while True:
        try:
            site.connexion()
            return site.eleve()
        except Bloque:
            raise
        except Exception as e:
            noter(f"Connexion à réessayer : {type(e).__name__}")
            if site.maintenant() > jusqua:
                raise
            time.sleep(5)


def inscrire_tout(site, eleve, choix, duree):
    restants, refus, prochain = list(choix), {}, {}
    ouverture = OUVERTURE.timestamp()
    fin = max(site.maintenant(), ouverture) + duree
    while restants and site.maintenant() < fin:
        try:
            envois = [a for a in restants if site.maintenant() >= prochain.get(a["per"], 0)]
            for a in envois:
                refus[a["per"]] = message = site.inscrire(eleve, a)
                noter(f"{a['per']} {a['titre']} : {message or 'demande envoyée'}")
                # Refus : on insiste les 20 premières secondes, puis plus calmement. Acceptée : on laisse le temps de vérifier.
                prochain[a["per"]] = site.maintenant() + (5 if not message else 0.5 if site.maintenant() < ouverture + 20 else 3)
            if envois:
                grilles = {p: site.grille(p) for p in {a["per"][0] for a in restants}}
                restants = [a for a in restants if not site.inscrit(grilles[a["per"][0]], a)]
        except Exception as e:  # coupure, session fermée : on se reconnecte
            noter(f"Nouvel essai après {type(e).__name__}")
            try:
                eleve = connexion_tenace(site, fin)
            except Bloque as blocage:
                noter(str(blocage))
                break
        if all(re.search(r"complet|plus de place", refus.get(a["per"], ""), re.I) for a in restants):
            break
        time.sleep(0.2)
    return restants, refus


def inscrire(duree=180):
    choix = lire_choix()
    site = Site()
    ouverture = OUVERTURE.timestamp()
    if ouverture - time.time() > 3600:
        raise Bloque("L'inscription se lance le 30/01 à partir de 11:00 au plus tôt.")
    if not choix:
        raise Bloque("Aucun choix enregistré : inscrivez-vous à la main à 12:00, ou lancez « choisir » puis « inscrire ».")
    connexion_tenace(site, ouverture)  # à 11:55 : s'il y a un blocage, vous avez le temps d'agir
    attendre(site, ouverture - 25)
    eleve = connexion_tenace(site, ouverture + duree)  # session neuve pour l'ouverture
    attendre(site, ouverture - 0.5)
    restants, refus = inscrire_tout(site, eleve, choix, duree)
    reussis = [a for a in choix if a not in restants]
    if not restants:
        texte = "Inscriptions confirmées :\n" + resume(reussis)
        noter(texte)
        effacer()
        avertir("Ateliers réservés", texte + "\n\nLe programme, vos identifiants et ses tâches ont été supprimés de ce PC.")
    else:
        texte = ("Réservés :\n" + (resume(reussis) or "aucun") + "\n\nNON réservés, à faire à la main maintenant :\n"
                 + "\n".join(f"{resume([a])} ({refus.get(a['per']) or 'pas confirmé'})" for a in restants))
        noter(texte)
        avertir("Inscription incomplète", texte)


# ---------- Installation et suppression ----------

def planifier():
    python = pathlib.Path(sys.executable).with_name("pythonw.exe")
    heures = {"choisir": OUVERTURE - dt.timedelta(days=1), "inscrire": OUVERTURE - dt.timedelta(minutes=5)}
    for action, nom in TACHES.items():
        quand = heures[action].astimezone().strftime("%Y-%m-%dT%H:%M:%S")
        script = f"""$ErrorActionPreference = 'Stop'
$a = New-ScheduledTaskAction -Execute '{python}' -Argument '"{pathlib.Path(__file__).resolve()}" {action}' -WorkingDirectory '{DOSSIER}'
$t = New-ScheduledTaskTrigger -Once -At '{quand}'
$s = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 23)
Register-ScheduledTask -TaskName '{nom}' -Action $a -Trigger $t -Settings $s -Force | Out-Null"""
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)
        noter(f"Tâche {nom} prévue le {quand}")


def effacer():
    for nom in TACHES.values():
        subprocess.run(["schtasks", "/Delete", "/TN", nom, "/F"], capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    os.chdir(tempfile.gettempdir())

    def forcer(fonction, chemin, _):
        os.chmod(chemin, stat.S_IWRITE)
        fonction(chemin)

    # Liste fermée : rien d'autre que les fichiers de ce programme n'est supprimé.
    for nom in ("identifiants.bin", "choix.json", "journal.txt", "README.md", "test_ateliers.py", ".gitignore", "ateliers.py", "__pycache__", ".git"):
        chemin = DOSSIER / nom
        if chemin.is_dir():
            shutil.rmtree(chemin, onerror=forcer)
        elif chemin.exists():
            chemin.unlink()
    try:
        DOSSIER.rmdir()  # ne réussit que si le dossier est vide
    except OSError:
        pass


def installer():
    print("Identifiants keewi (le mot de passe ne s'affiche pas pendant la saisie).")
    garder_identifiants(input("Identifiant : ").strip(), getpass.getpass("Mot de passe : "))
    try:
        essai()
    except Bloque as e:
        if str(e).startswith("Connexion refusée"):  # mauvais mot de passe : rien n'est gardé
            SECRET.unlink(missing_ok=True)
        raise
    planifier()
    print("\nInstallé. La fenêtre de choix s'ouvrira le 29/01 à 12:00 (ou lancez « choisir » avant).")


def essai():
    site = Site()
    site.connexion()
    liste = site.catalogue(site.eleve())
    noter(f"Lecture réussie : {len(liste)} propositions pour les périodes 5 et 6 (lundi à vendredi). Aucune inscription.")


if __name__ == "__main__":
    actions = {"installer": installer, "choisir": choisir, "inscrire": inscrire, "essai": essai, "effacer": effacer}
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action not in actions:
        sys.exit(__doc__)
    try:
        actions[action]()
    except Exception as e:
        message = str(e) if isinstance(e, Bloque) else f"{type(e).__name__} : {e}"
        noter(f"Arrêt de « {action} » : {message}")
        if not sys.stdout:  # lancé par Windows, sans console
            avertir("Ateliers : action nécessaire", message)
        sys.exit(1)
