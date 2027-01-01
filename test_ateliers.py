"""python test_ateliers.py : tout le parcours sur un faux site local, sans toucher au vrai ni à Windows."""
import datetime as dt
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

ETAT = {"ouverture": 0.0, "inscrits": set(), "complet": set(), "demandes": 0, "sessions": 0}
CARTE = ('<a id="{id}" class="item ins_sel " onClick="inscription2(\'7\',\'{per}\',{id},1)"><div><div class="content"><div class="{id} header">Atelier &#039;{id}&#039;</div>'
         '<div class="description" style="x">Prof {id}</div><div class="ui label infolab" data-content="Cet atelier dure {h} Heure"></div></div></div></a>')
OFFRE = {"B": [(545, 1)], "D": [(606, 1), (159, 1)], "G": [(463, 2)], "H": [(479, 1)], "K": [(999, 1)], "N": [(888, 1)]}


class Faux(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def repondre(self, corps, code=200, entetes=()):
        self.send_response(code)
        for k, v in entetes:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(corps.encode())

    def traiter(self):
        url = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        taille = int(self.headers.get("Content-Length") or 0)
        donnees = dict(urllib.parse.parse_qsl(self.rfile.read(taille).decode()))
        connecte = "session=ok" in self.headers.get("Cookie", "")
        if url.path == "/api/":
            if (donnees.get("login"), donnees.get("pass")) != ("essai", "secret é"):
                return self.repondre(json.dumps({"error": True}))
            ETAT["sessions"] += 1
            return self.repondre(json.dumps({"error": False}), entetes=[("Set-Cookie", "session=ok; Path=/")])
        if url.path == "/sso-login.php":
            return self.repondre("<script>location.replace('/etudiant.php')</script>" if "fresh" in q else "formulaire")
        if not connecte:
            return self.repondre("", 302, [("Location", "/sso-login.php?ext=ogia")])
        if url.path == "/semaine.php":
            p = q["periode"]
            cases = "".join(f"<i onClick=\"view({i},'{per}')\"></i>" if per[0] == p else "" for i, per in ETAT["inscrits"])
            cases += "".join(f"<i onClick=\"inscription('7','{p}{c}',1)\"></i>" for c in OFFRE if not any(per == p + c for _, per in ETAT["inscrits"]))
            return self.repondre(cases)
        if url.path == "/choix.php":
            per = q["per"]
            return self.repondre('<div class="ui blue label" style="a">Aide</div>' + "".join(CARTE.format(id=i, per=per, h=h) for i, h in OFFRE.get(per[1], [])))
        if url.path == "/sql-fct/insc2sql.php":
            ETAT["demandes"] += 1
            if time.time() < ETAT["ouverture"]:
                return self.repondre("x@@@Les inscriptions ne sont pas ouvertes")
            if donnees["id"] in ETAT["complet"]:
                return self.repondre("x@@@Atelier complet")
            ETAT["inscrits"].add((donnees["id"], donnees["per"]))
            return self.repondre("ok")
        return self.repondre("accueil")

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
    liste = site.catalogue(site.eleve())
    assert {x["per"][0] for x in liste} == {"5", "6"} and {"999", "888"} <= {x["id"] for x in liste}, "jeudi et vendredi inclus"
    assert liste[0]["titre"] == "Atelier '545'" and liste[0]["prof"] == "Prof 545" and liste[0]["categorie"] == "Aide"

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

    # Refus d'abord : un atelier complet, le programme reste.
    a.CHOIX.write_text(json.dumps(bons), encoding="utf-8")
    ETAT["complet"] = {"159"}
    ETAT["ouverture"] = time.time() + 4
    a.OUVERTURE = dt.datetime.fromtimestamp(ETAT["ouverture"], dt.timezone.utc)
    a.inscrire(duree=6)
    assert messages[-1][0] == "Inscription incomplète" and "Atelier complet" in messages[-1][1]
    assert len(ETAT["inscrits"]) == 3 and a.SECRET.exists() and not commandes

    # Réussite : tout est inscrit à l'ouverture, puis tout est supprimé.
    ETAT.update(inscrits=set(), complet=set(), ouverture=time.time() + 4)
    a.OUVERTURE = dt.datetime.fromtimestamp(ETAT["ouverture"], dt.timezone.utc)
    (copie / "fichier-a-moi.txt").write_text("à garder")
    a.inscrire(duree=8)
    assert ETAT["inscrits"] == {(x["id"], x["per"]) for x in bons}
    assert messages[-1][0] == "Ateliers réservés"
    assert [c[3] for c in commandes] == list(a.TACHES.values()), "les deux tâches Windows sont supprimées"
    assert [p.name for p in copie.iterdir()] == ["fichier-a-moi.txt"], "seuls les fichiers du programme sont supprimés"

serveur.shutdown()
print("OK : choix, chevauchements, jeudi et vendredi inclus, inscription à l'heure, refus signalé, suppression limitée au programme.")
