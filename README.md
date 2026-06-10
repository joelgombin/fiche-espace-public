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

```
point (lon, lat)
│
├── 1. API Carto cadastre (IGN) — le point est-il dans une parcelle ?
│   ├── OUI → régime "cadastré"
│   │   └── lookup DuckDB → parquet DGFiP personnes morales (dep=13 local)
│   │       → propriétaire (dénomination + forme juridique) [confiance HAUTE]
│   └── NON → régime "non cadastré" → domaine public probable
│
├── 2. BD TOPO WFS (IGN) — troncon_de_route (50m radius, COUNT=25)
│   └── cpx_classement_administratif + cpx_gestionnaire + nom_voie_ban_*
│       → inférence propriétaire voirie [confiance HAUTE/MOYENNE/FAIBLE]
│
├── 3. BD TOPO WFS — zone_d_activite_ou_d_interet (30m radius)
│   └── nature + toponyme (Espace public, Mairie, Collège, Stade…)
│
├── 4. BD TOPO WFS — cimetiere, terrain_de_sport (30m radius)
│
└── 5. OSM Overpass — leisure, place, highway, operator, owner
```

## Sources de données

| Source | Usage | Licence |
|--------|-------|---------|
| BAN (api-adresse.data.gouv.fr) | Géocodage adresse | LO 2.0 |
| API Carto IGN — cadastre | Parcelle cadastrale au point | LO 2.0 |
| DGFiP — Personnes morales (parquet) | Propriétaire des parcelles publiques | LO 2.0 |
| BD TOPO v3 IGN via WFS Géoplateforme | Voirie, zones d'activité, équipements | LO 2.0 |
| OpenStreetMap / Overpass | Complément nature et opérateur | ODbL |

## Cas de test validés (Marseille)

| Cas | Coordonnées | Résultat |
|-----|-------------|---------|
| Square Stalingrad | 5.3803, 43.3025 | SNCF propriétaire (données fiscales, HAUTE) |
| Parc Borély | 5.383, 43.261 | Commune de Marseille, Espace public (HAUTE) |
| Rue communale (Canebière) | 5.371, 43.2973 | Non-cadastré, domaine public, Place Victor Gelu |
| Route départementale | 5.37928, 43.31882 | Département, gestionnaire Bouches-du-Rhône |
| Équipement État (DSDEN) | 5.3783, 43.3027 | État — DIE propriétaire (HAUTE) |
| Parcelle privée | 5.382, 43.295 | Propriétaire non répertorié (personne physique probable) |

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
