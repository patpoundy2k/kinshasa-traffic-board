#!/usr/bin/env python3
"""
Kinshasa Traffic Board — static site generator.

Fetches the real road geometry for Kinshasa's main arteries from
OpenStreetMap via the Overpass API, merges it with the curated roadworks
list (researched from Congolese press, each item carrying its source and
date), and writes:

  - data/board.json              (arteries GeoJSON + roadworks + metadata)
  - index.html                   (rendered from templates/index.template.html
                                  with the same data baked in, so search
                                  engines and AI crawlers see real content
                                  without running JavaScript)
  - sitemap.xml                  (lastmod refreshed)

Live data that does NOT need this generator (fetched by the browser at
view time, keyless): weather from Open-Meteo.
Crowd reports on the public site are stored per-visitor in localStorage
(a static page cannot share them); shared live reporting lives in the app.

Uses only the Python 3 standard library so it runs unattended anywhere,
including GitHub Actions.

Usage:
  python3 scripts/build.py [--skip-overpass]
    --skip-overpass   Reuse the geometry already in data/board.json
                      (offline rebuild of the page only).
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "data" / "board.json"
TEMPLATE_FILE = ROOT / "templates" / "index.template.html"
INDEX_FILE = ROOT / "index.html"
SITEMAP_FILE = ROOT / "sitemap.xml"

OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
]
USER_AGENT = "KinshasaTrafficBoard/1.0 (static site build; contact: patpoundy2kb@gmail.com)"

# Kinshasa bounding box (south, west, north, east) — generous, covers
# Ndjili airport in the east and the Matadi road leaving to the southwest.
BBOX = "-4.50,15.10,-4.20,15.60"

# The main arteries. "osm_name_regex" matches how the road is named in
# OpenStreetMap; "peak" is a 0..1 weight for how jam-prone the artery is
# at peak hours (used by the page's *typical* congestion model — it is a
# pattern model, never live data, and the page labels it as such).
ARTERIES = [
    {
        "id": "bd-30-juin",
        "name": "Boulevard du 30 Juin",
        "osm_name_regex": "30 Juin",
        "zones_fr": "Gombe — centre-ville, ministères et ambassades",
        "zones_en": "Gombe — downtown, ministries and embassies",
        "peak": 0.85,
    },
    {
        "id": "bd-tshatshi",
        "name": "Boulevard du Colonel Tshatshi",
        "osm_name_regex": "(Boulevard|Avenue) du Colonel Tshatshi",
        "zones_fr": "Gombe — boulevard du fleuve, Présidence et Primature",
        "zones_en": "Gombe — riverfront boulevard, Presidency and Prime Minister's office",
        "peak": 0.65,
    },
    {
        "id": "bd-lumumba",
        "name": "Boulevard Lumumba",
        "osm_name_regex": "Lumumba",
        "zones_fr": "Limete, Kingabwa, Masina — axe est vers l'aéroport de Ndjili",
        "zones_en": "Limete, Kingabwa, Masina — eastern axis toward Ndjili Airport",
        "peak": 0.95,
    },
    {
        "id": "rn1-matadi",
        "name": "RN1 — Route de Matadi",
        "osm_name_regex": "Matadi|^N1$|Nationale 1",
        "zones_fr": "Ngaliema, Selembao — sortie sud-ouest vers Matadi",
        "zones_en": "Ngaliema, Selembao — southwest exit toward Matadi",
        "peak": 0.8,
    },
    {
        "id": "av-nguma",
        "name": "Avenue Nguma",
        "osm_name_regex": "Avenue Nguma",
        "zones_fr": "Ngaliema — axe nord-sud principal de la commune",
        "zones_en": "Ngaliema — the commune's main north–south axis",
        "peak": 0.85,
    },
    {
        "id": "av-mondjiba",
        "name": "Avenue Colonel Mondjiba",
        "osm_name_regex": "Mondjiba",
        "zones_fr": "Kintambo, Ngaliema — axe ouest vers Gombe",
        "zones_en": "Kintambo, Ngaliema — western axis toward Gombe",
        "peak": 0.8,
    },
    {
        "id": "av-tourisme",
        "name": "Avenue du Tourisme",
        "osm_name_regex": "Avenue du Tourisme",
        "zones_fr": "Gombe, Ngaliema — route du fleuve vers l'ouest et les rapides",
        "zones_en": "Gombe, Ngaliema — river road west toward the rapids",
        "peak": 0.65,
    },
    {
        "id": "av-liberation",
        "name": "Avenue de la Libération (ex-24 Novembre)",
        "osm_name_regex": "Libération|24 Novembre",
        "zones_fr": "Kasa-Vubu, Ngiri-Ngiri, Bandalungwa — axe nord-sud",
        "zones_en": "Kasa-Vubu, Ngiri-Ngiri, Bandalungwa — north–south axis",
        "peak": 0.9,
    },
    {
        "id": "av-elengesa-bypass",
        "name": "Avenue Elengesa / By-Pass",
        "osm_name_regex": "Elengesa|By-Pass|Bypass",
        "zones_fr": "Mont Ngafula, Makala, Ngaba — rocade sud",
        "zones_en": "Mont Ngafula, Makala, Ngaba — southern bypass",
        "peak": 0.75,
    },
    {
        "id": "poids-lourds",
        "name": "Route des Poids Lourds",
        "osm_name_regex": "Poids Lourd",
        "zones_fr": "Limete, Kingabwa — desserte portuaire et industrielle",
        "zones_en": "Limete, Kingabwa — port and industrial access",
        "peak": 0.7,
    },
    {
        "id": "bd-sendwe",
        "name": "Boulevard Sendwe",
        "osm_name_regex": "Sendwe",
        "zones_fr": "Kalamu, Kasa-Vubu — stade des Martyrs",
        "zones_en": "Kalamu, Kasa-Vubu — Martyrs Stadium area",
        "peak": 0.85,
    },
    {
        "id": "av-victoire",
        "name": "Avenue de la Victoire",
        "osm_name_regex": "Avenue de la Victoire",
        "zones_fr": "Kasa-Vubu, Kalamu — à partir du Rond-Point Victoire",
        "zones_en": "Kasa-Vubu, Kalamu — from Rond-Point Victoire",
        "peak": 0.9,
    },
    {
        "id": "bd-triomphal",
        "name": "Boulevard Triomphal",
        "osm_name_regex": "Triomphal",
        "zones_fr": "Kasa-Vubu, Lingwala — Palais du Peuple",
        "zones_en": "Kasa-Vubu, Lingwala — Palais du Peuple",
        "peak": 0.8,
    },
    {
        "id": "av-huileries",
        "name": "Avenue des Huileries (Démocratie)",
        "osm_name_regex": "Avenue des Huileries",
        "zones_fr": "Lingwala, Kinshasa — axe nord-sud, du Rond-Point Mandela vers Kasa-Vubu",
        "zones_en": "Lingwala, Kinshasa — north–south axis, from Rond-Point Mandela toward Kasa-Vubu",
        "peak": 0.85,
    },
    {
        "id": "av-universite",
        "name": "Avenue de l'Université",
        "osm_name_regex": "Université",
        "zones_fr": "Lemba, Ngaba — Université de Kinshasa (UNIKIN)",
        "zones_en": "Lemba, Ngaba — University of Kinshasa (UNIKIN)",
        "peak": 0.75,
    },
    {
        "id": "av-kasa-vubu",
        "name": "Avenue Kasa-Vubu",
        "osm_name_regex": "Kasa-Vubu",
        "zones_fr": "Kasa-Vubu, Ngiri-Ngiri, Bandalungwa",
        "zones_en": "Kasa-Vubu, Ngiri-Ngiri, Bandalungwa",
        "peak": 0.8,
    },
]

# Roadworks/alerts researched from Congolese press. Each item carries
# its source and date and is labelled "reported" — never presented as
# live sensor data. Points are approximate locations for map pins.
# Updated 2027-01-01: December 2026 items first; November 2026 items
# whose announced period elapsed are marked finished/unconfirmed with
# valid_until, never left as "En cours". Keep this list current: when
# an announced duration ends, verify and update the status.
ROADWORKS = [
    {
        "id": "inondations-fin-decembre",
        "status": "degraded",
        "title_fr": "Inondations de fin décembre — bilan et axes touchés",
        "title_en": "Late-December flooding — toll and affected roads",
        "detail_fr": "Pluies des nuits du 20 au 24 décembre 2026 : inondations et glissements dans plusieurs communes (Matadi-Kibala/Mont-Ngafula, Binza Pompage, pont Makelele submergé, av. du 24 Novembre et Kasa-Vubu dès la place Molaert, Matonge). Bilan rapporté le 30 décembre : 123 morts et 8 disparus. La METTELSAT prévoit des pluies supérieures à la normale de décembre 2026 à février 2027 : prudence sur les axes bas.",
        "detail_en": "Rain on the nights of 20-24 December 2026: flooding and landslides in several communes (Matadi-Kibala/Mont-Ngafula, Binza Pompage, Makelele bridge submerged, 24 Novembre and Kasa-Vubu avenues from Place Molaert, Matonge). Toll reported 30 December: 123 dead and 8 missing. METTELSAT forecasts above-normal rain from December 2026 to February 2027: take care on low-lying roads.",
        "source": "Le Potentiel",
        "source_url": "https://lepotentiel.cd/2026/12/30/kinshasa-le-bilan-des-inondations-salourdit-a-123-morts-et-8-disparus-judith-suminwa-mobilise-le-gouvernement/",
        "date": "2026-12-30",
        "valid_until": "2027-02-28",
        "points": [[-4.335, 15.315]],
    },
    {
        "id": "embouteillages-29-decembre",
        "status": "degraded",
        "title_fr": "Embouteillages persistants — Kingasani et boulevard Sendwe",
        "title_en": "Persistent jams — Kingasani and Sendwe Boulevard",
        "detail_fr": "Le 29 décembre 2026, de gros embouteillages persistaient malgré les mesures annoncées, notamment de Kingasani vers le Quartier 1 (marché de la Liberté, Bitabe, Tshangu) et sur le boulevard Sendwe du pont Cabu vers Cohydro.",
        "detail_en": "On 29 December 2026, heavy jams persisted despite the announced measures, notably from Kingasani toward Quartier 1 (Marche de la Liberte, Bitabe, Tshangu) and on Sendwe Boulevard from Pont Cabu toward Cohydro.",
        "source": "Cable.CD",
        "source_url": "https://www.cable.cd/2026/12/29/societe/kinshasa-trois-jours-du-nouvel-les-embouteillages-persistent-malgre-les-mesures-annoncees-par-lhotel",
        "date": "2026-12-29",
        "valid_until": "2027-01-05",
        "points": [[-4.382, 15.385]],
    },
    {
        "id": "travaux-extreme-urgence",
        "status": "active",
        "title_fr": "Travaux d'extrême urgence après les inondations",
        "title_en": "Extreme-urgency works after the flooding",
        "detail_fr": "Coordination des travaux d'extrême urgence lancée le 26 décembre 2026 pour protéger les infrastructures après les inondations (OVD, Office des routes, FONER, génie militaire, RVF). La liste des axes concernés n'a pas été publiée dans l'article.",
        "detail_en": "Coordination of extreme-urgency works launched 26 December 2026 to protect infrastructure after the flooding (OVD, Office des Routes, FONER, military engineers, RVF). The list of roads concerned was not published in the article.",
        "source": "Infos27",
        "source_url": "https://infos27.cd/2026/12/27/kinshasa-lancement-des-travaux-dextreme-urgence-pour-proteger-les-infrastructures/",
        "date": "2026-12-27",
        "points": [[-4.322, 15.311]],
    },
    {
        "id": "rocades-inspection-decembre",
        "status": "progressing",
        "title_fr": "Rocades de Kinshasa — 42 km asphaltés sur 73 km",
        "title_en": "Kinshasa ring roads (rocades) — 42 of 73 km asphalted",
        "detail_fr": "Inspection présidentielle le 22 décembre 2026 des rocades Sud-Est et Sud-Ouest : 42 km asphaltés sur 73 km. Ouverture d'un premier tronçon Sud-Est prévue en 2027 ; achèvement de l'ensemble fin 2027/début 2028 selon l'ACGT.",
        "detail_en": "Presidential inspection on 22 December 2026 of the South-East and South-West ring roads: 42 of 73 km asphalted. A first South-East section is planned to open in 2027; full completion end of 2027/early 2028 according to ACGT.",
        "source": "ACGT",
        "source_url": "https://acgt.cd/2026/12/22/rocades-de-kinshasa-le-president-de-la-republique-inspecte-les-travaux-a-un-an-de-leur-livraison/",
        "date": "2026-12-22",
        "points": [[-4.43, 15.36]],
    },
    {
        "id": "carrefours-67",
        "status": "active",
        "title_fr": "67 carrefours sensibles réorganisés",
        "title_en": "67 sensitive junctions reorganised",
        "detail_fr": "Réorganisation de 67 carrefours sensibles annoncée les 18-19 décembre 2026 : équipes mixtes de la PNC en rotation, redéploiement de la Brigade d'appui à la régulation routière, déplacement d'arrêts de bus et de marchés pirates, interdiction du stationnement prolongé des camions. La liste des carrefours n'a pas été publiée.",
        "detail_en": "Reorganisation of 67 sensitive junctions announced 18-19 December 2026: mixed PNC teams in rotation, redeployment of the road-regulation support brigade, relocation of bus stops and informal markets, ban on prolonged truck parking. The junction list was not published.",
        "source": "MediaCongo",
        "source_url": "https://www.mediacongo.net/article-actualite-170825_daniel_bumba_ordonne_la_delocalisation_des_arrets_de_bus_et_la_reorganisation_de_67_carrefours_pour_fluidifier_la_circulation.html",
        "date": "2026-12-19",
        "points": [[-4.322, 15.311]],
    },
    {
        "id": "kasa-vubu-bandalungwa",
        "status": "active",
        "title_fr": "Avenue Kasa-Vubu — travaux lancés à Bandalungwa",
        "title_en": "Kasa-Vubu Avenue — works launched in Bandalungwa",
        "detail_fr": "Travaux lancés le 17 décembre 2026 sur l'avenue Kasa-Vubu à Bandalungwa (2 150 m, du pont Makelele au rond-point Moulaert, entreprise Safrimex) pour limiter les inondations, avec drainage vers Basoko/Makelele. Durée non annoncée ; aucune fermeture ni déviation signalée dans l'article.",
        "detail_en": "Works launched 17 December 2026 on Kasa-Vubu Avenue in Bandalungwa (2,150 m, from Pont Makelele to Rond-point Moulaert, contractor Safrimex) to limit flooding, with drainage toward Basoko/Makelele. Duration not announced; no closure or diversion reported in the article.",
        "source": "Congo Inter",
        "source_url": "https://congointer.info/2026/12/18/kinshasa-debut-des-travaux-sur-lavenue-kasa-vubu-pour-limiter-les-inondations-a-bandalungwa/amp/",
        "date": "2026-12-18",
        "points": [[-4.338, 15.302]],
    },
    {
        "id": "kianza-ngaba",
        "status": "unconfirmed",
        "title_fr": "Avenue Kianza (Ngaba) — remise en circulation annoncée le 21 décembre",
        "title_en": "Kianza Avenue (Ngaba) — reopening announced for 21 December",
        "detail_fr": "Après une inspection le 17 décembre 2026, la remise en circulation de l'avenue Kianza à Ngaba (2,6 km, OVD) a été annoncée pour le 21 décembre. Aucune confirmation de la réouverture effective n'a été retrouvée dans la presse au 1er janvier 2027.",
        "detail_en": "After an inspection on 17 December 2026, the reopening of Kianza Avenue in Ngaba (2.6 km, OVD) was announced for 21 December. No confirmation that it actually reopened was found in the press as of 1 January 2027.",
        "source": "Infos27",
        "source_url": "https://infos27.cd/2026/12/17/infrastructures-routieres-john-banza-lunda-annonce-la-remise-en-circulation-de-lavenue-kianza/",
        "date": "2026-12-17",
        "points": [[-4.36, 15.325]],
    },
    {
        "id": "renaissance-kisenso",
        "status": "active",
        "title_fr": "Avenue Renaissance (Kisenso) — bitumage relancé",
        "title_en": "Renaissance Avenue (Kisenso) — asphalting relaunched",
        "detail_fr": "Relance le 2 décembre 2026 des travaux de bitumage de l'avenue Renaissance à Kisenso (4,311 km), à l'arrêt depuis 2019. Durée non annoncée.",
        "detail_en": "Asphalting works on Renaissance Avenue in Kisenso (4.311 km), stalled since 2019, were relaunched on 2 December 2026. Duration not announced.",
        "source": "Beto.cd",
        "source_url": "https://beto.cd/kinshasa-john-banza-relance-les-travaux-de-bitumage-de-lavenue-renaissance-a-kisenso-a-larret-depuis-2019/",
        "date": "2026-12-02",
        "points": [[-4.39, 15.34]],
    },
    {
        "id": "plateau-professeurs-unikin",
        "status": "progressing",
        "title_fr": "Plateau des Professeurs (UNIKIN) — asphaltage commencé",
        "title_en": "Plateau des Professeurs (UNIKIN) — asphalting started",
        "detail_fr": "Début de l'asphaltage au Plateau des Professeurs (UNIKIN) le 1er décembre 2026 (Polychangda/ACGT), en parallèle des avenues Songololo et Zigida. Durée non annoncée.",
        "detail_en": "Asphalting began at Plateau des Professeurs (UNIKIN) on 1 December 2026 (Polychangda/ACGT), in parallel with Songololo and Zigida avenues. Duration not announced.",
        "source": "ACGT",
        "source_url": "https://www.linkedin.com/posts/agence-congolaise-des-grands-travaux-acgt_kinshasa-travaux-durgence-d%C3%A9but-de-l-activity-7536329172747444224-jwQq",
        "date": "2026-12-01",
        "points": [[-4.42, 15.31]],
    },
    {
        "id": "brigade-anti-embouteillages",
        "status": "active",
        "title_fr": "Brigade mixte anti-embouteillages — déployée dès le 9 novembre 2026",
        "title_en": "Joint anti-traffic-jam brigade — deployed from 9 November 2026",
        "detail_fr": "Une brigade mixte (Ville de Kinshasa, CNPR, Service national, sous coordination de la Police nationale) régule la circulation sur les grands boulevards et les axes principaux, et fait respecter l'interdiction des voies rapides vers l'aéroport pour les bus, 207, camions, motos, tricycles et taxis. Toujours citée comme en activité dans la presse de décembre 2026.",
        "detail_en": "A joint brigade (City of Kinshasa, CNPR, National Service, coordinated by the National Police) regulates traffic on the main boulevards and major roads, and enforces the ban on the airport expressways for buses, 207s, trucks, motorbikes, tricycles and taxis. Still reported as operating in December 2026 press.",
        "source": "Actualite.cd",
        "date": "2026-11-08",
        "points": [[-4.322, 15.311]],
    },
    {
        "id": "deuxieme-republique",
        "status": "active",
        "title_fr": "Route Deuxième République — réhabilitation (Kimbanseke)",
        "title_en": "Deuxieme Republique Road — rehabilitation (Kimbanseke)",
        "detail_fr": "Réhabilitation et construction de 9,16 km, lancées le 13 octobre 2026 pour 18 mois. Entreprise : Shandong Construction International, supervision ACGT. Chantier actif.",
        "detail_en": "Rehabilitation and construction of 9.16 km, launched 13 October 2026 for 18 months. Contractor: Shandong Construction International, oversight ACGT. Works active.",
        "source": "Presse congolaise (lancement officiel, ministère des ITP)",
        "date": "2026-10-13",
        "valid_until": "2028-04-13",
        "points": [[-4.386, 15.418]],
    },
    {
        "id": "pont-ngunza",
        "status": "stopped",
        "title_fr": "Pont Ngunza — travaux à l'arrêt (av. Pierre Elengesa, vers le By-Pass)",
        "title_en": "Pont Ngunza — works stopped (Pierre Elengesa Ave., toward the By-Pass)",
        "detail_fr": "Travaux de modernisation à l'arrêt depuis environ 5 mois, site déserté selon la presse. Circulation difficile signalée aux abords.",
        "detail_en": "Modernisation works stopped for about 5 months, site deserted according to press reports. Difficult traffic reported nearby.",
        "source": "Le Potentiel",
        "date": "2026-10-21",
        "points": [[-4.371, 15.302]],
    },
    {
        "id": "barumbu-drainage",
        "status": "stalled",
        "title_fr": "Drainage presque à l'arrêt — av. Kasaï, Croix-Rouge, Bas-Congo, Bokasa",
        "title_en": "Drainage works nearly stopped — Kasai, Croix-Rouge, Bas-Congo, Bokasa avenues",
        "detail_fr": "Travaux d'assainissement et de drainage pratiquement à l'arrêt dans les communes de Barumbu, Kasa-Vubu et Ngiri-Ngiri, selon des rapports de mi-octobre 2026.",
        "detail_en": "Sanitation and drainage works practically stopped in the Barumbu, Kasa-Vubu and Ngiri-Ngiri communes, according to mid-October 2026 reports.",
        "source": "Rapports de presse congolaise",
        "date": "2026-10-14",
        "points": [[-4.312, 15.319]],
    },
    {
        "id": "masina-limete",
        "status": "progressing",
        "title_fr": "Liaison Masina–Limete (Lubuaku–Ndanu) — travaux en cours",
        "title_en": "Masina-Limete link road (Lubuaku-Ndanu) — works progressing",
        "detail_fr": "Travaux en progression sur la liaison Masina–Limete ; un pont est prévu sur le tracé.",
        "detail_en": "Works progressing on the Masina-Limete link; a bridge is planned on the route.",
        "source": "Presse congolaise (rapport de terrain)",
        "date": "2026-10-11",
        "points": [[-4.392, 15.386]],
    },
    {
        "id": "spots-degrades",
        "status": "degraded",
        "title_fr": "Points dégradés — Landu × Birmanie (Bumbu) et Libération × Landu",
        "title_en": "Degraded spots — Landu x Birmanie (Bumbu) and Liberation x Landu",
        "detail_fr": "Sections de chaussée dégradées créant des embouteillages aux heures de pointe, signalées début octobre 2026.",
        "detail_en": "Degraded road sections creating peak-hour jams, reported in early October 2026.",
        "source": "MediaCongo",
        "date": "2026-10-05",
        "points": [[-4.356, 15.287], [-4.341, 15.301]],
    },
    # --- Terminés ou délai annoncé écoulé (ne plus présenter comme en cours) ---
    {
        "id": "kabambare-asphaltage",
        "status": "finished",
        "title_fr": "Avenue Kabambare — asphaltage terminé (Clinique Oasis – Cinq-Maisons)",
        "title_en": "Kabambare Avenue — asphalting finished (Clinique Oasis - Cinq-Maisons)",
        "detail_fr": "Le dernier tronçon d'asphaltage de l'avenue Kabambare (3,2 km, Barumbu/Kinshasa), entre la Clinique Oasis et Cinq-Maisons, s'est achevé le soir du 26 décembre 2026, assurant la continuité vers le rond-point des Huileries. Date de réception définitive non annoncée.",
        "detail_en": "The final asphalting section of Kabambare Avenue (3.2 km, Barumbu/Kinshasa), between Clinique Oasis and Cinq-Maisons, was completed on the evening of 26 December 2026, ensuring continuity toward Rond-point des Huileries. No definitive handover date announced.",
        "source": "Congo Inter",
        "source_url": "https://congointer.info/2026/12/27/kinshasa-fin-asphaltage-avenue-kabambare-clinique-oasis-cinq-maisons/",
        "date": "2026-12-27",
        "valid_until": "2026-12-26",
        "points": [[-4.31, 15.325]],
    },
    {
        "id": "mondjiba-fermeture",
        "status": "finished",
        "title_fr": "Boulevard Mondjiba — rouvert à la circulation (Ngaliema)",
        "title_en": "Mondjiba Boulevard — reopened to traffic (Ngaliema)",
        "detail_fr": "Le tronçon fermé 30 jours depuis le 2 novembre 2026 (entre l'avenue Avenir, sortie Maman Olangi, et l'avenue du Parc, Le Balcon) a rouvert, selon un communiqué de l'Hôtel de ville rapporté le 5 décembre 2026 (environ 300 m en béton armé). La fermeture est terminée.",
        "detail_en": "The stretch closed for 30 days from 2 November 2026 (between Avenue Avenir, Maman Olangi exit, and Avenue du Parc, Le Balcon) has reopened, according to a City Hall communique reported 5 December 2026 (about 300 m in reinforced concrete). The closure is over.",
        "source": "Actu-Service (communiqué Hôtel de ville)",
        "source_url": "https://www.actu-service.net/2026/12/kinshasa-lavenue-mondjiba-rouvre-la.html",
        "date": "2026-12-05",
        "valid_until": "2026-12-05",
        "points": [[-4.322, 15.264]],
    },
    {
        "id": "lumumba-militants-sendwe",
        "status": "unconfirmed",
        "title_fr": "Boulevard Lumumba (Militants – Sendwe) — délai de 45 jours écoulé, statut à confirmer",
        "title_en": "Lumumba Boulevard (Militants - Sendwe) — 45-day period elapsed, status unconfirmed",
        "detail_fr": "Réhabilitation lancée le 13 novembre 2026 par l'OVD pour 45 jours (770 m en 2×2 voies vers Ndolo, bétonnage et assainissement) : le délai annoncé s'est écoulé vers le 28 décembre 2026. Aucun article de fin de travaux, de prolongation ou de réouverture n'a été retrouvé au 1er janvier 2027 — ne pas considérer le chantier comme terminé ni comme toujours fermé sans confirmation.",
        "detail_en": "Rehabilitation launched 13 November 2026 by the OVD for 45 days (770 m in 2x2 lanes toward Ndolo, concreting and drainage): the announced period elapsed around 28 December 2026. No completion, extension or reopening article was found as of 1 January 2027 — do not treat the works as finished or as still closed without confirmation.",
        "source": "Beto.cd (lancement, 13 nov. 2026)",
        "date": "2026-11-13",
        "valid_until": "2026-12-28",
        "points": [[-4.338, 15.328]],
    },
    {
        "id": "saint-christophe-macons",
        "status": "unconfirmed",
        "title_fr": "Avenue Saint-Christophe et av. des Maçons — délai de 45 jours écoulé, statut à confirmer",
        "title_en": "Saint-Christophe Avenue and Macons Avenue — 45-day period elapsed, status unconfirmed",
        "detail_fr": "Réhabilitation lancée le 13 novembre 2026 par l'OVD pour 45 jours (environ 1,4 km, drainage et collecteur vers la Yolo) : le délai annoncé s'est écoulé vers le 28 décembre 2026. Aucun article de fin de travaux, de prolongation ou de réouverture n'a été retrouvé au 1er janvier 2027 — statut à confirmer sur place.",
        "detail_en": "Rehabilitation launched 13 November 2026 by the OVD for 45 days (about 1.4 km, drainage and a collector to the Yolo): the announced period elapsed around 28 December 2026. No completion, extension or reopening article was found as of 1 January 2027 — status to confirm on the ground.",
        "source": "Beto.cd (lancement, 13 nov. 2026)",
        "date": "2026-11-13",
        "valid_until": "2026-12-28",
        "points": [[-4.333, 15.331]],
    },
]


# Congo River items researched from Congolese press and official/UN
# reports (Oct 2026). Same discipline as the roadworks: every item carries
# its source, source URL and date, and is labelled "reported" — there is
# no live river-level or vessel feed for Kinshasa, and the page says so.
RIVER = [
    {
        "id": "baleinieres-bois-interdites",
        "tag_fr": "Navigation",
        "tag_en": "Navigation",
        "title_fr": "Baleinières en bois — interdiction et dérogations (arrêtés des 10 et 20 novembre 2026)",
        "title_en": "Wooden baleinières — ban and derogations (orders of 10 and 20 November 2026)",
        "detail_fr": "Arrêté du 10 novembre 2026 : navigation des baleinières en bois formellement interdite sur le fleuve Congo dès le 15 novembre 2026. Exception de 3 mois maximum à partir du 15 novembre sur les rivières internes, en intra-provincial seulement, courtes traversées, de jour (06h00–18h00), gilet de sauvetage obligatoire, tonnage maximal respecté, points autorisés seulement. Arrêté du 20 novembre 2026 : dérogation exceptionnelle de 3 mois sur le fleuve Congo en format cargo seulement (sans passagers, équipage de 10 personnes maximum), de jour (06h00–18h00), gilet obligatoire et tonnage respecté, en attendant les baleinières métalliques.",
        "detail_en": "Order of 10 November 2026: wooden baleinières formally banned on the Congo River from 15 November 2026. Exception of up to 3 months from 15 November on internal rivers, intra-provincial only, short crossings, daytime only (06:00–18:00), life jacket mandatory, maximum tonnage respected, authorised points only. Order of 20 November 2026: exceptional 3-month derogation on the Congo River in cargo format only (no passengers, crew of at most 10), daytime only (06:00–18:00), life jackets mandatory and tonnage respected, pending metal baleinières.",
        "source": "Ministère des Transports (transports.gouv.cd)",
        "source_url": "https://transports.gouv.cd/arrete-ministeriel-nvpm-mtvcd-cab-095-2026-du-10-nov-2026-portant-reglementation-de-la-navigation-des-baleinieres-en-bois/",
        "date": "2026-11-20",
    },
    {
        "id": "balisage-fleuve-kasai",
        "tag_fr": "Navigation",
        "tag_en": "Navigation",
        "title_fr": "Balisage du fleuve Congo et de la rivière Kasaï — campagne lancée le 25 août 2026",
        "title_en": "Marking of the Congo River and Kasai River — campaign launched 25 August 2026",
        "detail_fr": "Grande campagne nationale de balisage du fleuve Congo et de la rivière Kasaï lancée le 25 août 2026 au Beach Ngobila. Deux nouveaux baliseurs de la RVF mis en service ; l'ONATRA a reçu une péniche métallique de 98 passagers fabriquée par la RVF, un bateau pousseur et cinq canots.",
        "detail_en": "Major national marking campaign for the Congo River and Kasai River launched on 25 August 2026 at Beach Ngobila. Two new RVF buoy tenders entered service; ONATRA received a 98-passenger metal barge built by RVF, a pusher boat and five canoes.",
        "source": "Ministère des Transports (transports.gouv.cd)",
        "source_url": "https://transports.gouv.cd/lancement-de-la-grande-campagne-de-balisage-du-fleuve-congo-et-de-la-riviere-kasai-par-le-president-de-la-republique-felix-antoine-tshisekedi-tshilombo/",
        "date": "2026-08-25",
    },
    {
        "id": "crue-quartiers-riverains",
        "tag_fr": "Crue",
        "tag_en": "Flooding",
        "title_fr": "Le fleuve Congo déborde sur les quartiers riverains",
        "title_en": "Congo River overflows into riverside neighbourhoods",
        "detail_fr": "Après de fortes pluies, le fleuve est sorti de son lit : Kingabwa et la Cité du Fleuve (Limete) ainsi que Pompage (Ngaliema) sont inondés, et des habitants ont abandonné leurs maisons.",
        "detail_en": "After heavy rains, the river burst its banks: Kingabwa and Cité du Fleuve (Limete) as well as Pompage (Ngaliema) are flooded, and residents have left their homes.",
        "source": "Le Quotidien RDC",
        "source_url": "https://lequotidienrdc.com/kinshasa-le-fleuve-congo-deborde-sur-quelques-quartiers-cotiers/",
        "date": "2026-10-21",
    },
    {
        "id": "beach-ngobila-controle-sanitaire",
        "tag_fr": "Traversée",
        "tag_en": "Crossing",
        "title_fr": "Beach Ngobila — le bouclier sanitaire se renforce à la traversée",
        "title_en": "Beach Ngobila — health screening strengthened at the crossing",
        "detail_fr": "Au Beach Ngobila, principal point de traversée entre Kinshasa et Brazzaville, la technologie renforce le contrôle sanitaire entre les deux capitales, selon l'OMS.",
        "detail_en": "At Beach Ngobila, the main crossing point between Kinshasa and Brazzaville, technology is strengthening health screening between the two capitals, according to WHO.",
        "source": "ReliefWeb (OMS)",
        "source_url": "https://reliefweb.int/report/democratic-republic-congo/au-beach-ngobila-de-kinshasa-la-technologie-renforce-le-bouclier-sanitaire-entre-kinshasa-et-brazzaville",
        "date": "2026-10-19",
    },
    {
        "id": "pont-route-rail-brazzaville",
        "tag_fr": "Travaux",
        "tag_en": "Works",
        "title_fr": "Pont route-rail Kinshasa–Brazzaville — travaux prévus dès juin 2027",
        "title_en": "Kinshasa–Brazzaville road-rail bridge — works planned from June 2027",
        "detail_fr": "L'accord signé le 9 octobre 2026 avec Africa50 prévoit le démarrage des travaux du pont route-rail entre les deux capitales en juin 2027.",
        "detail_en": "Under the agreement signed on 9 October 2026 with Africa50, works on the road-rail bridge between the two capitals are planned to start in June 2027.",
        "source": "Congo Quotidien",
        "source_url": "https://www.congoquotidien.com/2026/10/12/accord-pont-rail-africa50-kinshasa-brazzaville/",
        "date": "2026-10-12",
    },
    {
        "id": "bac-popokabaka-reprise",
        "tag_fr": "Traversée",
        "tag_en": "Crossing",
        "title_fr": "Kwango — le bac de Popokabaka reprend après 4 ans d'arrêt",
        "title_en": "Kwango — Popokabaka ferry resumes after 4 years",
        "detail_fr": "Le trafic fluvial a repris au bac de Popokabaka, sur la rivière Kwango, après quatre ans d'interruption ; ce bac alimente le corridor de la RN16.",
        "detail_en": "River traffic has resumed at the Popokabaka ferry on the Kwango River after a four-year shutdown; the ferry feeds the RN16 corridor.",
        "source": "Actualite.cd (via Congo Quotidien)",
        "source_url": "https://www.congoquotidien.com/2026/10/10/reprise-bac-popokabaka-riviere-kwango/",
        "date": "2026-10-10",
    },
]


# Official fuel prices — set nationally by ministerial arrêté per
# supply zone (Ministère de l'Économie nationale, on the advice of
# the Comité de suivi des prix des produits pétroliers, CSPPP).
# Kinshasa is in zone Ouest, where by law every station charges the
# same price, so there is no per-station price to display: the board
# shows the official zonal price with its arrêté date, cross-checked
# weekly against GlobalPetrolPrices' DRC page. Curated like the
# roadworks/river items — update by hand when a new arrêté is
# reported in the press (a handful of times a year).
FUEL = {
    "essence": 2640,
    "gasoil": 2635,
    "unit": "FC/L",
    "zone": "Ouest",
    "decree_date": "2026-04-16",
    "source": "Ministère de l'Économie nationale (CSPPP)",
    "crosscheck_url": "https://www.globalpetrolprices.com/Democratic-Republic-of-the-Congo/",
}


# ONATRA urban train — in service since 19 August 2026 (Gare Centrale
# ↔ Tshenke/Masina, ~1 h 15, one round trip a day, 2,000–5,000 FC).
# There is NO official timetable: departures are not announced in
# advance, and the page says so instead of inventing one.
TRAIN = {
    "line_fr": "Gare Centrale ↔ Tshenke / Masina",
    "line_en": "Gare Centrale ↔ Tshenke / Masina",
    "duration_fr": "≈ 1 h 15",
    "duration_en": "≈ 1 h 15",
    "frequency_fr": "1 aller-retour / jour",
    "frequency_en": "1 round trip / day",
    "fare_fr": "2 000–5 000 FC",
    "fare_en": "2,000–5,000 FC",
    "schedule_fr": "Pas d'horaire officiel publié",
    "schedule_en": "No official timetable published",
    "project_fr": "MetroKin (projet) : accord de codéveloppement signé en octobre 2026 avec l'Africa Finance Corporation pour une première phase évaluée à 877 millions USD — reconstruction des 25 km Gare Centrale ↔ aéroport de N'djili en double voie électrifiée à écartement standard, 8 gares. Financement et calendrier de chantier à confirmer ; le service ONATRA actuel reste inchangé, sans horaire officiel publié. (International Railway Journal, 26 oct. 2026)",
    "project_en": "MetroKin (project): joint development agreement signed in October 2026 with the Africa Finance Corporation for a first phase costed at US$877 million — rebuilding the 25 km Central Station ↔ N'djili Airport line as electrified standard-gauge double track, 8 stations. Financing and construction timetable to be confirmed; the current ONATRA service is unchanged, with no official timetable published. (International Railway Journal, 26 Oct 2026)",
}


def overpass_query(regex):
    """Return the list of OSM ways whose name matches `regex` in the bbox."""
    ql = (
        "[out:json][timeout:60];"
        f'way["name"~"{regex}",i]({BBOX});'
        "out geom;"
    )
    data = urllib.parse.urlencode({"data": ql}).encode()
    last_exc = None
    for url in OVERPASS_URLS:
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "User-Agent": USER_AGENT,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 — try the next mirror
            last_exc = exc
    raise last_exc


def ways_to_lines(elements):
    """Convert Overpass way geometries to simplified GeoJSON coordinates."""
    lines = []
    for el in elements:
        if el.get("type") != "way" or "geometry" not in el:
            continue
        coords = []
        for pt in el["geometry"]:
            pair = [round(pt["lon"], 5), round(pt["lat"], 5)]
            if not coords or coords[-1] != pair:
                coords.append(pair)
        if len(coords) >= 2:
            lines.append(coords)
    return lines


def centre_of(lines):
    pts = [p for line in lines for p in line]
    if not pts:
        return None
    lon = sum(p[0] for p in pts) / len(pts)
    lat = sum(p[1] for p in pts) / len(pts)
    return [round(lat, 5), round(lon, 5)]


def fetch_geometry(previous):
    """Fetch geometry for every artery; fall back to previous geometry."""
    features = []
    report = []
    for art in ARTERIES:
        lines = []
        try:
            result = overpass_query(art["osm_name_regex"])
            lines = ways_to_lines(result.get("elements", []))
        except Exception as exc:  # noqa: BLE001 — report and fall back
            report.append(f"  ! {art['id']}: Overpass error: {exc}")
        if not lines and previous and art["id"] in previous:
            lines = previous[art["id"]]
            report.append(f"  ~ {art['id']}: reused previous geometry ({len(lines)} segments)")
        pts = sum(len(l) for l in lines)
        report.append(f"  - {art['id']}: {len(lines)} segments, {pts} points")
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "id": art["id"],
                    "name": art["name"],
                    "zones_fr": art["zones_fr"],
                    "zones_en": art["zones_en"],
                    "peak": art["peak"],
                    "centre": centre_of(lines),
                },
                "geometry": {
                    "type": "MultiLineString",
                    "coordinates": lines,
                },
            }
        )
        time.sleep(1)  # be polite to the shared Overpass instance
    return features, report


def load_previous_geometry():
    if not DATA_FILE.exists():
        return {}
    try:
        old = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        out = {}
        for feat in old.get("arteries", {}).get("features", []):
            out[feat["properties"]["id"]] = feat["geometry"]["coordinates"]
        return out
    except Exception:  # noqa: BLE001
        return {}


def load_previous_live():
    """The "live" block in board.json is written by
    scripts/live_refresh.py (Google Routes sweeps), never by this
    generator — carry it over verbatim so a daily rebuild cannot
    clobber live traffic data."""
    if not DATA_FILE.exists():
        return None
    try:
        old = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        live = old.get("live")
        return live if isinstance(live, dict) else None
    except Exception:  # noqa: BLE001
        return None


def load_previous_flights_board():
    """The "flightsBoard" block in board.json is written by
    scripts/flights_refresh.py (AeroDataBox FIH departures/arrivals),
    never by this generator — carry it over verbatim, exactly like
    the "live" block, so no rebuild (daily, live sweep or flights
    fetch) can clobber the airport board."""
    if not DATA_FILE.exists():
        return None
    try:
        old = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        flights = old.get("flightsBoard")
        return flights if isinstance(flights, dict) else None
    except Exception:  # noqa: BLE001
        return None


def arteries_list_html(features):
    """Baked-in (French, default language) artery list for SEO/no-JS."""
    items = []
    for feat in features:
        p = feat["properties"]
        items.append(
            f'        <li><strong>{p["name"]}</strong> — {p["zones_fr"]}</li>'
        )
    return "\n".join(items)


def roadworks_list_html():
    """Baked-in (French, default language) alerts for SEO/no-JS, in the
    preview's alert-card style; the page re-renders them from
    BOARD.roadworks in the active language (renderLists)."""
    status_icon = {"active": "🚧", "stopped": "🛑", "stalled": "⚠️",
                   "progressing": "🔨", "degraded": "⚠️",
                   "finished": "✅", "unconfirmed": "❓"}
    status_fr = {"active": "En cours", "stopped": "À l'arrêt",
                 "stalled": "Presque à l'arrêt", "progressing": "En progression",
                 "degraded": "Dégradé", "finished": "Terminé",
                 "unconfirmed": "À confirmer"}
    months_fr = ["janv.", "févr.", "mars", "avr.", "mai", "juin",
                 "juil.", "août", "sept.", "oct.", "nov.", "déc."]
    items = []
    today = date.today().isoformat()
    for rw in ROADWORKS:
        # An announced period that has elapsed is never shown as ongoing.
        if (rw.get("valid_until") and rw["valid_until"] < today
                and rw["status"] in ("active", "progressing", "degraded")):
            rw = {**rw, "status": "unconfirmed"}
        year, month, day = rw["date"].split("-")
        date_fr = f"{int(day)} {months_fr[int(month) - 1]}"
        items.append(
            f'        <div class="alert st-{rw["status"]}">'
            f'<div class="alert-head"><span class="alert-ic">'
            f'{status_icon.get(rw["status"], "🚧")}</span>'
            f'<strong>{rw["title_fr"]}</strong>'
            f'<span class="datechip">{date_fr}</span></div>'
            f'<span class="badge b-{rw["status"]}">'
            f'{status_fr.get(rw["status"], rw["status"])}</span>'
            f'<p>{rw["detail_fr"]}</p>'
            f'<p class="note alert-src">Source : '
            + (f'<a href="{rw["source_url"]}" target="_blank" rel="noopener">'
               f'{rw["source"]}</a>' if rw.get("source_url") else rw["source"])
            + f' — {rw["date"]} (signalé, à confirmer sur place)</p>'
            "</div>"
        )
    return "\n".join(items)


def river_list_html():
    items = []
    for rv in RIVER:
        items.append(
            "        <li>"
            f'<span class="pill p-river">{rv["tag_fr"]}</span> '
            f'<strong>{rv["title_fr"]}</strong><br>{rv["detail_fr"]}<br>'
            f'<em>Source : <a href="{rv["source_url"]}" target="_blank" rel="noopener">{rv["source"]}</a>'
            f' — {rv["date"]} (signalé, à confirmer sur place)</em>'
            "</li>"
        )
    return "\n".join(items)


def fuel_html():
    """Baked-in (French, default language) official fuel-price panel
    for SEO/no-JS; the page re-renders it from BOARD.fuel in the
    active language (renderFuel in the template)."""
    def fr_num(n):
        return f"{n:,}".replace(",", " ")

    months_fr = ["janvier", "février", "mars", "avril", "mai", "juin",
                 "juillet", "août", "septembre", "octobre", "novembre",
                 "décembre"]
    year, month, day = FUEL["decree_date"].split("-")
    date_fr = f"{int(day)} {months_fr[int(month) - 1]} {year}"
    return (
        f'        <div class="fuel-row"><span>Essence</span>'
        f'<strong>{fr_num(FUEL["essence"])} {FUEL["unit"]}</strong></div>\n'
        f'        <div class="fuel-row"><span>Gasoil</span>'
        f'<strong>{fr_num(FUEL["gasoil"])} {FUEL["unit"]}</strong></div>\n'
        f'        <p class="note fuel-note">Prix officiel par zone — '
        f'arrêté du {date_fr}. Source : {FUEL["source"]} · '
        f'<a href="{FUEL["crosscheck_url"]}" target="_blank" rel="noopener">'
        f'Vérification hebdomadaire (GlobalPetrolPrices)</a></p>'
    )


def train_table_html():
    """Baked-in (French, default language) ONATRA train table for
    SEO/no-JS; the page re-renders it from BOARD.train in the active
    language (renderTrainBoat in the template)."""
    rows = [
        ("Ligne", TRAIN["line_fr"]),
        ("Durée", TRAIN["duration_fr"]),
        ("Fréquence", TRAIN["frequency_fr"]),
        ("Tarif", TRAIN["fare_fr"]),
        ("Horaires", TRAIN["schedule_fr"]),
        ("Projet MetroKin", TRAIN["project_fr"]),
    ]
    return "\n".join(
        f'        <tr><th>{label}</th><td>{value}</td></tr>'
        for label, value in rows
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-overpass", action="store_true",
                    help="reuse geometry already in data/board.json")
    args = ap.parse_args()

    previous = load_previous_geometry()
    if args.skip_overpass:
        features = []
        for art in ARTERIES:
            lines = previous.get(art["id"], [])
            features.append({
                "type": "Feature",
                "properties": {
                    "id": art["id"], "name": art["name"],
                    "zones_fr": art["zones_fr"], "zones_en": art["zones_en"],
                    "peak": art["peak"], "centre": centre_of(lines),
                },
                "geometry": {"type": "MultiLineString", "coordinates": lines},
            })
        print("Skipped Overpass; reused previous geometry.")
    else:
        print("Fetching artery geometry from OpenStreetMap (Overpass)…")
        features, report = fetch_geometry(previous)
        print("\n".join(report))

    missing = [f["properties"]["id"] for f in features
               if not f["geometry"]["coordinates"]]
    if missing:
        print(f"WARNING: no geometry for: {', '.join(missing)}", file=sys.stderr)

    board = {
        "generated": date.today().isoformat(),
        "city": {"name": "Kinshasa", "lat": -4.325, "lon": 15.322},
        "arteries": {"type": "FeatureCollection", "features": features},
        "roadworks": ROADWORKS,
        "river": RIVER,
        "fuel": FUEL,
        "train": TRAIN,
        "dataNotes": {
            "congestion": "Typical pattern model by time of day (Africa/Kinshasa). When board.json carries a recent 'live' block (Google Routes sweep by scripts/live_refresh.py, key held server-side only), the page shows those live levels instead and falls back to the typical model when the block is stale or absent.",
            "towers": "Cell towers are fetched live by the page from OpenStreetMap via Overpass: community-mapped data, possibly incomplete.",
            "roadworks": "Researched from Congolese press; each item carries its source and date.",
            "river": "Researched from Congolese press and official/UN reports; each item carries its source, source URL and date. No live river-level or vessel feed exists for Kinshasa.",
            "fuel": "Official zone Ouest price set by ministerial arrêté (Ministère de l'Économie nationale / CSPPP), uniform at every station in the zone; curated in scripts/build.py (FUEL) and cross-checked against GlobalPetrolPrices' DRC page (weekly). No per-station prices exist in the DRC.",
            "reports": "Jam reports are shared with all visitors via the kinshasa-reports Worker (Cloudflare D1, see reports-worker/) and stay visible for 24 hours; the page also keeps the visitor's own reports on-device as a fallback record.",
        },
    }

    previous_live = load_previous_live()
    if previous_live is not None:
        board["live"] = previous_live
        print("Preserved the existing live block from scripts/live_refresh.py.")

    previous_flights = load_previous_flights_board()
    if previous_flights is not None:
        board["flightsBoard"] = previous_flights
        print("Preserved the existing flightsBoard block from scripts/flights_refresh.py.")

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(
        json.dumps(board, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"Wrote {DATA_FILE} ({DATA_FILE.stat().st_size} bytes)")

    template = TEMPLATE_FILE.read_text(encoding="utf-8")
    page = (
        template
        .replace("{{GENERATED_DATE}}", board["generated"])
        .replace("{{ARTERIES_LIST_HTML}}", arteries_list_html(features))
        .replace("{{ROADWORKS_LIST_HTML}}", roadworks_list_html())
        .replace("{{RIVER_LIST_HTML}}", river_list_html())
        .replace("{{FUEL_HTML}}", fuel_html())
        .replace("{{TRAIN_TABLE_HTML}}", train_table_html())
        .replace("{{BOARD_JSON}}", json.dumps(board, ensure_ascii=False))
    )
    INDEX_FILE.write_text(page, encoding="utf-8")
    print(f"Wrote {INDEX_FILE} ({INDEX_FILE.stat().st_size} bytes)")

    if SITEMAP_FILE.exists():
        text = SITEMAP_FILE.read_text(encoding="utf-8")
        import re
        text = re.sub(r"<lastmod>.*?</lastmod>",
                      f"<lastmod>{board['generated']}</lastmod>", text)
        SITEMAP_FILE.write_text(text, encoding="utf-8")
        print("Refreshed sitemap.xml lastmod.")


if __name__ == "__main__":
    main()
