"""
Télécharge et cache localement les données DGFiP pour Marseille (dep=13).
À exécuter une fois : uv run python download_data.py
"""
import duckdb
import os

PARQUET_URL = "https://static.data.gouv.fr/resources/fichiers-des-locaux-et-des-parcelles-des-personnes-morales-version-unifiee/20251103-131324/parcelles-personnes-morales-latest.parquet"
LOCAL_FILE = "data/dgfip_13_personnes_morales.parquet"


def download():
    os.makedirs("data", exist_ok=True)
    print("Téléchargement des données DGFiP pour le département 13...")
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs;")
    con.execute(f"""
        COPY (
            SELECT *
            FROM read_parquet('{PARQUET_URL}')
            WHERE departement = '13'
        )
        TO '{LOCAL_FILE}' (FORMAT PARQUET)
    """)
    con.close()
    size = os.path.getsize(LOCAL_FILE) / 1024 / 1024
    print(f"Fait ! Fichier local : {LOCAL_FILE} ({size:.1f} MB)")


if __name__ == "__main__":
    download()
