# POC — Fiche espace public

Application web qui, pour un point cliqué sur une carte, affiche tout ce que les données ouvertes permettent de savoir sur l'espace public : nature, propriétaire, gestionnaire, avec sources et niveaux de confiance.

## Démarrage rapide

```bash
# 1. Installer les dépendances
uv sync

# 2. Télécharger les données DGFiP localement (dep=13, ~6.8MB, ~2min)
uv run python download_data.py

# 3. Lancer l'application
uv run uvicorn app:app --port 8765

# Ouvrir http://localhost:8765
```

## Architecture

Toutes les sources sont interrogées en parallèle, puis **un seul objet principal** est déterminé
par *containment géométrique* (le point est-il **dans** le polygone ?), de sorte que tous les champs
de la fiche (nature, propriétaire, gestionnaire) décrivent **le même objet**. Les autres objets
détectés sont listés à part, en « À proximité », avec leur distance.

```
point (lon, lat) — sources interrogées en parallèle
│
├── API Carto cadastre (IGN) — parcelle au point ? → régime cadastré / non cadastré
│   └── si cadastré : lookup DuckDB → parquet DGFiP personnes morales (dep=13 local)
│
├── BD TOPO WFS — troncon_de_route (50m, COUNT=25)
├── BD TOPO WFS — zone_d_activite_ou_d_interet (30m) + cimetiere + terrain_de_sport
└── OSM Overpass (données brutes)

→ Détermination de l'OBJET PRINCIPAL (containment, pas proximité) :
   1. cadastré            → Parcelle / bâti   (propriétaire DGFiP [HAUTE])
                            enrichie par une zone contenant le point OU le centroïde parcelle
   2. zone contient point → Zone / équipement (domaine public probable [FAIBLE])
   3. sinon tronçon       → Voirie            (propriétaire inféré du classement administratif)

→ Les autres objets (zone à proximité, voirie adjacente…) → section « À proximité » + distance
```

L'objet principal est mis en évidence sur la carte (parcelle verte / zone violette / voirie rouge) ;
les objets « à proximité » sont estompés. La position cliquée est partageable via l'URL
(`#lon=…&lat=…`).

**Overlay parcellaire** : les limites cadastrales (IGN Parcellaire Express, WMTS) sont affichées en
fond (toggle en haut à gauche). Le « plein » (maillage de parcelles) est cadastré ; le « creux »
(voirie, places) relève du domaine public non cadastré — utile pour interpréter le régime d'un point.

**Objets à proximité cliquables** : chaque objet listé en « À proximité » est cliquable et bascule
la fiche dessus (paramètre `focus` qui force le type d'objet principal + point représentatif). L'objet
quitté reste listé pour revenir. Le propriétaire d'une zone est régime-aware (DGFiP si la zone repose
sur une parcelle cadastrée, sinon domaine public probable).

**Fonds de carte** : sélecteur Plan clair (CARTO Positron) / Plan IGN / Photo aérienne (orthophotos
IGN), tous en raster WMTS. Le parcellaire cadastral se superpose à n'importe quel fond — l'ortho +
cadastre montre les parcelles sur le bâti réel.

## Sources de données

| Source | Usage | Licence |
|--------|-------|---------|
| BAN (api-adresse.data.gouv.fr) | Géocodage adresse | LO 2.0 |
| API Carto IGN — cadastre | Parcelle cadastrale au point | LO 2.0 |
| DGFiP — Personnes morales (parquet) | Propriétaire des parcelles publiques | LO 2.0 |
| BD TOPO v3 IGN via WFS Géoplateforme | Voirie, zones d'activité, équipements | LO 2.0 |
| OpenStreetMap / Overpass | Complément nature et opérateur | ODbL |

## Cas de test validés (Marseille)

| Cas | Coordonnées | Objet principal | Résultat |
|-----|-------------|-----------------|---------|
| Square Stalingrad | 5.3803, 43.3025 | Parcelle / bâti | SNCF propriétaire (données fiscales, HAUTE) |
| Parc Borély | 5.383, 43.261 | Parcelle / bâti | Commune de Marseille, nature « Espace public » (HAUTE) |
| Rue communale (Canebière) | 5.371, 43.2973 | Zone / équipement | Place Victor Gelu, Espace public, domaine public probable |
| Route départementale | 5.37928, 43.31882 | Voirie | Boulevard de Plombières, Département, gestionnaire B.-du-Rhône |
| Équipement État (DSDEN) | 5.3783, 43.3027 | Parcelle / bâti | État — DIE propriétaire (HAUTE) ; DSDEN à ~9m en proximité |
| Parcelle privée | 5.382, 43.295 | Parcelle / bâti | Propriétaire non répertorié (personne physique probable) |

## Pièges techniques découverts

1. **Ordre des axes WFS EPSG:4326** : les filtres CQL doivent utiliser `POINT(lat lon)` et non `POINT(lon lat)` — sinon 0 résultats.
2. **Noms de champs BD TOPO WFS v3** : `cpx_classement_administratif` (pas `cl_admin`), `cpx_gestionnaire` (pas `gestionnaire`), `nom_voie_ban_gauche` (pas `nom_1_gauche`).
3. **Jointure DGFiP pour Marseille** : utiliser `code_arr` comme `code_commune` et `com_abs` comme `prefixe`; section sans zéro préfixé ('A' et non '0A').
4. **Parquet DGFiP** : télécharger localement le sous-ensemble dep=13 (6.8MB) — les requêtes sur le fichier national distant prennent 2-7 minutes.
5. **Classement routier partiel** : `cpx_classement_administratif` est absent sur ~90% des tronçons. Les routes classées (nationales, départementales) sont dans les positions 14-25 sur 25 résultats — nécessite COUNT élevé.

## Limites connues (affichées dans l'UI)

- **Domanialité inconnue** : « propriétaire : Commune de X » ne dit pas si le bien relève du domaine public ou du domaine privé de la commune.
- **Gestionnaire BD TOPO daté** : les transferts de compétence (ex: routes départementales → Métropole) ne sont pas toujours répercutés.
- **DGFiP millésimé** : mutations récentes absentes.
- **Petits espaces publics** : squares et jardins de quartier absent de BD TOPO zone_d_activite.

## Structure du projet

```
fiche-espace-public/
├── app.py              # FastAPI backend + logique de résolution
├── download_data.py    # Script de téléchargement données DGFiP dep=13
├── pyproject.toml
├── data/
│   └── dgfip_13_personnes_morales.parquet   # Généré par download_data.py
├── static/
│   └── index.html      # Frontend MapLibre GL JS
└── notes.md            # Notes d'investigation détaillées
```
