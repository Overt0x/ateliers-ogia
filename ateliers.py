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
import http.client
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
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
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
PROGRAMME = pathlib.Path(__file__).resolve()
DOSSIER = PROGRAMME.parent
SECRET = DOSSIER / "identifiants.bin"
CHOIX = DOSSIER / "choix.json"
JOURNAL = DOSSIER / "journal.txt"
DELAI = 15  # secondes d'attente d'une réponse


class Bloque(Exception):
    """Le site demande quelque chose que seul l'utilisateur peut faire."""


class SessionPerdue(Exception):
    """OGIA ne nous reconnaît plus : il faut se reconnecter."""


def noter(texte):
    try:
        with JOURNAL.open("a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now():%d/%m %H:%M:%S.%f}"[:-3] + f" {texte}\n")
    except OSError:
        pass  # un journal verrouillé ne doit pas arrêter une inscription
    if sys.stdout:
        print(texte)


def position(per):
    """Jour et heure d'un créneau, en rangs."""
    return divmod(CRENEAUX.index(per[1]), len(HEURES))


def creneau(per):
    jour, heure = position(per)
    return f"{JOURS[jour]} {HEURES[heure]}"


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
    liste = []
    for m in re.finditer(r'<a id="(?P<id>\d+)"[^>]*?onclick="inscription2\([^)]*?,(?P<etat>\d+)\)"[^>]*>(?P<bloc>.*?)</a>', page, re.S | re.I):
        def champ(expression):
            trouve = re.search(expression, m["bloc"], re.S)
            return " ".join(html.unescape(trouve[1]).split()) if trouve else ""
        liste.append({"per": per, "id": m["id"], "titre": champ(r'class="\d+ header">(.*?)</div>'), "prof": champ(r'class="description"[^>]*>(.*?)</div>'),
                      "heures": int(champ(r"dure (\d+)") or 1), "disponible": m["etat"] != "0"})
    return liste


class Site:
    """Les connexions restent ouvertes d'une requête à l'autre, une par fil d'exécution et par serveur."""

    def __init__(self):
        self.cookies = http.cookiejar.CookieJar()
        self.local = threading.local()
        self.verrou = threading.Lock()
        self.verrou_session = threading.Lock()
        self.session = 0  # nombre de connexions réussies
        self.blocage = None
        self.numero = None
        # Heure d'OGIA = perf_counter() + écart. Ce compteur ne saute pas quand Windows corrige l'heure du PC.
        self.depart = time.time() - time.perf_counter()
        self.ecart = None  # bornes de l'écart, connues après la première réponse

    def connecter(self, adresse, delai=DELAI):
        """Rend la connexion de ce fil, ouverte."""
        connexions = self.local.__dict__.setdefault("connexions", {})
        morceaux = urllib.parse.urlsplit(adresse)
        cle = (morceaux.scheme, morceaux.netloc)
        if cle not in connexions:
            classe = http.client.HTTPSConnection if morceaux.scheme == "https" else http.client.HTTPConnection
            connexions[cle] = classe(morceaux.netloc)
        connexion = connexions[cle]
        if connexion.sock is None:
            connexion.timeout = delai
            connexion.connect()
            connexion.sock.settimeout(DELAI)
        return connexion

    def echanger(self, url, corps=None, methode=None):
        requete = urllib.request.Request(url, data=corps, method=methode, headers={"User-Agent": "ateliers-perso/1.0"})
        if corps is not None:
            requete.add_header("Content-Type", "application/x-www-form-urlencoded")
        self.cookies.add_cookie_header(requete)
        for essai_ in (1, 2):
            connexion = None
            try:
                connexion = self.connecter(url)
                avant = time.perf_counter()
                connexion.request(requete.get_method(), requete.selector, corps, dict(requete.header_items()))
                reponse = connexion.getresponse()
                apres = time.perf_counter()
                contenu = reponse.read()
                break
            except Exception as e:
                if connexion:
                    connexion.close()
                # Connexion inactive fermée par le serveur (après 6 à 12 s) : on la rouvre une fois.
                if essai_ == 2 or not isinstance(e, (ConnectionError, http.client.BadStatusLine)):
                    raise
        self.cookies.extract_cookies(reponse, requete)
        if url.startswith(OGIA) and reponse.headers.get("Date"):
            self.regler(email.utils.parsedate_to_datetime(reponse.headers["Date"]).timestamp(), avant, apres)
        return reponse, contenu.decode("utf-8", "replace")

    def demander(self, url, donnees=None):
        corps = urllib.parse.urlencode(donnees).encode() if donnees else None
        for _ in range(10):
            reponse, page = self.echanger(url, corps)
            if reponse.status in (301, 302, 303, 307, 308) and reponse.headers.get("Location"):
                url = urllib.parse.urljoin(url, reponse.headers["Location"])
                corps = corps if reponse.status in (307, 308) else None
            elif reponse.status >= 400:
                raise OSError(f"le site répond {reponse.status}")
            else:
                return url, page
        raise OSError("trop de redirections")

    def regler(self, date, avant, apres):
        """L'en-tête Date est à la seconde près ; chaque réponse resserre l'encadrement de l'écart."""
        with self.verrou:
            bas, haut = date - apres, date + 1 - avant
            if self.ecart and max(bas, self.ecart[0]) <= min(haut, self.ecart[1]):
                bas, haut = max(bas, self.ecart[0]), min(haut, self.ecart[1])
            self.ecart = (bas, haut)

    def maintenant(self):
        """Heure d'OGIA, jamais en avance : une demande partie trop tôt est refusée et coûte près d'une seconde."""
        return time.perf_counter() + (self.ecart[0] if self.ecart else self.depart)

    def caler_horloge(self, jusqua):
        """Vise le changement de seconde du serveur avec un fichier statique : chaque mesure divise l'erreur par deux."""
        for _ in range(6):
            attente = -(time.perf_counter() + sum(self.ecart) / 2) % 1
            if self.maintenant() + attente > jusqua:
                break
            time.sleep(attente)
            self.echanger(f"{OGIA}/favicon.png", methode="HEAD")

    def ogia(self, chemin, donnees=None):
        """Une page d'OGIA. Session expirée : le site répond 200 avec un simple renvoi vers login.php.

        Seules les pages très courtes comptent : l'accueil normal a aussi un lien vers login.php (déconnexion)."""
        url, page = self.demander(f"{OGIA}/{chemin}", donnees)
        if not url.startswith(OGIA) or "connexion.php" in url or "login.php" in url or (len(page) < 500 and "login.php" in page):
            raise SessionPerdue("session OGIA expirée")
        return page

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

    def connexion(self, identifiants=None):
        identifiant, mot_de_passe = identifiants or lire_identifiants()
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
        try:
            self.ogia("etudiant.php")
        except SessionPerdue:
            # Pour le diagnostic : la page reçue, sans les longues suites de caractères (jetons).
            noter(f"Renvoi arrivé sur {arrivee.split('?')[0]} : " + " ".join(re.sub(r"[A-Za-z0-9_+=-]{20,}", "…", renvoi).split())[:600])
            raise Bloque("La connexion a réussi chez keewi mais OGIA ne l'a pas prise en compte.")
        self.session += 1

    def reconnecter(self, session, jusqua):
        """Une seule reconnexion, même si plusieurs fils ont vu la même session expirer."""
        with self.verrou_session:
            if self.blocage:
                raise self.blocage
            if self.session == session:
                try:
                    connexion_tenace(self, jusqua)
                except Exception as e:
                    self.blocage = e
                    raise

    def grille(self, periode):
        return self.ogia(f"semaine.php?periode={periode}")

    def retenir_eleve(self, grilles):
        # Une période déjà remplie n'a plus de créneau libre où lire le numéro : on regarde les deux.
        trouve = re.search(r"(?:inscription|supp)\(\s*'?(\d+)'?\s*,", "".join(grilles))
        if not trouve:
            raise Bloque("Numéro d'élève introuvable : la page des ateliers a changé.")
        self.numero = trouve[1]

    def catalogue(self):
        # Seuls les créneaux libres de la grille sont proposés.
        with ThreadPoolExecutor(4) as fils:
            grilles = dict(zip(PERIODES, fils.map(self.grille, PERIODES)))
            self.retenir_eleve(grilles.values())
            libres = [p + c for p in PERIODES for c in CRENEAUX if re.search(rf"inscription\('\d+','{p + c}'", grilles[p])]
            pages = fils.map(lambda per: self.ogia(f"choix.php?idel={self.numero}&per={per}"), libres)
            return [a for per, page in zip(libres, pages) for a in lire_ateliers(page, per)]

    def inscrire(self, atelier):
        """Rend le message de refus du site, ou une chaîne vide."""
        reponse = self.ogia("sql-fct/insc2sql.php", {"id": atelier["id"], "per": atelier["per"], "idel": self.numero, "action": 1})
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
            jour, heure = position(a["per"])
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


def lire_propositions(identifiants=None):
    site = Site()
    site.connexion(identifiants)
    return site.catalogue()


def choisir():
    liste = lire_propositions()
    if not liste:
        raise Bloque(f"Aucun atelier trouvé pour les périodes {' et '.join(PERIODES)}.")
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
    pause = 5
    while True:
        try:
            site.connexion()
            if not site.numero:
                site.retenir_eleve(map(site.grille, PERIODES))
            return
        except Bloque:
            raise
        except Exception as e:
            noter(f"Connexion à réessayer : {type(e).__name__} {e}")
            if site.maintenant() > jusqua:
                raise
            time.sleep(pause)
            pause = min(pause * 2, 30)


def rester_eveille():
    """Réveillé par une tâche, Windows se rendort après 2 minutes : on l'en empêche jusqu'à la fin du programme."""
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)


def non_inscrits(site, ateliers):
    grilles = {p: site.grille(p) for p in {a["per"][0] for a in ateliers}}
    return [a for a in ateliers if not site.inscrit(grilles[a["per"][0]], a)]


def prendre(site, atelier, fin):
    """Inscrit à un atelier, sans dépendre des autres. Rend la raison de l'échec, ou None."""
    ouverture = OUVERTURE.timestamp()
    attendre(site, ouverture - 4)
    try:
        site.connecter(OGIA, 3)  # connexion prête avant l'ouverture
    except Exception:
        pass  # elle sera rouverte à l'envoi
    attendre(site, ouverture)
    message, controle = "", site.maintenant() + 5
    while site.maintenant() < fin:
        session = site.session
        try:
            message = site.inscrire(atelier)
            noter(f"{atelier['per']} {atelier['titre']} : {message or 'demande envoyée'}")
            complet = re.search(r"complet|plus de place", message, re.I)
            # La grille fait foi : elle dit aussi si une demande coupée en route était passée.
            if not message or complet or site.maintenant() >= controle:
                controle = site.maintenant() + 5
                if not non_inscrits(site, [atelier]):
                    return None
            if complet:
                return message
            # Refus : on insiste les 20 premières secondes, puis plus calmement.
            pause = 5 if not message else 0.5 if site.maintenant() < ouverture + 20 else 3
        except SessionPerdue:
            noter(f"{atelier['per']} : session expirée, reconnexion")
            try:
                site.reconnecter(session, fin)
            except Exception as e:
                return str(e)
            pause = 0
        except Exception as e:  # coupure ou surcharge passagère : inutile de se reconnecter
            message, controle, pause = f"{type(e).__name__} {e}", 0, 1
            noter(f"{atelier['per']} {atelier['titre']} : {message}")
        time.sleep(pause)
    return message or "pas confirmé"


def inscrire(duree=180):
    choix = lire_choix()
    site = Site()
    ouverture = OUVERTURE.timestamp()
    if ouverture - time.time() > 3600:
        raise Bloque(f"L'inscription se lance le {OUVERTURE:%d/%m} dans l'heure qui précède l'ouverture, au plus tôt.")
    if not choix:
        raise Bloque("Aucun choix enregistré : inscrivez-vous à la main à l'ouverture, ou lancez « choisir » puis « inscrire ».")
    rester_eveille()
    fin = max(time.time(), ouverture) + duree
    connexion_tenace(site, fin)  # à 11:55 : s'il y a un blocage, vous avez le temps d'agir
    attendre(site, ouverture - 25)
    restants = choix
    try:
        # La session ouverte est gardée : se reconnecter pour rien risquerait une vérification anti-robot.
        absents = non_inscrits(site, choix)
        if site.maintenant() >= ouverture:  # relance : avant l'ouverture, aucune inscription n'est possible
            restants = absents
        attendre(site, ouverture - 12)
        site.caler_horloge(ouverture - 5)
    except SessionPerdue:
        connexion_tenace(site, fin)
    except Exception as e:
        noter(f"Contrôle avant l'ouverture : {type(e).__name__} {e}")
    with ThreadPoolExecutor(len(choix)) as fils:
        echecs = {a["per"]: raison for a, raison in zip(restants, fils.map(lambda a: prendre(site, a, fin), restants)) if raison}
    restants = [a for a in choix if a["per"] in echecs]
    reussis = [a for a in choix if a not in restants]
    if not restants:
        texte = "Inscriptions confirmées :\n" + resume(reussis)
        noter(texte)
        reste = effacer()
        avertir("Ateliers réservés", texte + ("\n\nÀ supprimer à la main : " + ", ".join(reste) if reste
                                             else "\n\nLe programme, vos identifiants et ses tâches ont été supprimés de ce PC."))
    else:
        texte = ("Réservés :\n" + (resume(reussis) or "aucun") + "\n\nNON réservés, à faire à la main maintenant :\n"
                 + "\n".join(f"{resume([a])} ({echecs[a['per']]})" for a in restants))
        noter(texte)
        avertir("Inscription incomplète", texte)


# ---------- Installation et suppression ----------

def planifier():
    python = pathlib.Path(sys.executable).with_name("pythonw.exe")

    def ps(valeur):  # entre apostrophes pour PowerShell
        return "'" + str(valeur).replace("'", "''") + "'"

    heures = {"choisir": OUVERTURE - dt.timedelta(days=1), "inscrire": OUVERTURE - dt.timedelta(minutes=5)}
    for action, nom in TACHES.items():
        if heures[action] < dt.datetime.now(dt.timezone.utc):
            print(f"L'heure de la tâche « {action} » est passée : lancez « python ateliers.py {action} » vous-même.")
            continue
        quand = heures[action].astimezone().strftime("%Y-%m-%dT%H:%M:%S")
        argument = f'"{PROGRAMME}" {action}'
        script = f"""$ErrorActionPreference = 'Stop'
$a = New-ScheduledTaskAction -Execute {ps(python)} -Argument {ps(argument)} -WorkingDirectory {ps(DOSSIER)}
$t = New-ScheduledTaskTrigger -Once -At '{quand}'
$s = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 23)
Register-ScheduledTask -TaskName '{nom}' -Action $a -Trigger $t -Settings $s -Force | Out-Null"""
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)
        noter(f"Tâche {nom} prévue le {quand}")


def effacer():
    """Supprime tâches et fichiers ; rend la liste de ce qui n'a pas pu l'être."""
    for nom in TACHES.values():
        subprocess.run(["schtasks", "/Delete", "/TN", nom, "/F"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    os.chdir(tempfile.gettempdir())
    # Liste fermée : rien d'autre que les fichiers de ce programme n'est supprimé.
    noms = [SECRET.name, CHOIX.name, JOURNAL.name, PROGRAMME.name, "test_ateliers.py", "__pycache__"]
    communs = ["README.md", ".gitignore", ".git"]
    if all(f.name in noms + communs for f in DOSSIER.iterdir()):
        noms += communs  # dossier partagé avec autre chose : ces fichiers-là peuvent être à un autre projet
    reste = []
    for nom in noms:
        chemin = DOSSIER / nom
        try:
            if chemin.is_dir():
                for f in chemin.rglob("*"):  # Git met ses fichiers en lecture seule
                    os.chmod(f, stat.S_IWRITE)
                shutil.rmtree(chemin)
            elif chemin.exists():
                chemin.unlink()
        except OSError:
            reste.append(str(chemin))
    try:
        DOSSIER.rmdir()  # ne réussit que si le dossier est vide
    except OSError:
        pass
    return reste


def installer():
    print("Identifiants keewi (le mot de passe ne s'affiche pas pendant la saisie).")
    identifiant, mot_de_passe = input("Identifiant : ").strip(), getpass.getpass("Mot de passe : ")
    if not identifiant or not mot_de_passe:
        raise Bloque("Saisie vide : rien n'a été modifié.")
    nombre = len(lire_propositions((identifiant, mot_de_passe)))  # vérifiés avant de remplacer les précédents
    garder_identifiants(identifiant, mot_de_passe)
    noter(f"Identifiants vérifiés, {nombre} propositions lues")
    planifier()
    print("\nInstallé. La fenêtre de choix s'ouvrira le 29/01 à 12:00 (ou lancez « choisir » avant).")


def essai():
    noter(f"Lecture réussie : {len(lire_propositions())} propositions pour les périodes {' et '.join(PERIODES)} (lundi à vendredi). Aucune inscription.")


def tout_effacer():
    reste = effacer()
    if reste:
        sys.exit("À supprimer à la main : " + ", ".join(reste))
    print("Tâches, identifiants et programme supprimés.")


if __name__ == "__main__":
    actions = {"installer": installer, "choisir": choisir, "inscrire": inscrire, "essai": essai, "effacer": tout_effacer}
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action not in actions:
        sys.exit(__doc__)
    if sys.stdout:
        sys.stdout.reconfigure(errors="replace")  # un caractère inaffichable ne doit pas arrêter le programme
    try:
        actions[action]()
    except Exception as e:
        message = str(e) if isinstance(e, Bloque) else f"{type(e).__name__} : {e}"
        noter(f"Arrêt de « {action} » : {message}")
        if not sys.stdout:  # lancé par Windows, sans console
            avertir("Ateliers : action nécessaire", message)
        sys.exit(1)
