"""
POC — Fiche espace public
Qualifie un espace public à partir des données ouvertes.
"""

import asyncio
import json
import urllib.parse
from contextlib import asynccontextmanager
from typing import Any

import duckdb
import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    if _http_client and not _http_client.is_closed:
        await _http_client.aclose()


app = FastAPI(title="Fiche espace public", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

# ---------- helpers ----------

_http_client: httpx.AsyncClient | None = None


async def get_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(timeout=15.0)
    return _http_client



# Simple in-memory cache: (url, params_str) -> response_json
_api_cache: dict[str, Any] = {}


async def cached_get(url: str, params: dict | None = None) -> Any:
    key = url + "?" + urllib.parse.urlencode(params or {})
    if key in _api_cache:
        return _api_cache[key]
    client = await get_client()
    r = await client.get(url, params=params)
    r.raise_for_status()
    data = r.json()
    _api_cache[key] = data
    return data


# ---------- DuckDB parquet personnes morales ----------

# Fichier distant (fallback) ou local (préféré)
PARQUET_REMOTE = "https://static.data.gouv.fr/resources/fichiers-des-locaux-et-des-parcelles-des-personnes-morales-version-unifiee/20251103-131324/parcelles-personnes-morales-latest.parquet"
PARQUET_LOCAL = "data/dgfip_13_personnes_morales.parquet"

# Cache DuckDB connection pour le fichier local
_duckdb_con: duckdb.DuckDBPyConnection | None = None


def get_duckdb_con() -> duckdb.DuckDBPyConnection:
    global _duckdb_con
    if _duckdb_con is None:
        _duckdb_con = duckdb.connect()
        _duckdb_con.execute("INSTALL httpfs; LOAD httpfs;")
    return _duckdb_con


def normalize_section(section: str) -> str:
    """
    Normalise la section cadastrale pour le lookup DGFiP.
    '0A' → 'A', '0B' → 'B', 'AB' → 'AB', 'A' → 'A'
    Dans le DGFiP, les sections alphabétiques simples sont sans zéro préfixé.
    """
    s = section.upper().strip()
    # Si format '0X' (1 chiffre + 1 lettre), strip le zéro
    if len(s) == 2 and s[0] == '0' and s[1].isalpha():
        return s[1]
    return s


def query_personnes_morales(
    dep: str,
    code_arr: str,  # code arrondissement (ex: '201' pour Marseille 1er) ou code_com standard
    com_abs: str | None,  # commune absorbée (prefixe DGFiP, ex: '805') — None si commune normale
    section: str,
    numero: str,
) -> list[dict]:
    """
    Interroge le parquet DGFiP des personnes morales.
    Colonnes DGFiP: departement, code_commune, code_insee, prefixe, section (str), numero_parcelle (int),
                    denomination, forme_juridique_libelle, code_droit_libelle, groupe_personne_libelle
    """
    section_norm = normalize_section(section)
    try:
        numero_int = int(str(numero).strip())
    except ValueError:
        return [{"error": f"Numéro de parcelle invalide: {numero}"}]

    import os
    use_local = os.path.exists(PARQUET_LOCAL)
    parquet_src = f"'{PARQUET_LOCAL}'" if use_local else f"'{PARQUET_REMOTE}'"

    where_dep = "" if use_local else f"departement = '{dep}' AND "
    where_prefixe = f"AND prefixe = '{com_abs}'" if com_abs else ""

    try:
        con = get_duckdb_con()
        query = f"""
            SELECT departement, code_commune, code_insee, prefixe, section, numero_parcelle,
                   denomination, forme_juridique_libelle, code_droit_libelle, groupe_personne_libelle
            FROM read_parquet({parquet_src})
            WHERE {where_dep}code_commune = '{code_arr}'
              {where_prefixe}
              AND UPPER(TRIM(section)) = '{section_norm}'
              AND numero_parcelle = {numero_int}
            LIMIT 10
        """
        result = con.execute(query).fetchdf()
        return result.to_dict(orient="records")
    except Exception as e:
        return [{"error": str(e)}]


# ---------- API Carto cadastre ----------

async def get_cadastre_parcelle(lon: float, lat: float) -> dict:
    """Cherche la parcelle cadastrale au point (lon, lat)."""
    geom = json.dumps({"type": "Point", "coordinates": [lon, lat]})
    url = "https://apicarto.ign.fr/api/cadastre/parcelle"
    try:
        data = await cached_get(url, {"geom": geom})
        return {"success": True, "data": data}
    except Exception as e:
        return {"success": False, "error": str(e), "data": None}


# ---------- BD TOPO WFS ----------

WFS_BASE = "https://data.geopf.fr/wfs/ows"


async def wfs_query(typename: str, cql_filter: str, max_features: int = 5) -> dict:
    """Requête WFS Géoplateforme BD TOPO."""
    filter_encoded = urllib.parse.quote(cql_filter, safe="")
    params = {
        "SERVICE": "WFS",
        "VERSION": "2.0.0",
        "REQUEST": "GetFeature",
        "TYPENAMES": typename,
        "CQL_FILTER": cql_filter,
        "OUTPUTFORMAT": "application/json",
        "SRSNAME": "EPSG:4326",
        "COUNT": str(max_features),
    }
    # On encode manuellement le CQL_FILTER pour éviter le problème des espaces en +
    base_params = {k: v for k, v in params.items() if k != "CQL_FILTER"}
    query_string = urllib.parse.urlencode(base_params) + "&CQL_FILTER=" + filter_encoded
    url = WFS_BASE + "?" + query_string
    try:
        client = await get_client()
        r = await client.get(url)
        r.raise_for_status()
        return {"success": True, "data": r.json()}
    except Exception as e:
        return {"success": False, "error": str(e), "data": None}


async def get_troncon_route(lon: float, lat: float, distance_m: int = 50) -> dict:
    """Tronçons de route dans un rayon de distance_m mètres.
    Note: EPSG:4326 uses (lat, lon) axis order in CQL filters.
    On récupère 10 tronçons pour maximiser les chances de trouver un tronçon classifié."""
    cql = f"DWITHIN(geometrie,POINT({lat} {lon}),{distance_m},meters)"
    return await wfs_query("BDTOPO_V3:troncon_de_route", cql, max_features=25)


async def get_zone_activite(lon: float, lat: float) -> dict:
    """Zone d'activité ou d'intérêt contenant ou proche du point (rayon 30m)."""
    # DWITHIN plus robuste qu'INTERSECTS quand le clic est légèrement hors du polygone
    cql = f"DWITHIN(geometrie,POINT({lat} {lon}),30,meters)"
    return await wfs_query("BDTOPO_V3:zone_d_activite_ou_d_interet", cql, max_features=5)


async def get_cimetiere(lon: float, lat: float) -> dict:
    """Cimetière à proximité du point."""
    cql = f"DWITHIN(geometrie,POINT({lat} {lon}),30,meters)"
    return await wfs_query("BDTOPO_V3:cimetiere", cql, max_features=3)


async def get_terrain_sport(lon: float, lat: float) -> dict:
    """Terrain de sport à proximité du point."""
    cql = f"DWITHIN(geometrie,POINT({lat} {lon}),30,meters)"
    return await wfs_query("BDTOPO_V3:terrain_de_sport", cql, max_features=3)


# ---------- OSM Overpass ----------

async def get_osm_features(lon: float, lat: float, radius: int = 30) -> dict:
    """Objets OSM à proximité (leisure, place, highway=pedestrian)."""
    query = f"""
[out:json][timeout:10];
(
  node(around:{radius},{lat},{lon})[leisure~"park|garden|pitch|playground"];
  way(around:{radius},{lat},{lon})[leisure~"park|garden|pitch|playground"];
  relation(around:{radius},{lat},{lon})[leisure~"park|garden|pitch|playground"];
  node(around:{radius},{lat},{lon})[place~"square|pedestrian"];
  way(around:{radius},{lat},{lon})[place~"square|pedestrian"];
  way(around:{radius},{lat},{lon})[highway="pedestrian"];
  way(around:{radius},{lat},{lon})[highway="footway"];
  node(around:{radius},{lat},{lon})[amenity~"school|hospital|townhall"];
  way(around:{radius},{lat},{lon})[amenity~"school|hospital|townhall"];
  way(around:{radius},{lat},{lon})[landuse~"cemetery|park|recreation_ground"];
  relation(around:{radius},{lat},{lon})[landuse~"cemetery|park|recreation_ground"];
);
out body;
>;
out skel qt;
""".strip()
    try:
        client = await get_client()
        r = await client.post(
            "https://overpass-api.de/api/interpreter",
            data={"data": query},
        )
        r.raise_for_status()
        return {"success": True, "data": r.json()}
    except Exception as e:
        return {"success": False, "error": str(e), "data": None}


# ---------- Logique de résolution ----------

def infer_proprietaire_voirie(cl_admin: str | None, prive: bool | None, gestionnaire: str | None) -> dict:
    """Inférence du propriétaire de la voirie à partir du classement administratif."""
    if prive:
        return {
            "proprietaire": "Voie privée",
            "confiance": "MOYENNE",
            "source": "BD TOPO (champ prive=true)",
        }
    # BD TOPO WFS v3: cpx_classement_administratif values
    mapping = {
        "Autoroute": {
            "proprietaire": "État ou société concessionnaire",
            "confiance": "MOYENNE",
            "source": "BD TOPO (cpx_classement_administratif=Autoroute) — inférence",
        },
        "Nationale": {
            "proprietaire": "État",
            "confiance": "MOYENNE",
            "source": "BD TOPO (cpx_classement_administratif=Nationale) — inférence",
        },
        "Départementale": {
            "proprietaire": "Département",
            "confiance": "MOYENNE",
            "source": "BD TOPO (cpx_classement_administratif=Départementale) — inférence",
        },
    }
    result = mapping.get(
        cl_admin or "",
        {
            "proprietaire": "Commune ou intercommunalité (voirie communale probable)",
            "confiance": "FAIBLE",
            "source": "BD TOPO (cpx_classement_administratif non renseigné) — inférence",
        },
    )
    if gestionnaire:
        result["gestionnaire"] = gestionnaire
    return result


def extract_troncon_info(wfs_result: dict) -> dict | None:
    """Extrait les informations pertinentes du tronçon le plus proche.
    Note: BD TOPO WFS v3 utilise cpx_classement_administratif, cpx_gestionnaire,
    nom_voie_ban_gauche — et non cl_admin, gestionnaire, nom_1_gauche."""
    if not wfs_result.get("success") or not wfs_result.get("data"):
        return None
    features = wfs_result["data"].get("features", [])
    if not features:
        return None
    # Préférer le tronçon avec un classement administratif renseigné
    features_with_admin = [f for f in features if f.get("properties", {}).get("cpx_classement_administratif")]
    feat = features_with_admin[0] if features_with_admin else features[0]
    props = feat.get("properties", {})
    return {
        "nature": props.get("nature"),
        "cl_admin": props.get("cpx_classement_administratif"),
        "gestionnaire": props.get("cpx_gestionnaire"),
        "numero_route": props.get("cpx_numero"),
        "prive": props.get("prive"),
        "importance": props.get("importance"),
        "urbain": props.get("urbain"),
        "nom_voie": (
            props.get("nom_voie_ban_gauche")
            or props.get("nom_voie_ban_droite")
            or props.get("alias_gauche")
            or props.get("alias_droite")
        ),
        "geometry": feat.get("geometry"),
    }


def extract_zone_info(wfs_result: dict) -> dict | None:
    """
    Extrait les informations de la zone d'activité ou d'intérêt.
    Priorise les natures les plus pertinentes pour l'espace public.
    """
    if not wfs_result.get("success") or not wfs_result.get("data"):
        return None
    features = wfs_result["data"].get("features", [])
    if not features:
        return None

    # Ordre de priorité des natures
    priority_natures = [
        "Espace public", "Parc ou jardin", "Cimetière",
        "Terrain de sport", "Stade", "Hippodrome",
        "Mairie", "Hôtel de ville", "Collège", "Lycée",
        "Enseignement primaire", "Enseignement supérieur",
        "Hôpital", "Caserne", "Établissement pénitentiaire",
    ]
    priority_order = {n: i for i, n in enumerate(priority_natures)}

    def sort_key(f: dict) -> int:
        nature = f.get("properties", {}).get("nature", "")
        return priority_order.get(nature, 999)

    features_sorted = sorted(features, key=sort_key)
    feat = features_sorted[0]
    props = feat.get("properties", {})
    return {
        "nature": props.get("nature"),
        "toponyme": props.get("toponyme"),
        "categorie": props.get("categorie"),
        "all_zones": [
            {"nature": f.get("properties", {}).get("nature"), "toponyme": f.get("properties", {}).get("toponyme")}
            for f in features
        ],
        "geometry": feat.get("geometry"),
    }


def extract_osm_info(osm_result: dict) -> list[dict]:
    """Extrait les infos OSM pertinentes."""
    if not osm_result.get("success") or not osm_result.get("data"):
        return []
    elements = osm_result["data"].get("elements", [])
    infos = []
    for el in elements:
        tags = el.get("tags", {})
        if not tags:
            continue
        info = {
            "type": el.get("type"),
            "id": el.get("id"),
            "tags": {k: v for k, v in tags.items() if k in [
                "name", "leisure", "place", "highway", "amenity", "landuse",
                "operator", "owner", "access"
            ]},
        }
        if info["tags"]:
            infos.append(info)
    return infos[:5]


# ---------- Endpoint principal ----------

@app.get("/api/espace-public")
async def fiche_espace_public(
    lon: float = Query(..., description="Longitude (WGS84)"),
    lat: float = Query(..., description="Latitude (WGS84)"),
):
    """
    Retourne la fiche espace public pour le point (lon, lat).
    Résolution en cascade : cadastre → DGFiP → BD TOPO → OSM.
    """
    # Lancer les requêtes en parallèle (sauf DGFiP qui dépend du cadastre)
    cadastre_task = asyncio.create_task(get_cadastre_parcelle(lon, lat))
    troncon_task = asyncio.create_task(get_troncon_route(lon, lat))
    zone_task = asyncio.create_task(get_zone_activite(lon, lat))
    cimetiere_task = asyncio.create_task(get_cimetiere(lon, lat))
    terrain_task = asyncio.create_task(get_terrain_sport(lon, lat))
    osm_task = asyncio.create_task(get_osm_features(lon, lat))

    cadastre_result = await cadastre_task
    troncon_result = await troncon_task
    zone_result = await zone_task
    cimetiere_result = await cimetiere_task
    terrain_result = await terrain_task
    osm_result = await osm_task

    # --- Régime cadastral ---
    parcelle = None
    regime = "non_cadastre"
    parcelle_features = []
    dgfip_result = {"records": [], "queried": False}

    if cadastre_result.get("success") and cadastre_result.get("data"):
        features = cadastre_result["data"].get("features", [])
        if features:
            regime = "cadastre"
            parcelle = features[0].get("properties", {})
            parcelle_features = features

            # Lookup DGFiP
            if parcelle:
                code_dep = parcelle.get("code_dep", "")
                # Pour Marseille/Paris/Lyon: utiliser code_arr (arrondissement) comme code_commune
                # et com_abs comme prefixe. Pour les autres communes: code_com comme code_commune.
                code_arr = parcelle.get("code_arr")
                com_abs = parcelle.get("com_abs")
                code_com = parcelle.get("code_com", "")
                # code_arr est présent uniquement pour les PLM (Paris/Lyon/Marseille)
                dgfip_code_commune = code_arr if code_arr else code_com
                dgfip_prefixe = com_abs if code_arr else None  # prefixe = com_abs seulement si PLM
                section = parcelle.get("section", "")
                numero = parcelle.get("numero", "")

                records = await asyncio.get_event_loop().run_in_executor(
                    None,
                    query_personnes_morales,
                    code_dep,
                    dgfip_code_commune,
                    dgfip_prefixe,
                    section,
                    numero,
                )
                dgfip_result = {"records": records, "queried": True, "params": {
                    "dep": code_dep, "code_commune": dgfip_code_commune,
                    "prefixe": dgfip_prefixe, "section": section, "numero": numero
                }}

    # --- Construction de la fiche ---
    troncon_info = extract_troncon_info(troncon_result)
    zone_info = extract_zone_info(zone_result)
    osm_infos = extract_osm_info(osm_result)

    # Cimetière
    cimetiere_info = None
    if cimetiere_result.get("success") and cimetiere_result.get("data"):
        feats = cimetiere_result["data"].get("features", [])
        if feats:
            cimetiere_info = feats[0].get("properties", {})

    # Terrain de sport
    terrain_info = None
    if terrain_result.get("success") and terrain_result.get("data"):
        feats = terrain_result["data"].get("features", [])
        if feats:
            terrain_info = feats[0].get("properties", {})

    # --- Identité ---
    nom_voie = None
    if troncon_info:
        nom_voie = troncon_info.get("nom_voie")
    if zone_info and zone_info.get("toponyme"):
        nom_voie = zone_info["toponyme"]
    if cimetiere_info and cimetiere_info.get("toponyme"):
        nom_voie = cimetiere_info["toponyme"]

    # --- Nature ---
    nature = None
    nature_source = None
    nature_confiance = None

    if zone_info and zone_info.get("nature"):
        nature = zone_info["nature"]
        nature_source = "BD TOPO zone_d_activite_ou_d_interet"
        nature_confiance = "HAUTE"
    elif cimetiere_info:
        nature = "Cimetière"
        nature_source = "BD TOPO cimetiere"
        nature_confiance = "HAUTE"
    elif terrain_info:
        nature = "Terrain de sport"
        nature_source = "BD TOPO terrain_de_sport"
        nature_confiance = "HAUTE"
    elif troncon_info:
        troncon_nature = troncon_info.get("nature", "")
        if troncon_nature:
            nature = f"Voirie — {troncon_nature}"
        else:
            nature = "Voirie"
        nature_source = "BD TOPO troncon_de_route"
        nature_confiance = "HAUTE"
    elif osm_infos:
        osm_tags = osm_infos[0].get("tags", {})
        if osm_tags.get("leisure"):
            nature = f"OSM: {osm_tags['leisure']}"
        elif osm_tags.get("landuse"):
            nature = f"OSM: {osm_tags['landuse']}"
        elif osm_tags.get("highway"):
            nature = f"OSM: voirie ({osm_tags['highway']})"
        nature_source = "OpenStreetMap (Overpass)"
        nature_confiance = "INDICATIVE"

    # --- Propriétaire ---
    proprietaire = None
    proprietaire_source = None
    proprietaire_confiance = None
    gestionnaire = None

    if regime == "cadastre":
        if dgfip_result["records"] and not dgfip_result["records"][0].get("error"):
            rec = dgfip_result["records"][0]
            proprietaire = rec.get("denomination", "N/A")
            forme_juridique = rec.get("forme_juridique_libelle", "")
            droit = rec.get("code_droit_libelle", "")
            if forme_juridique:
                proprietaire += f" ({forme_juridique})"
            if droit:
                proprietaire += f" — {droit}"
            proprietaire_source = "Fichiers DGFiP personnes morales (données fiscales)"
            proprietaire_confiance = "HAUTE"
        else:
            proprietaire = "Propriétaire non répertorié — probablement personne physique (les personnes physiques ne figurent pas dans le fichier DGFiP des personnes morales)"
            proprietaire_source = "Fichiers DGFiP personnes morales (absence = personne physique probable)"
            proprietaire_confiance = "MOYENNE"
    else:
        # Régime non cadastré — inférence voirie
        if troncon_info:
            infer = infer_proprietaire_voirie(
                troncon_info.get("cl_admin"),
                troncon_info.get("prive"),
                troncon_info.get("gestionnaire"),
            )
            proprietaire = infer["proprietaire"]
            proprietaire_source = infer["source"]
            proprietaire_confiance = infer["confiance"]
            gestionnaire = infer.get("gestionnaire")
        else:
            proprietaire = "Domaine public probable (point hors parcelle cadastrale, voirie non identifiée)"
            proprietaire_source = "Inférence (absence de parcelle cadastrale)"
            proprietaire_confiance = "FAIBLE"

    # Gestionnaire depuis BD TOPO si dispo
    if troncon_info and troncon_info.get("gestionnaire") and not gestionnaire:
        gestionnaire = troncon_info["gestionnaire"]

    fiche = {
        "coordonnees": {"lon": lon, "lat": lat},
        "regime": regime,
        "identite": {
            "nom": nom_voie,
            "source": "BD TOPO" if nom_voie else None,
        },
        "nature": {
            "valeur": nature,
            "source": nature_source,
            "confiance": nature_confiance,
        },
        "proprietaire": {
            "valeur": proprietaire,
            "source": proprietaire_source,
            "confiance": proprietaire_confiance,
        },
        "gestionnaire": {
            "valeur": gestionnaire,
            "source": "BD TOPO troncon_de_route" if gestionnaire else None,
            "confiance": "MOYENNE" if gestionnaire else None,
        },
        "disclaimer": [
            "La domanialité (domaine public vs domaine privé de la collectivité) n'existe dans aucune source nationale ouverte — 'propriétaire : Commune de X' ne dit pas si le bien relève du domaine public ou du domaine privé de la commune.",
            "Le champ gestionnaire BD TOPO est fiable sur les routes classées, souvent vide ou daté sur la voirie communale (transferts aux métropoles pas toujours répercutés).",
            "Le fichier DGFiP personnes morales est millésimé annuellement : mutations récentes absentes.",
        ],
        "donnees_brutes": {
            "cadastre": cadastre_result,
            "dgfip_personnes_morales": dgfip_result,
            "bdtopo_troncon_route": troncon_result,
            "bdtopo_zone_activite": zone_result,
            "bdtopo_cimetiere": cimetiere_result,
            "bdtopo_terrain_sport": terrain_result,
            "osm_overpass": osm_result,
        },
        "geometries": {
            "parcelle": parcelle_features[0].get("geometry") if parcelle_features else None,
            "troncon": troncon_info.get("geometry") if troncon_info else None,
            "zone": zone_info.get("geometry") if zone_info else None,
        },
    }

    return fiche


# ---------- Géocodage BAN ----------

@app.get("/api/geocode")
async def geocode(q: str = Query(..., description="Adresse à géocoder")):
    """Géocode une adresse via la BAN."""
    try:
        data = await cached_get(
            "https://api-adresse.data.gouv.fr/search/",
            {"q": q, "limit": "5"},
        )
        return data
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))


# ---------- Fichiers statiques ----------

app.mount("/", StaticFiles(directory="static", html=True), name="static")
