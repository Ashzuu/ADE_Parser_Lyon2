import base64
import hashlib
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from bs4 import BeautifulSoup
from icalendar import Calendar, Event
from playwright.sync_api import sync_playwright
from dotenv import load_dotenv

load_dotenv()

# --- CONFIGURATION ---
URL_EDT = os.getenv("CAS_URL")
CAS_USER = os.getenv("CAS_USER")
CAS_PASS = os.getenv("CAS_PASS")
NB_SEMAINES_A_EXTRAIRE = 16  # Nombre de semaines à récupérer à partir d'aujourd'hui
OUTPUT_ICS = os.getenv("OUTPUT_ICS", "mon_edt.ics")
FILTRES_EXCLUSION = ["ICOM - Projets Tutorés"]
RADICALE_URL = os.getenv("RADICALE_URL")
RADICALE_USER = os.getenv("RADICALE_USER")
RADICALE_PASS = os.getenv("RADICALE_PASS")


def parser_semaine_html(html, cal, evenements_vus):
    soup = BeautifulSoup(html, "html.parser")

    # 1. Récupérer les dates de la semaine (Lundi -> Dimanche) avec leur position X réelle
    colonnes_brutes = []
    for label in soup.select(".labelLegend"):
        texte = label.get_text(strip=True)
        # Cherche le motif "Lundi 30/11/2026"
        match_date = re.search(r"(\d{2}/\d{2}/\d{4})", texte)
        if not match_date:
            continue
        date_jour = datetime.strptime(match_date.group(1), "%d/%m/%Y")
        match_left_label = re.search(r"left:\s*(\d+)px", label.get("style", ""))
        left_label = int(match_left_label.group(1)) if match_left_label else None
        colonnes_brutes.append((left_label, date_jour))

    if len(colonnes_brutes) < 5:
        print("Attention : dates de la semaine introuvables.")
        return

    if all(left is not None for left, _ in colonnes_brutes):
        offset_x = colonnes_brutes[0][0]
        colonnes_jours = [(left - offset_x, d) for left, d in colonnes_brutes]
    else:
        colonnes_jours = [(i * 172, d) for i, (_, d) in enumerate(colonnes_brutes)]

    # 2. Parcourir tous les blocs de cours dans #Planning
    planning = soup.select_one("#Planning")
    if not planning:
        return

    for bloc in planning.find_all("div", recursive=False):
        style = bloc.get("style", "")
        match_left = re.search(r"left:\s*(\d+)px", style)
        inner = bloc.select_one("div.eventText")

        if not match_left or not inner:
            continue

        # Déduire le jour à partir de la position X réelle des colonnes (.labelLegend)
        left_px = int(match_left.group(1))
        date_cours = colonnes_jours[0][1]
        for col_left, col_date in colonnes_jours:
            if left_px + 2 >= col_left:
                date_cours = col_date
            else:
                break

        # Extraction propre des lignes du bloc (en ignorant les <br> vides)
        lignes = [
            ligne.strip()
            for ligne in inner.stripped_strings
            if ligne.strip() and not ligne.startswith("http")
        ]

        if len(lignes) < 2:
            continue

        # La première ligne est toujours le titre, la dernière l'horaire
        intitule = lignes[0]
        if any(
            filtre.lower() in intitule.lower() for filtre in FILTRES_EXCLUSION
        ):
            continue
        horaire_str = lignes[-1]

        # Extraction des heures de début et de fin (ex: "09h00 - 12h00")
        match_heure = re.search(
            r"(\d{2})h(\d{2})\s*-\s*(\d{2})h(\d{2})", horaire_str
        )
        if not match_heure:
            continue

        h_deb, m_deb, h_fin, m_fin = map(int, match_heure.groups())
        dt_start = date_cours.replace(hour=h_deb, minute=m_deb)
        dt_end = date_cours.replace(hour=h_fin, minute=m_fin)

        # Identification des champs intermédiaires (Code, Enseignant, Salle)
        details = lignes[1:-1]
        enseignant = "Non précisé"
        salle = "Non précisée"

        if len(details) == 1:
            # Cas typique : seulement la salle (ex: "D.305 PDA")
            salle = details[0]
        elif len(details) == 2:
            # Cas : Enseignant + Salle
            enseignant, salle = details[0], details[1]
        elif len(details) >= 3:
            # Cas complet : Code matière (details[0]), Enseignant (details[1]), Salle (details[2])
            enseignant, salle = details[1], details[2]

        # Clé unique pour éviter les doublons
        cle_unique = f"{dt_start.isoformat()}_{intitule}_{salle}"
        if cle_unique in evenements_vus:
            continue
        evenements_vus.add(cle_unique)

        # Création de l'événement iCalendar
        uid = hashlib.sha256(cle_unique.encode("utf-8")).hexdigest()[:16]
        event = Event()
        event.add("uid", f"{uid}@ade-scrapper")
        event.add("dtstamp", datetime.now(timezone.utc))
        event.add("summary", intitule)
        event.add("location", salle)
        event.add(
            "description", f"Enseignant : {enseignant}\nSalle : {salle}"
        )
        event.add("dtstart", dt_start)
        event.add("dtend", dt_end)
        cal.add_component(event)


def lancer_extraction():
    if not CAS_USER or not CAS_PASS or not URL_EDT:
        raise RuntimeError(
            "Variables d'environnement CAS_USER, CAS_URL et CAS_PASS requises (vérifiez .env)."
        )

    cal = Calendar()
    cal.add("prodid", "-//ADE Extractor Lyon2//FR")
    cal.add("version", "2.0")
    evenements_vus = set()

    with sync_playwright() as p:
        # IMPORTANT : viewport large pour éviter que ADE ne masque des colonnes
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1280, "height": 1200},
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        )
        page = context.new_page()

        print(datetime.now(), " Connexion à ADE via CAS...")
        page.goto(URL_EDT)

        # Gestion de l'authentification CAS
        if "cas" in page.url.lower() or "login" in page.url.lower():
            page.fill('input[name="user"]', CAS_USER)
            page.fill('input[name="password"]', CAS_PASS)
            page.click('input[type="submit"], button[type="submit"]')

            try:
                page.wait_for_url("**/direct/**", timeout=20000)
            except Exception:
                # Si on est toujours sur le CAS, on capture une image pour voir pourquoi
                page.screenshot(path="/repos/persos/ADE_Parser_Lyon2/erreur_cas.png")
                raise Exception(f"Bloqué sur le CAS (URL actuelle : {page.url}). Voir erreur_cas.png")

            if "cas" in page.url.lower() or "login" in page.url.lower():
                message_cas = page.locator("body").inner_text().strip()
                raise RuntimeError(
                    f"Échec de l'authentification CAS ({page.url}) :\n{message_cas[:300]}"
                )

        # Attente que GWT ait fini de dessiner le planning
        try:
            page.locator(".labelLegend").first.wait_for(state="visible", timeout=45000)
            page.locator("#Planning .eventText").first.wait_for(state="attached", timeout=30000)
            page.wait_for_timeout(1500)
        except Exception as e:
            page.screenshot(path="/repos/persos/ADE_Parser_Lyon2/erreur_planning.png", full_page=True)
            with open("/repos/persos/ADE_Parser_Lyon2/erreur_planning.html", "w", encoding="utf-8") as f:
                f.write(page.content())
            raise RuntimeError(f"Grille ADE non chargée (URL : {page.url}). Voir erreur_planning.png") from e
        page.wait_for_timeout(
            1000
        )  # Petite pause de sécurité pour le rendu GWT

        # Extraction de la semaine actuelle
        print("Extraction de la semaine courante...")
        parser_semaine_html(page.content(), cal, evenements_vus)

        # Navigation vers les semaines suivantes en cliquant sur la flèche ">" ou les boutons de semaine
        # Le bouton avec la classe .x-btn-pressed correspond à la semaine active dans la barre du bas
        bouton_suivant = page.locator("button.x-btn-text", has_text=">")
        for i in range(1, NB_SEMAINES_A_EXTRAIRE):
            # Récupère la date actuellement affichée en haut du planning (ex: "30 novembre 2026")
            date_avant = page.locator(".labelLegend").first.inner_text().strip()

            # Cible la flèche ">" de la barre des semaines (le bouton frère suivant le conteneur des semaines)
            bouton_suivant = page.locator("table.x-btn-pressed").last.locator(
                "xpath=ancestor::div[1]/following-sibling::table[1]//button"
            )

            if bouton_suivant.count() == 0:
                print("Bouton semaine suivante introuvable, arrêt.")
                break

            bouton_suivant.click()

            # Attendre dynamiquement que l'en-tête de date change (jusqu'à 15 secondes)
            changement_ok = False
            for _ in range(30):
                page.wait_for_timeout(500)
                date_apres = page.locator(".labelLegend").first.inner_text().strip()
                if date_apres and date_apres != date_avant:
                    changement_ok = True
                    break

            if not changement_ok:
                print(f"Attention : la semaine n'a pas changé après le clic (toujours {date_avant}).")
                break

            # Petite pause pour laisser GWT finir d'injecter les blocs de cours de la nouvelle semaine
            page.wait_for_timeout(1500)
            print(f"Extraction de la semaine : {date_apres}...")
            parser_semaine_html(page.content(), cal, evenements_vus)
        browser.close()

    ics_bytes = cal.to_ical()
    with open(OUTPUT_ICS, "wb") as f:
        f.write(ics_bytes)
    print(f"{datetime.now()} - Terminé ! {len(evenements_vus)} cours exportés dans {OUTPUT_ICS}.")

    envoyer_vers_radicale(ics_bytes)


def envoyer_vers_radicale(ics_bytes):
    """Envoie le calendrier .ics vers le serveur Radicale via HTTP PUT."""
    if not all([RADICALE_URL, RADICALE_USER, RADICALE_PASS]):
        print(
            "Envoi Radicale ignoré : RADICALE_URL, RADICALE_USER ou RADICALE_PASS non défini."
        )
        return

    credentials = f"{RADICALE_USER}:{RADICALE_PASS}".encode("utf-8")
    auth_header = base64.b64encode(credentials).decode("ascii")

    req = urllib.request.Request(
        RADICALE_URL,
        data=ics_bytes,
        method="PUT",
        headers={
            "Content-Type": "text/calendar; charset=utf-8",
            "Authorization": f"Basic {auth_header}",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(
                f"{datetime.now()} | Calendrier envoyé vers Radicale avec succès (HTTP {resp.status})."
            )
    except urllib.error.HTTPError as e:
        details = e.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(
            f"Erreur HTTP lors de l'envoi vers Radicale ({e.code} {e.reason}) : {details}"
        ) from e
    except urllib.error.URLError as e:
        raise RuntimeError(
            f"Impossible de joindre le serveur Radicale : {e.reason}"
        ) from e


if __name__ == "__main__":
    lancer_extraction()