"""
POC — Fiche espace public
Qualifie un espace public à partir des données ouvertes.
"""

import asyncio
import json
import math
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


def extract_troncon_info(wfs_result: dict, lon: float, lat: float) -> dict | None:
    """Extrait les informations du tronçon de route le plus PROCHE du point (= la route sur
    laquelle le point se trouve), et non un tronçon classé arbitrairement plus loin.
    Note: BD TOPO WFS v3 utilise cpx_classement_administratif, cpx_gestionnaire,
    nom_voie_ban_gauche — et non cl_admin, gestionnaire, nom_1_gauche."""
    if not wfs_result.get("success") or not wfs_result.get("data"):
        return None
    features = wfs_result["data"].get("features", [])
    if not features:
        return None

    def feat_name(p: dict) -> str | None:
        return (
            p.get("nom_voie_ban_gauche")
            or p.get("nom_voie_ban_droite")
            or p.get("alias_gauche")
            or p.get("alias_droite")
        )

    # Tri par distance réelle point → polyligne : le plus proche = la route au point.
    def dist(f: dict) -> float:
        d = geometry_distance_m(lon, lat, f.get("geometry"))
        return d if d is not None else 1e18

    features_sorted = sorted(features, key=dist)
    feat = features_sorted[0]
    props = feat.get("properties", {})

    # Nom : celui du tronçon le plus proche, sinon premier segment nommé (segments d'une même voie).
    nom_voie = feat_name(props)
    if not nom_voie:
        for f in features_sorted:
            n = feat_name(f.get("properties", {}))
            if n:
                nom_voie = n
                break

    # Classement administratif : celui du tronçon le plus proche. S'il est absent mais qu'un
    # segment de MÊME nom porte un classement (fréquent : seuls certains segments sont classés),
    # on l'adopte — sans jamais emprunter le classement d'une AUTRE voie plus loin.
    cl_admin = props.get("cpx_classement_administratif")
    gestionnaire = props.get("cpx_gestionnaire")
    numero_route = props.get("cpx_numero")
    if not cl_admin and nom_voie:
        for f in features_sorted:
            p = f.get("properties", {})
            if p.get("cpx_classement_administratif") and feat_name(p) == nom_voie:
                cl_admin = p.get("cpx_classement_administratif")
                gestionnaire = gestionnaire or p.get("cpx_gestionnaire")
                numero_route = numero_route or p.get("cpx_numero")
                break

    return {
        "nature": props.get("nature"),
        "cl_admin": cl_admin,
        "gestionnaire": gestionnaire,
        "numero_route": numero_route,
        "prive": props.get("prive"),
        "importance": props.get("importance"),
        "urbain": props.get("urbain"),
        "nom_voie": nom_voie,
        "geometry": feat.get("geometry"),
    }


# ---------- Géométrie : containment & distance ----------

def _ring_contains(x: float, y: float, ring: list) -> bool:
    """Ray casting : le point (x=lon, y=lat) est-il dans l'anneau ?"""
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-15) + xi):
            inside = not inside
        j = i
    return inside


def _rings_contains(lon: float, lat: float, rings: list) -> bool:
    """Polygone GeoJSON : anneau extérieur moins les trous."""
    if not rings:
        return False
    if not _ring_contains(lon, lat, rings[0]):
        return False
    return not any(_ring_contains(lon, lat, hole) for hole in rings[1:])


def point_in_geometry(lon: float, lat: float, geometry: dict | None) -> bool:
    """Le point est-il à l'intérieur d'un Polygon / MultiPolygon GeoJSON ?"""
    if not geometry:
        return False
    gtype = geometry.get("type")
    coords = geometry.get("coordinates") or []
    if gtype == "Polygon":
        return _rings_contains(lon, lat, coords)
    if gtype == "MultiPolygon":
        return any(_rings_contains(lon, lat, poly) for poly in coords)
    return False


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * R * math.asin(min(1.0, math.sqrt(a)))


def _iter_vertices(geometry: dict | None):
    """Itère tous les sommets (lon, lat) d'une géométrie GeoJSON."""
    if not geometry:
        return
    gtype = geometry.get("type")
    coords = geometry.get("coordinates") or []
    if gtype == "Point":
        yield coords[0], coords[1]
    elif gtype in ("LineString", "MultiPoint"):
        for c in coords:
            yield c[0], c[1]
    elif gtype in ("Polygon", "MultiLineString"):
        for ring in coords:
            for c in ring:
                yield c[0], c[1]
    elif gtype == "MultiPolygon":
        for poly in coords:
            for ring in poly:
                for c in ring:
                    yield c[0], c[1]


def approx_distance_m(lon: float, lat: float, geometry: dict | None) -> int | None:
    """Distance approx. (m) point → géométrie : 0 si à l'intérieur, sinon min vers les sommets."""
    if geometry is None:
        return None
    if point_in_geometry(lon, lat, geometry):
        return 0
    best = None
    for x, y in _iter_vertices(geometry):
        d = _haversine_m(lon, lat, x, y)
        if best is None or d < best:
            best = d
    return round(best) if best is not None else None


def nearest_vertex(lon: float, lat: float, geometry: dict | None) -> list[float] | None:
    """Sommet [lon, lat] de la géométrie le plus proche du point — sert de point représentatif
    cliquable (sur une voirie, retombe sur l'axe de la route → régime non cadastré)."""
    best = None
    best_d = None
    for x, y in _iter_vertices(geometry):
        d = _haversine_m(lon, lat, x, y)
        if best_d is None or d < best_d:
            best_d = d
            best = [x, y]
    return best


def _segment_distance_m(plon, plat, alon, alat, blon, blat) -> float:
    """Distance (m) du point P au segment [A,B], projection équirectangulaire locale."""
    R = 6371000.0
    coslat = math.cos(math.radians(plat))

    def xy(lon, lat):
        return (math.radians(lon) * coslat * R, math.radians(lat) * R)

    px, py = xy(plon, plat)
    ax, ay = xy(alon, alat)
    bx, by = xy(blon, blat)
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    if seg2 == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def geometry_distance_m(lon: float, lat: float, geometry: dict | None) -> float | None:
    """Distance (m) point → géométrie, exacte au segment près (0 si à l'intérieur d'un polygone).
    Contrairement à approx_distance_m (sommets seulement), gère un point proche d'un long segment."""
    if not geometry:
        return None
    if point_in_geometry(lon, lat, geometry):
        return 0.0
    gtype = geometry.get("type")
    coords = geometry.get("coordinates") or []
    best = None

    def consider(line):
        nonlocal best
        for i in range(len(line) - 1):
            a, b = line[i], line[i + 1]
            d = _segment_distance_m(lon, lat, a[0], a[1], b[0], b[1])
            if best is None or d < best:
                best = d

    if gtype == "LineString":
        consider(coords)
    elif gtype == "MultiLineString":
        for line in coords:
            consider(line)
    elif gtype == "Polygon":
        for ring in coords:
            consider(ring)
    elif gtype == "MultiPolygon":
        for poly in coords:
            for ring in poly:
                consider(ring)
    elif gtype == "Point" and coords:
        best = _haversine_m(lon, lat, coords[0], coords[1])
    return best


def polygon_centroid(geometry: dict | None) -> tuple[float, float] | None:
    """Centroïde approximatif (moyenne de l'anneau extérieur) d'un Polygon / MultiPolygon."""
    if not geometry:
        return None
    gtype = geometry.get("type")
    coords = geometry.get("coordinates") or []
    ring = None
    if gtype == "Polygon" and coords:
        ring = coords[0]
    elif gtype == "MultiPolygon" and coords and coords[0]:
        ring = coords[0][0]
    if not ring:
        return None
    return sum(c[0] for c in ring) / len(ring), sum(c[1] for c in ring) / len(ring)


# ---------- Zones / équipements (polygones BD TOPO) ----------

_PRIORITY_NATURES = [
    "Espace public", "Parc ou jardin", "Cimetière",
    "Terrain de sport", "Stade", "Hippodrome",
    "Mairie", "Hôtel de ville", "Collège", "Lycée",
    "Enseignement primaire", "Enseignement supérieur",
    "Hôpital", "Caserne", "Établissement pénitentiaire",
]
_PRIORITY_ORDER = {n: i for i, n in enumerate(_PRIORITY_NATURES)}


def zone_priority(nature: str | None) -> int:
    return _PRIORITY_ORDER.get(nature or "", 999)


def collect_equipements(zone_result: dict, cimetiere_result: dict, terrain_result: dict,
                        lon: float, lat: float) -> list[dict]:
    """
    Liste unifiée des zones/équipements (polygones) détectés autour du point, chacun annoté
    de son containment (le point est-il DEDANS ?) et de sa distance approximative.
    Trié : objets contenant le point d'abord, puis par priorité de nature, puis par distance.
    """
    out: list[dict] = []

    def add(features: list, default_nature: str | None, layer: str):
        for f in features:
            props = f.get("properties", {})
            geom = f.get("geometry")
            nature = props.get("nature") or default_nature
            out.append({
                "nature": nature,
                "toponyme": props.get("toponyme"),
                "categorie": props.get("categorie"),
                "geometry": geom,
                "source_layer": layer,
                "contient_point": point_in_geometry(lon, lat, geom),
                "distance_m": approx_distance_m(lon, lat, geom),
                "priority": zone_priority(nature),
            })

    if zone_result.get("success") and zone_result.get("data"):
        add(zone_result["data"].get("features", []), None, "zone_d_activite_ou_d_interet")
    if cimetiere_result.get("success") and cimetiere_result.get("data"):
        add(cimetiere_result["data"].get("features", []), "Cimetière", "cimetiere")
    if terrain_result.get("success") and terrain_result.get("data"):
        add(terrain_result["data"].get("features", []), "Terrain de sport", "terrain_de_sport")

    out.sort(key=lambda z: (
        not z["contient_point"],
        z["priority"],
        z["distance_m"] if z["distance_m"] is not None else 1e9,
    ))
    return out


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
    focus: str | None = Query(None, description="Force l'objet principal: voirie | zone | parcelle"),
):
    """
    Retourne la fiche espace public pour le point (lon, lat).
    Résolution en cascade : cadastre → DGFiP → BD TOPO → OSM.
    `focus` force le type d'objet principal (sélection d'un objet « à proximité »).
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

    # --- Objets candidats au point ---
    troncon_info = extract_troncon_info(troncon_result, lon, lat)
    equipements = collect_equipements(zone_result, cimetiere_result, terrain_result, lon, lat)
    # Zone/équipement contenant RÉELLEMENT le point (containment, pas simple proximité)
    containing_eq = next((e for e in equipements if e["contient_point"]), None)

    # --- Détermination de l'objet principal ---
    # Un point désigne UN objet, déterminé par containment géométrique :
    #   cadastré → la parcelle/bâti ; sinon une zone contenant le point ; sinon la voirie.
    # Les autres objets détectés deviennent du contexte (« à proximité »), pas la réponse.
    if regime == "cadastre":
        primary_type = "parcelle"
    elif containing_eq:
        primary_type = "zone"
    elif troncon_info:
        primary_type = "voirie"
    else:
        primary_type = "indetermine"

    # Override explicite via `focus` (clic sur un objet « à proximité ») : force le type
    # d'objet principal si l'objet correspondant existe bien à ce point.
    # Pour une zone, on prend celle qui contient le point (le clic vise son centroïde) sinon
    # la plus proche.
    focused_eq = containing_eq or (equipements[0] if equipements else None)
    if focus == "voirie" and troncon_info:
        primary_type = "voirie"
    elif focus == "zone" and focused_eq:
        primary_type = "zone"
    elif focus == "parcelle" and regime == "cadastre":
        primary_type = "parcelle"

    type_libelles = {
        "parcelle": "Parcelle / bâti",
        "zone": "Zone / équipement",
        "voirie": "Voirie",
        "indetermine": "Indéterminé",
    }

    identite_nom = identite_source = None
    nature = nature_source = nature_confiance = None
    proprietaire = proprietaire_source = proprietaire_confiance = None
    gestionnaire = None
    geom_ref = None
    used_eq = None  # équipement consommé par l'objet principal (exclu du « à proximité »)

    if primary_type == "parcelle":
        geom_ref = "parcelle"
        section = (parcelle or {}).get("section", "")
        numero = (parcelle or {}).get("numero", "")
        # Enrichissement : une zone qui contient le point cliqué OU le centroïde de la parcelle
        # (robuste au décalage géométrique cadastre ↔ BD TOPO : le polygone BD TOPO d'un
        #  équipement n'épouse pas toujours exactement la parcelle).
        enrich_eq = containing_eq
        if enrich_eq is None:
            cen = polygon_centroid(parcelle_features[0].get("geometry")) if parcelle_features else None
            if cen is not None:
                enrich_eq = next(
                    (e for e in equipements if point_in_geometry(cen[0], cen[1], e.get("geometry"))),
                    None,
                )
        used_eq = enrich_eq
        if enrich_eq and enrich_eq.get("nature"):
            nature = enrich_eq["nature"]
            nature_source = f"BD TOPO {enrich_eq['source_layer']}"
            nature_confiance = "HAUTE"
            identite_nom = enrich_eq.get("toponyme") or enrich_eq.get("nature")
            identite_source = f"BD TOPO {enrich_eq['source_layer']}"
        else:
            nature = "Parcelle cadastrée (usage non précisé par le cadastre)"
            nature_source = "API Carto cadastre (IGN)"
            identite_nom = f"Parcelle {section} {numero}".strip()
            identite_source = "API Carto cadastre (IGN)"
        # Propriétaire : DGFiP personnes morales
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

    elif primary_type == "zone":
        # zone contenant le point (cas naturel) ou zone visée via focus
        zone_eq = containing_eq or focused_eq
        assert zone_eq is not None  # garanti par la détermination/override de primary_type
        used_eq = zone_eq
        geom_ref = "zone"
        nature = zone_eq.get("nature")
        nature_source = f"BD TOPO {zone_eq['source_layer']}"
        nature_confiance = "HAUTE"
        identite_nom = zone_eq.get("toponyme") or zone_eq.get("nature")
        identite_source = f"BD TOPO {zone_eq['source_layer']}"
        # Propriétaire selon le régime du sol au point : si la zone repose sur une parcelle
        # cadastrée → DGFiP (le propriétaire de la parcelle) ; sinon domaine public probable.
        if regime == "cadastre" and dgfip_result["records"] and not dgfip_result["records"][0].get("error"):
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
            proprietaire = "Personne publique — domaine public probable (commune ou intercommunalité)"
            proprietaire_source = f"Régime non cadastré + zone « {nature} » (BD TOPO)"
            proprietaire_confiance = "FAIBLE"

    elif primary_type == "voirie":
        assert troncon_info is not None  # invariant : primary_type=="voirie" ⇒ tronçon présent
        geom_ref = "troncon"
        identite_nom = troncon_info.get("nom_voie")
        identite_source = "BD TOPO troncon_de_route"
        troncon_nature = troncon_info.get("nature") or ""
        nature = f"Voirie — {troncon_nature}" if troncon_nature else "Voirie"
        nature_source = "BD TOPO troncon_de_route"
        nature_confiance = "HAUTE"
        infer = infer_proprietaire_voirie(
            troncon_info.get("cl_admin"),
            troncon_info.get("prive"),
            troncon_info.get("gestionnaire"),
        )
        proprietaire = infer["proprietaire"]
        proprietaire_source = infer["source"]
        proprietaire_confiance = infer["confiance"]
        gestionnaire = infer.get("gestionnaire") or troncon_info.get("gestionnaire")

    else:  # indetermine
        proprietaire = "Indéterminé — aucun objet identifié au point"
        proprietaire_source = "Aucune source exploitable"
        proprietaire_confiance = "FAIBLE"

    # --- À proximité : objets détectés mais NON principaux ---
    # Chaque entrée porte un point représentatif cliquable : cliquer dessus relance la résolution
    # à ce point, et le containment fait de l'objet visé le nouvel objet principal.
    a_proximite = []
    for e in equipements:
        if e is used_eq:
            continue  # déjà décrit comme objet principal / enrichissement
        centroid = polygon_centroid(e.get("geometry"))
        a_proximite.append({
            "type": "zone",
            "type_libelle": "Zone / équipement",
            "nom": e.get("toponyme") or e.get("nature"),
            "nature": e.get("nature"),
            "distance_m": e.get("distance_m"),
            "contient_point": e.get("contient_point"),
            "source": f"BD TOPO {e['source_layer']}",
            "point": list(centroid) if centroid else [lon, lat],
        })
    if troncon_info and primary_type != "voirie":
        troncon_nature = troncon_info.get("nature") or ""
        a_proximite.append({
            "type": "voirie",
            "type_libelle": "Voirie",
            "nom": troncon_info.get("nom_voie"),
            "nature": f"Voirie — {troncon_nature}" if troncon_nature else "Voirie",
            "distance_m": (lambda d: round(d) if d is not None else None)(
                geometry_distance_m(lon, lat, troncon_info.get("geometry"))),
            "contient_point": False,
            "source": "BD TOPO troncon_de_route",
            "point": nearest_vertex(lon, lat, troncon_info.get("geometry")) or [lon, lat],
        })
    # Parcelle non principale (point cadastré mais focus voirie/zone) → cliquable pour y revenir
    if regime == "cadastre" and primary_type != "parcelle" and parcelle_features:
        pgeom = parcelle_features[0].get("geometry")
        pcen = polygon_centroid(pgeom)
        psec = (parcelle or {}).get("section", "")
        pnum = (parcelle or {}).get("numero", "")
        powner = None
        if dgfip_result["records"] and not dgfip_result["records"][0].get("error"):
            powner = dgfip_result["records"][0].get("denomination")
        a_proximite.append({
            "type": "parcelle",
            "type_libelle": "Parcelle / bâti",
            "nom": powner or f"Parcelle {psec} {pnum}".strip(),
            "nature": "Parcelle cadastrée",
            "distance_m": 0,
            "contient_point": True,
            "source": "API Carto cadastre (IGN)",
            "point": list(pcen) if pcen else [lon, lat],
        })
    a_proximite.sort(key=lambda o: o["distance_m"] if o["distance_m"] is not None else 1e9)

    # Géométrie de zone à afficher : celle consommée par l'objet principal sinon la plus proche
    if used_eq:
        display_zone_geom = used_eq.get("geometry")
    elif equipements:
        display_zone_geom = equipements[0].get("geometry")
    else:
        display_zone_geom = None

    fiche = {
        "coordonnees": {"lon": lon, "lat": lat},
        "regime": regime,
        "objet_principal": {
            "type": primary_type,
            "type_libelle": type_libelles[primary_type],
            "geom_ref": geom_ref,
            "identite": {"nom": identite_nom, "source": identite_source},
            "nature": {"valeur": nature, "source": nature_source, "confiance": nature_confiance},
            "proprietaire": {"valeur": proprietaire, "source": proprietaire_source, "confiance": proprietaire_confiance},
            "gestionnaire": {
                "valeur": gestionnaire,
                "source": "BD TOPO troncon_de_route" if gestionnaire else None,
                "confiance": "MOYENNE" if gestionnaire else None,
            },
        },
        "a_proximite": a_proximite,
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
            "zone": display_zone_geom,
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
