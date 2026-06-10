# Notes — POC Fiche espace public

## 2026-06-10 — Démarrage et résultats

### Objectif
Application web qui, pour un point cliqué sur une carte, affiche tout ce que les données ouvertes permettent de savoir sur l'espace public : nature, propriétaire, gestionnaire, avec sources et niveaux de confiance.

### Architecture retenue
- Backend : FastAPI + DuckDB (httpfs) pour les fichiers parquet DGFiP
- Frontend : HTML statique + MapLibre GL JS
- Lancement : `uv run uvicorn app:app --port 8765`
- Données DGFiP locales pour le dep=13 : `uv run python download_data.py`

---

## Cas de test — Résultats obtenus

### 1. Square Stalingrad (non cadastré SNCF)
**Coordonnées** : lon=5.3803, lat=43.3025

| Champ | Valeur | Source | Confiance |
|-------|--------|--------|-----------|
| Régime | `cadastre` | API Carto | — |
| Nature | Voirie — Route à 1 chaussée | BD TOPO troncon_de_route | HAUTE |
| Propriétaire | **SOCIETE NATIONALE SNCF** (SA à conseil d'administration) — Propriétaire | Fichiers DGFiP personnes morales | **HAUTE** |
| Gestionnaire | null | — | — |

**Commentaire** : Le point tombe sur une parcelle cadastrale (IDU=132018050A0023) appartenant à la SNCF — résultat surprenant et très exact. La nature "voirie" vient du tronçon de route BD TOPO le plus proche (la rue longeant le square). Le square lui-même ne possède pas de couche dédiée dans la BD TOPO zone_d_activite à cet endroit précis. **Qualité DGFiP : EXCELLENTE** pour la propriété, la nature est approximative (elle reflète la voirie adjacente).

---

### 2. Parc Borély (cadastré Commune de Marseille)
**Coordonnées** : lon=5.383, lat=43.261

| Champ | Valeur | Source | Confiance |
|-------|--------|--------|-----------|
| Régime | `cadastre` | API Carto | — |
| Nom | **Parc Borély** | BD TOPO zone_d_activite_ou_d_interet | — |
| Nature | **Espace public** | BD TOPO zone_d_activite_ou_d_interet | **HAUTE** |
| Propriétaire | **COMMUNE DE MARSEILLE** (Commune et commune nouvelle) — Propriétaire | Fichiers DGFiP personnes morales | **HAUTE** |
| Gestionnaire | null | — | — |

**Commentaire** : Résultat exemplaire — nom, nature et propriétaire tous corrects, toutes sources institutionnelles. La zone BD TOPO `zone_d_activite_ou_d_interet` contient bien la catégorie "Espace public" pour les grands parcs. **Qualité globale : EXCELLENTE**. Remarque : le gestionnaire (probablement la Métropole) n'est pas renseigné dans BD TOPO.

---

### 3. Rue communale non cadastrée (La Canebière / Place Victor Gelu)
**Coordonnées** : lon=5.371, lat=43.2973

| Champ | Valeur | Source | Confiance |
|-------|--------|--------|-----------|
| Régime | **non_cadastre** | API Carto (absence de parcelle) | — |
| Nom | **Place Victor Gelu** | BD TOPO zone_d_activite_ou_d_interet | — |
| Nature | **Espace public** | BD TOPO zone_d_activite_ou_d_interet | **HAUTE** |
| Propriétaire | Commune ou intercommunalité (voirie communale probable) | Inférence cpx_classement_administratif null | **FAIBLE** |
| Gestionnaire | null | — | — |

**Commentaire** : Le régime non-cadastré est un excellent signal de domaine public. La zone BD TOPO identifie correctement "Espace public" (Place Victor Gelu). La propriété probable "commune ou intercommunalité" est correcte mais avec confiance FAIBLE car aucun classement administratif spécifique n'est renseigné pour ce type de rue dans BD TOPO. **Qualité : BONNE** pour la nature, LIMITÉE pour le propriétaire (absence de source directe).

---

### 4. Route départementale (Boulevard de Plombières — D2)
**Coordonnées** : lon=5.37928, lat=43.31882

| Champ | Valeur | Source | Confiance |
|-------|--------|--------|-----------|
| Régime | **non_cadastre** | API Carto | — |
| Nom | Boulevard de plombieres | BD TOPO nom_voie_ban_gauche | — |
| Nature | Voirie — Route à 2 chaussées | BD TOPO troncon_de_route | **HAUTE** |
| Propriétaire | **Département** | BD TOPO cpx_classement_administratif=Départementale | **MOYENNE** |
| Gestionnaire | **Bouches-du-Rhône** | BD TOPO cpx_gestionnaire | **MOYENNE** |

**Commentaire** : Le classement `cpx_classement_administratif=Départementale` est présent dans BD TOPO mais uniquement sur certains segments (positions 14-21 sur 25 dans la requête WFS). Il a fallu augmenter COUNT à 25 pour le capturer. **Qualité : BONNE** sur les routes classées. Point d'attention : à Marseille, la gestion effective des départementales a été transférée à la Métropole (Aix-Marseille-Provence), mais BD TOPO mentionne encore "Bouches-du-Rhône" — données non mises à jour pour les transferts de compétence.

---

### 5. Équipement public de l'État (DSDEN des Bouches-du-Rhône)
**Coordonnées** : lon=5.3783, lat=43.3027

| Champ | Valeur | Source | Confiance |
|-------|--------|--------|-----------|
| Régime | `cadastre` | API Carto | — |
| Nom | DSDEN des Bouches-du-Rhône | BD TOPO zone_d_activite_ou_d_interet | — |
| Nature | Autre service déconcentré de l'État | BD TOPO zone_d_activite_ou_d_interet | **HAUTE** |
| Propriétaire | **ETAT PAR DIRECTION DE L IMMOBILIER DE L ETAT** (Ministère) — Propriétaire | Fichiers DGFiP personnes morales | **HAUTE** |

**Commentaire** : Parfaitement qualifié — l'État (via la Direction de l'Immobilier de l'État = DIE) est propriétaire, la nature BD TOPO identifie correctement le type d'équipement. **Qualité : EXCELLENTE**.

---

### 6. Parcelle privée — personne physique
**Coordonnées** : lon=5.382, lat=43.295

| Champ | Valeur | Source | Confiance |
|-------|--------|--------|-----------|
| Régime | `cadastre` | API Carto | — |
| Nature | Voirie — Route à 1 chaussée | BD TOPO | HAUTE |
| Propriétaire | **Propriétaire non répertorié — probablement personne physique** (les personnes physiques ne figurent pas dans le fichier DGFiP des personnes morales) | DGFiP absence = personne physique probable | **MOYENNE** |

**Commentaire** : Comportement correct et honnête — absence dans le fichier DGFiP est bien interprétée comme "probablement personne physique". La confiance MOYENNE est appropriée (ce n'est pas une donnée directe). **Qualité : CORRECTE**.

---

## Pièges techniques rencontrés

### 1. URL parquet DGFiP en 404
L'URL documentée dans le brief était obsolète. La version correcte est :
`https://static.data.gouv.fr/resources/fichiers-des-locaux-et-des-parcelles-des-personnes-morales-version-unifiee/20251103-131324/parcelles-personnes-morales-latest.parquet`
**Solution** : interroger l'API data.gouv.fr (`/api/1/datasets/...`) pour trouver la dernière URL.

### 2. Schéma parquet différent du documenté
Les colonnes documentées (`dep`, `com`, `section`, `numero`, `libnatjur`) ne correspondent pas au fichier réel. Colonnes réelles : `departement`, `code_commune`, `section` (sans zéro préfixé), `numero_parcelle` (int), `forme_juridique_libelle`, etc.

### 3. Jointure cadastre → DGFiP pour Marseille (arrondissements)
L'API Carto cadastre retourne `code_arr` (ex: "201") et `com_abs` (ex: "805"). Dans DGFiP, `code_commune` = code_arr, `prefixe` = com_abs. Section sans zéro préfixé ('A' pas '0A').

### 4. Ordre des axes EPSG:4326 dans les filtres WFS
**Critique** : EPSG:4326 impose l'ordre (lat, lon) dans les filtres CQL. Envoyer POINT(lon lat) renvoie 0 résultats (le point tombe en mer). Corriger en POINT({lat} {lon}).

### 5. Noms de champs BD TOPO WFS différents du documenté
`cl_admin` → `cpx_classement_administratif`, `gestionnaire` → `cpx_gestionnaire`, `nom_1_gauche` → `nom_voie_ban_gauche`. Les préfixes `cpx_` indiquent des attributs "complexes" hérités de la modélisation BD TOPO v3.

### 6. Segments classifiés pas forcément les premiers retournés
`cpx_classement_administratif` n'est pas sur tous les segments d'une route. Sur 25 tronçons dans un rayon de 50m, les segments classifiés étaient aux positions 14-21. Nécessite COUNT=25 minimum et tri par présence de classification.

### 7. Lenteur des requêtes parquet distantes
Requêtes sur le parquet France entière (~560MB) prennent 2-7 minutes. **Solution** : télécharger une fois le sous-ensemble dep=13 (6.8MB) en local. Requêtes instantanées ensuite.

---

## Questions ouvertes

1. **Gestionnaire Métropole** : BD TOPO indique "Bouches-du-Rhône" comme gestionnaire des routes départementales, mais la gestion a été transférée à la Métropole Aix-Marseille-Provence. Le champ `cpx_gestionnaire` n'est pas mis à jour avec les transferts de compétence.

2. **Zone BD TOPO vide pour petits espaces publics** : Les petits squares et jardins n'apparaissent pas tous dans `zone_d_activite_ou_d_interet`. Le Square Stalingrad n'y est pas référencé.

3. **Couverture `cpx_classement_administratif`** : < 10% des tronçons dans la zone testée ont un classement administratif renseigné. La majorité des routes communales sont sans classification.

4. **Domanialité non documentée** : Aucune source ne distingue domaine public / domaine privé d'une collectivité. La COMMUNE DE MARSEILLE peut détenir un bien relevant du domaine privé (ex: terrain en réserve foncière).

5. **Temps de réponse API** : Les requêtes WFS BD TOPO prennent 1-3s chacune. Avec 5 requêtes WFS parallèles + cadastre + DGFiP, le temps total est 3-8s par clic. Acceptable pour un POC.

---

## 2026-06-10 (suite) — Refonte « objet principal + contexte »

### Problème identifié
La première version assemblait la fiche **champ par champ**, chaque champ prenant sa meilleure
valeur depuis n'importe quelle source. Sur un point non cadastré au bord d'une rue jouxtant une
école (ex: `#lon=5.373606&lat=43.296957`), on obtenait une chimère : **identité + nature** issues
de la zone « C.F.A. Futur O Sud » (établissement d'enseignement) mais **propriétaire** issu du
tronçon de voirie. L'utilisateur ne savait pas si la fiche parlait de la voirie ou du bâti.

Cause aggravante : la zone était captée par un `DWITHIN(30m)` alors que le clic était **hors** du
polygone.

### Solution
Un point désigne **un seul objet**, déterminé par **containment géométrique** (point-in-polygon
calculé côté serveur sur les géométries GeoJSON, pas par simple proximité) :

1. régime cadastré → **parcelle / bâti** (propriétaire DGFiP) ; enrichie par une zone qui contient
   le point cliqué **ou le centroïde de la parcelle** (robuste au décalage cadastre ↔ BD TOPO).
2. sinon, zone contenant le point → **zone / équipement**.
3. sinon, tronçon → **voirie**.

Tous les champs de la fiche décrivent alors le même objet. Les autres objets détectés passent dans
une section **« À proximité »** avec leur distance approximative (haversine au sommet le plus proche).

### Effets sur les cas de test
- **Square Stalingrad** : nature passe de « Voirie » (approximative, c'était la rue adjacente) à
  « Parcelle cadastrée » + propriétaire SNCF — plus honnête.
- **Parc Borély / DSDEN** : la zone contenant (Borély) ou jouxtant (DSDEN, 9m) reste correctement
  associée ; propriétaire DGFiP inchangé.
- **Cas écran (Rue de la Coutellerie)** : objet principal = **Voirie**, le C.F.A. relégué à ~15m.

### Pièges techniques (suite)
6. **WebGL absent en headless** : le Chromium headless (gstack browse) n'a pas de contexte WebGL,
   donc `new maplibregl.Map()` lève une exception et `map.on('load')` ne se déclenche jamais. Impossible
   de vérifier le rendu carte en headless — vérifier la fiche en appelant `renderFiche()` directement.
7. **`const` top-level invisible à `page.evaluate`** : une `const map` au niveau d'un `<script>`
   classique n'est pas une propriété de `window` ; un `typeof map` via Playwright renvoie « undefined »
   même si l'objet existe. Tester via les `function` déclarées (hoistées sur `window`).

### Partage d'URL
La position cliquée est écrite dans le hash (`#lon=…&lat=…`) et restaurée au chargement, pour
partager une localisation précise.

### Overlay parcellaire cadastral
Ajout d'un fond WMTS IGN `CADASTRALPARCELS.PARCELLAIRE_EXPRESS` (`TILEMATRIXSET=PM` = Web Mercator,
compatible schéma `{z}/{x}/{y}` MapLibre), opacité 0.85, toggle en haut à gauche. Rend visible le
maillage cadastral : le « creux » entre parcelles = domaine public non cadastré. Tuiles
semi-transparentes (alpha moyen ~72/255) : lignes de parcelle opaques, léger lavis ocre sur le bâti.
Vérifié par compositing tuile cadastre + tuile positron (WebGL indisponible en headless browse).

### Objets « à proximité » cliquables (changement de sélection)
Chaque objet à proximité est cliquable et bascule la fiche dessus. Mécanisme :
- Chaque entrée porte un **point représentatif** (`point`) : sommet de tronçon le plus proche pour la
  voirie, centroïde du polygone pour la zone/parcelle.
- Le clic relance `/api/espace-public?lon&lat&focus=<type>` à ce point. Le **paramètre `focus`**
  force le type d'objet principal — nécessaire car le seul point représentatif ne suffit pas (ex:
  sur le Parc Borély, le sommet de voirie le plus proche tombe **dans** la grande parcelle → sans
  `focus`, la résolution reste « parcelle »).
- L'objet précédemment principal (et la parcelle quand on regarde une voirie/zone sur sol cadastré)
  est ajouté à « À proximité » → navigation aller-retour possible.
- Branche zone rendue **régime-aware** : si la zone repose sur une parcelle cadastrée, le
  propriétaire vient du DGFiP (ex: C.F.A. Futur O Sud → SCI Marseille City), sinon domaine public.
- `focus` est répercuté dans le hash d'URL (partage d'une sélection précise).

### Bug : tronçon sélectionné ≠ le plus proche
Sur `#lon=5.380091&lat=43.252351`, l'app sélectionnait « Avenue joseph vidal » (37 m) au lieu de
« Impasse du docteur bonfils » (2,5 m). Cause : `extract_troncon_info` choisissait `features[0]`
(ordre WFS) ou « le premier classé », jamais le plus proche — aucun tri par distance. Comme les 4
tronçons du lot étaient non classés, il prenait le premier renvoyé par le WFS.

Correctif :
- distance **point → polyligne** exacte (`geometry_distance_m`, projection équirectangulaire +
  distance au segment, pas seulement aux sommets) → sélection du tronçon réellement le plus proche.
- le classement administratif vient du tronçon le plus proche ; s'il est absent mais qu'un segment
  de **même nom** est classé, on l'adopte (récupère les départementales sans emprunter le classement
  d'une autre voie). Vérifié : D2 « Boulevard de plombieres » conserve Département + gestionnaire.
- effet de bord assumé : aux carrefours, c'est la voie géométriquement la plus proche qui gagne
  (ex: point Coutellerie → « Rue de la République » à 1 m plutôt que Coutellerie à 4 m).

### État initial épuré (carte plein écran)
La barre de recherche est sortie du panneau et **flotte sur la carte** (haut-gauche), avec un hint
« ou cliquez sur la carte ». Le panneau de droite est **masqué** tant qu'aucun point n'est
sélectionné (`#panel.open` ajouté au premier `fetchFiche`), donc la carte occupe tout l'écran. Un
bouton `×` ferme le panneau et revient à l'état initial. Toggle cadastre déplacé en bas-gauche.

### Recherche d'une voie → sélectionner la voirie, pas une parcelle riveraine
La BAN renvoie un point ; à ce point, le containment pouvait sélectionner une parcelle voisine plutôt
que la voie cherchée (reproduit sur « Rue Grignan » : point BAN tombé sur la parcelle 0B 0257). Fix :
quand le résultat BAN est de **type `street`**, `selectAddress` force `focus=voirie` → la résolution
prend le tronçon le plus proche (la voie). No-op sûr quand le point est déjà sur la chaussée. Les
résultats `housenumber` (adresse précise) gardent la résolution naturelle (le bâti).

### Sélecteur de fonds de carte (dont orthophotos)
Le style MapLibre est passé d'un style vectoriel unique (CARTO positron) à un **style raster
multi-sources** avec 3 fonds commutables par visibilité de couche (pas de `setStyle`, donc les
overlays cadastre/surbrillances restent en place) :
- Plan clair : CARTO `light_all` (raster).
- Plan IGN : WMTS `GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2` (PNG).
- Photo aérienne : WMTS `ORTHOIMAGERY.ORTHOPHOTOS` (JPEG).
Boutons regroupés avec le toggle cadastre dans un bloc `#map-controls` bas-gauche. Le parcellaire se
superpose à tous les fonds ; ortho + cadastre = parcelles sur le bâti réel.
