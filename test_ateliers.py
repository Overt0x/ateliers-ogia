"""python test_ateliers.py : tout le parcours sur un faux site local, sans toucher au vrai ni à Windows."""
import datetime as dt
import email.utils
import http.server
import json
import pathlib
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse

ICI = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True

ETAT = {"ouverture": 0.0, "inscrits": set(), "complet": set(), "demandes": 0, "sessions": 0, "valide": True, "pannes": 0, "pannes_connexion": 0, "lent": None, "apercu": False}
DECALAGE = 7.37  # secondes d'avance du serveur sur le PC
CARTE = ('<a id="{id}" class="item ins_sel " onClick="inscription2(\'7\',\'{per}\',{id},1)"><div><div class="content"><div class="{id} header">Atelier &#039;{id}&#039;</div>'
         '<div class="description" style="x">Prof {id}</div><div class="ui label infolab" data-content="Cet atelier dure {h} Heure"></div></div></div></a>')
OFFRE = {"B": [(545, 1)], "D": [(606, 1), (159, 1)], "G": [(463, 2)], "H": [(479, 1)], "K": [(999, 1)], "N": [(888, 1)]}


class Faux(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # connexions gardées, comme le vrai site

    def log_message(self, *a):
        pass

    def date_time_string(self, timestamp=None):
        return email.utils.formatdate(time.time() + DECALAGE, usegmt=True)

    def repondre(self, corps, code=200, entetes=()):
        self.send_response(code)
        for k, v in entetes:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(corps.encode())))
        self.end_headers()
        self.wfile.write(corps.encode())

    def traiter(self):
        url = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        taille = int(self.headers.get("Content-Length") or 0)
        donnees = dict(urllib.parse.parse_qsl(self.rfile.read(taille).decode()))
        connecte = "session=ok" in self.headers.get("Cookie", "")
        if url.path == "/api/":
            if ETAT["pannes_connexion"]:
                ETAT["pannes_connexion"] -= 1
                return self.repondre("surcharge", 503)
            if (donnees.get("login"), donnees.get("pass")) != ("essai", "secret é"):
                return self.repondre(json.dumps({"error": True}))
            ETAT["sessions"] += 1
            ETAT["valide"] = True
            return self.repondre(json.dumps({"error": False}), entetes=[("Set-Cookie", "session=ok; Path=/")])
        if url.path == "/sso-login.php":
            return self.repondre("<script>location.replace('/etudiant.php')</script>" if "fresh" in q else "formulaire")
        if not connecte:
            return self.repondre("", 302, [("Location", "/sso-login.php?ext=ogia")])
        if not ETAT["valide"]:  # réponse réelle d'OGIA quand la session a expiré
            if url.path == "/etudiant.php":
                return self.repondre('<meta http-equiv="refresh" content="0; URL=login.php?exp=1">')
            return self.repondre('<script> window.location.href = "login.php?exp=1";</script>')
        if url.path == "/semaine.php":
            p = q["periode"]
            cases = "".join(f"<i onClick=\"view({i},'{per}')\"></i>" if per[0] == p else "" for i, per in ETAT["inscrits"])
            cases += "".join(f"<i onClick=\"inscription('7','{p}{c}',1)\"></i>" for c in OFFRE if not any(per == p + c for _, per in ETAT["inscrits"]))
            if ETAT["apercu"]:  # la grille cite des ateliers sans que l'élève y soit inscrit
                cases += f"<i onClick=\"view(545,'{p}B')\"></i><i onClick=\"view(606,'{p}D')\"></i><i onClick=\"view(159,'{p}D')\"></i>"
            return self.repondre(cases)
        if url.path == "/choix.php":
            per = q["per"]
            return self.repondre('<div class="ui blue label" style="a">Aide</div>' + "".join(CARTE.format(id=i, per=per, h=h) for i, h in OFFRE.get(per[1], [])))
        if url.path == "/sql-fct/insc2sql.php":
            ETAT["demandes"] += 1
            arrivee = time.time() + DECALAGE
            time.sleep(3 if donnees["per"] == ETAT["lent"] else 0.37)  # lenteur mesurée sur le vrai site
            if ETAT["pannes"] > 0:
                ETAT["pannes"] -= 1
                return self.repondre("surcharge", 503)
            if arrivee < ETAT["ouverture"]:
                ETAT["trop_tot"] = ETAT.get("trop_tot", 0) + 1
                return self.repondre("x@@@Les inscriptions ne sont pas ouvertes")
            if donnees["id"] in ETAT["complet"]:
                return self.repondre("x@@@Atelier complet")
            ETAT["inscrits"].add((donnees["id"], donnees["per"]))
            ETAT.setdefault("arrivees", {})[donnees["per"]] = arrivee - ETAT["ouverture"]
            return self.repondre("ok")
        # Connecté, l'accueil contient lui aussi un renvoi vers login.php : le bouton de déconnexion.
        return self.repondre('<script>function quitter() { window.location.href = "login.php?exp=1"; }</script>' + "<p>accueil</p>" * 200)

    do_GET = do_POST = traiter


serveur = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Faux)
threading.Thread(target=serveur.serve_forever, daemon=True).start()
adresse = f"http://127.0.0.1:{serveur.server_port}"

with tempfile.TemporaryDirectory() as tmp:
    copie = pathlib.Path(tmp) / "ateliers-ogia"
    copie.mkdir()
    for nom in ("ateliers.py", "test_ateliers.py"):
        shutil.copy(ICI / nom, copie / nom)
    sys.path.insert(0, str(copie))
    import ateliers as a

    assert a.DOSSIER == copie.resolve(), "l'essai doit porter sur la copie, jamais sur le projet"
    a.SSO = a.OGIA = adresse
    messages, commandes = [], []
    a.avertir = lambda titre, texte: messages.append((titre, texte))
    a.subprocess.run = lambda cmd, **k: commandes.append(cmd)

    a.garder_identifiants("essai", "secret é")
    assert b"secret" not in a.SECRET.read_bytes() and a.lire_identifiants() == ["essai", "secret é"], "mot de passe chiffré"

    site = a.Site()
    site.connexion()
    liste = site.catalogue()
    assert {x["per"][0] for x in liste} == {"5", "6"} and {"999", "888"} <= {x["id"] for x in liste}, "jeudi et vendredi inclus"
    assert liste[0]["titre"] == "Atelier '545'" and liste[0]["prof"] == "Prof 545"

    # L'heure du serveur : précise, jamais en avance, insensible à une correction de l'horloge du PC.
    site.caler_horloge(float("inf"))
    erreur = site.maintenant() - (time.time() + DECALAGE)
    print(f"Erreur sur l'heure du serveur : {erreur * 1000:.0f} ms")
    assert -0.1 < erreur <= 0.005
    vraie_heure, time.time = time.time, lambda: vraie_heure() + 3
    assert abs(site.maintenant() - (vraie_heure() + DECALAGE) - erreur) < 0.02
    time.time = vraie_heure

    def prendre(per, ident):
        return next(x for x in liste if x["per"] == per and x["id"] == ident)

    bons = [prendre("5B", "545"), prendre("5D", "606"), prendre("6B", "545"), prendre("6D", "159")]
    assert a.verifier(bons) is None
    assert "cochez" in a.verifier(bons[:3]), "moins de 2 sur une période"
    plus = [prendre("5G", "463"), prendre("5K", "999")]
    assert a.verifier(bons + plus) is None, "4 par période acceptés"
    assert "cochez" in a.verifier(bons + plus + [prendre("5N", "888")]), "5 refusés"
    assert a.creneau("5K") == "Jeudi 16h55" and a.creneau("5N") == "Vendredi 16h55"
    long_du_soir = {"per": "5C", "heures": 2}
    assert a.verifier([long_du_soir, prendre("5D", "606"), *bons[2:]]) is None, "un atelier du soir ne déborde pas sur le lendemain"
    assert "chevauchent" in a.verifier([prendre("5G", "463"), prendre("5H", "479"), *bons[2:]])

    # La fenêtre : cocher quatre cases et enregistrer.
    def cocher(racine, cases, enregistrer):
        for coche, x in cases:
            coche.set(x in bons)
        racine.update_idletasks()
        assert racine.winfo_reqheight() <= racine.winfo_screenheight(), "le bouton reste à l'écran"
        racine.after(200, enregistrer)

    assert a.fenetre(liste, [], cocher) == bons

    def relancer(dans=2, **etat):
        ETAT.update(inscrits=set(), complet=set(), ouverture=time.time() + DECALAGE + dans, sessions=0, valide=True, pannes=0,
                    pannes_connexion=0, lent=None, apercu=False, arrivees={}, demandes=0, trop_tot=0)
        ETAT.update(etat)
        a.OUVERTURE = dt.datetime.fromtimestamp(ETAT["ouverture"], dt.timezone.utc)

    # Refus d'abord : un atelier complet, le programme reste.
    a.CHOIX.write_text(json.dumps(bons), encoding="utf-8")
    relancer(complet={"159"})
    a.inscrire(duree=6)
    assert messages[-1][0] == "Inscription incomplète" and "Atelier complet" in messages[-1][1]
    assert len(ETAT["inscrits"]) == 3 and a.SECRET.exists() and not commandes

    attendu = {(x["id"], x["per"]) for x in bons}
    vrai_effacer, a.effacer = a.effacer, lambda: []

    # Session qui expire juste avant l'ouverture : reconnexion, puis inscription.
    relancer()
    threading.Timer(1.5, lambda: ETAT.update(valide=False)).start()
    a.inscrire(duree=15)
    assert ETAT["inscrits"] == attendu and ETAT["sessions"] == 2, "reconnexion après expiration"

    # Serveur surchargé à l'ouverture : on insiste, sans nouvelle connexion.
    relancer(pannes=5)
    a.inscrire(duree=15)
    assert ETAT["inscrits"] == attendu and ETAT["sessions"] == 1, "surcharge passagère"

    # Un atelier dont la réponse traîne ne retarde pas les autres, même refusés une première fois.
    relancer(lent="5B", pannes=3)
    a.inscrire(duree=15)
    assert ETAT["inscrits"] == attendu and max(v for k, v in ETAT["arrivees"].items() if k != "5B") < 2.5, ETAT["arrivees"]

    # Lancé en retard, réseau pas encore prêt : on insiste.
    relancer(dans=-60, pannes_connexion=1)
    a.inscrire(duree=15)
    assert ETAT["inscrits"] == attendu, "premier échec de connexion après l'ouverture"

    # Journal inaccessible : l'inscription continue.
    vrai_journal, a.JOURNAL = a.JOURNAL, copie
    relancer()
    a.inscrire(duree=8)
    assert ETAT["inscrits"] == attendu
    a.JOURNAL = vrai_journal

    # La grille cite les ateliers avant l'ouverture : ce n'est pas une inscription, les demandes partent quand même.
    relancer(apercu=True)
    a.inscrire(duree=8)
    assert ETAT["inscrits"] == attendu

    # Relance alors que tout est déjà fait : aucune demande.
    relancer(dans=-60, inscrits=set(attendu))
    a.inscrire(duree=5)
    assert ETAT["demandes"] == 0 and messages[-1][0] == "Ateliers réservés"

    # Saisie vide : les identifiants enregistrés ne bougent pas.
    import builtins
    avant, vraie_saisie = a.SECRET.read_bytes(), builtins.input
    builtins.input, a.getpass.getpass = (lambda _: ""), (lambda _: "")
    try:
        a.installer()
        raise AssertionError("saisie vide acceptée")
    except a.Bloque:
        pass
    # Coupure pendant l'installation : les anciens identifiants restent.
    builtins.input, a.getpass.getpass = (lambda _: "essai"), (lambda _: "faux")
    relancer(pannes_connexion=1)
    try:
        a.installer()
        raise AssertionError("installation acceptée sans vérification")
    except OSError:
        pass
    builtins.input = vraie_saisie
    assert a.SECRET.read_bytes() == avant

    # Réussite : tout est inscrit à l'ouverture, puis tout est supprimé.
    a.effacer = vrai_effacer
    relancer()
    (copie / "fichier-a-moi.txt").write_text("à garder")
    (copie / ".git").mkdir()
    (copie / "README.md").write_text("un autre projet")
    a.inscrire(duree=8)
    assert ETAT["inscrits"] == attendu
    retard = max(ETAT["arrivees"].values())
    print(f"Dernière demande reçue {retard * 1000:.0f} ms après l'ouverture, {ETAT['trop_tot']} partie trop tôt")
    assert retard < 1.5 and not ETAT["trop_tot"]
    assert messages[-1][0] == "Ateliers réservés"
    assert [c[3] for c in commandes] == list(a.TACHES.values()), "les deux tâches Windows sont supprimées"
    assert {p.name for p in copie.iterdir()} == {"fichier-a-moi.txt", ".git", "README.md"}, "rien d'étranger au programme n'est supprimé"

    # Dossier réservé au programme : il disparaît entièrement, dépôt Git compris.
    (copie / "fichier-a-moi.txt").unlink()
    objet = copie / ".git" / "objet"
    objet.write_text("x")
    objet.chmod(0o444)
    with a.SECRET.open("wb"):  # fichier tenu par un autre programme : il faut le dire
        try:
            a.tout_effacer()
            raise AssertionError("suppression incomplète passée sous silence")
        except SystemExit as e:
            assert "identifiants.bin" in str(e)
    assert a.effacer() == [] and not copie.exists()

serveur.shutdown()
print("OK : choix, chevauchements, jeudi et vendredi inclus, inscription à l'heure, refus signalé, session expirée, surcharge, suppression limitée au programme.")
