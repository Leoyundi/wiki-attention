# etl/08_build_seed_page_weights.py
import os
import csv
import argparse
from typing import Set, List, Tuple

import duckdb

from etl.common import load_config, ensure_dir


def collect_seeds_from_csvs(seeds_dir: str, macro: str | None = None) -> Tuple[Set[str], List[str]]:
    """
    Lê dashboard/public/data/seeds/*.csv (ou só <macro>.csv) e retorna:
      - set de seeds únicas
      - lista de macros detectados
    CSV esperado: date,seed,views_total,rank
    """
    if not os.path.isdir(seeds_dir):
        raise FileNotFoundError(f"Diretório seeds não encontrado: {seeds_dir}")

    macros: List[str] = []
    seeds: Set[str] = set()

    files = []
    if macro:
        files = [os.path.join(seeds_dir, f"{macro}.csv")]
        if not os.path.exists(files[0]):
            raise FileNotFoundError(f"Arquivo do macro não encontrado: {files[0]}")
        macros = [macro]
    else:
        for name in os.listdir(seeds_dir):
            if name.lower().endswith(".csv"):
                files.append(os.path.join(seeds_dir, name))
                macros.append(name[:-4])
        macros.sort()

    for path in files:
        with open(path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames or "seed" not in reader.fieldnames:
                raise RuntimeError(f"CSV inválido (faltando coluna 'seed'): {path}")

            for row in reader:
                s = (row.get("seed") or "").strip()
                if s:
                    seeds.add(s)

    return seeds, macros


def main():
    cfg = load_config()

    parser = argparse.ArgumentParser(
        description="Cria seed_page_weights (somente para seeds presentes em dashboard/public/data/seeds/*.csv)."
    )
    parser.add_argument("--seeds-dir", type=str, default=os.path.join("dashboard", "public", "data", "seeds"))
    parser.add_argument("--macro", type=str, default=None, help="Se setado, usa apenas seeds de <macro>.csv")
    parser.add_argument("--out-db", type=str, default=os.path.join(cfg["paths"]["intermediate"], "seed_weights.duckdb"))
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--memory", type=str, default="10GB")
    parser.add_argument("--tempdir", type=str, default=None, help="Ex: D:/duckdb_tmp")
    parser.add_argument("--rebuild", action="store_true", help="Drop e recria seed_page_weights")
    args = parser.parse_args()

    # snapshot
    wiki = cfg["snapshot"]["wiki"]
    dump_date = cfg["snapshot"]["dump_date"]
    snapshot_db = os.path.join(cfg["paths"]["intermediate"], f"{wiki}-{dump_date}-snapshot.duckdb")
    if not os.path.exists(snapshot_db):
        raise FileNotFoundError(f"Snapshot DB não encontrado: {snapshot_db}")

    # seeds do dashboard
    seeds, macros = collect_seeds_from_csvs(args.seeds_dir, macro=args.macro)
    if not seeds:
        raise RuntimeError("Nenhuma seed encontrada nos CSVs. Verifique dashboard/public/data/seeds/*.csv")

    ensure_dir(os.path.dirname(args.out_db))

    print("[etl09] seeds_dir:", os.path.abspath(args.seeds_dir))
    print("[etl09] macro:", args.macro or "(all)")
    print("[etl09] macros_detectados:", len(macros))
    print("[etl09] seeds_unicas:", len(seeds))
    print("[etl09] snapshot_db:", os.path.abspath(snapshot_db))
    print("[etl09] out_db:", os.path.abspath(args.out_db))

    con = duckdb.connect(args.out_db)
    con.execute(f"PRAGMA threads={int(args.threads)};")
    con.execute(f"PRAGMA memory_limit='{args.memory}';")
    if args.tempdir:
        con.execute(f"PRAGMA temp_directory='{args.tempdir.replace('\\', '/')}';")

    # attach snapshot
    con.execute(f"ATTACH '{snapshot_db.replace('\\', '/')}' AS snap;")

    # drop/rebuild
    if args.rebuild:
        con.execute("DROP TABLE IF EXISTS seed_page_weights;")

    # se já existe e não pediu rebuild, apenas informa e sai
    exists = con.execute("""
        SELECT COUNT(*)
        FROM information_schema.tables
        WHERE table_name='seed_page_weights'
    """).fetchone()[0] > 0

    if exists and not args.rebuild:
        n = con.execute("SELECT COUNT(*) FROM seed_page_weights;").fetchone()[0]
        print(f"[etl09] seed_page_weights já existe em {args.out_db} | rows={n:,} (use --rebuild para recriar)")
        con.close()
        return

    # wanted_seeds
    con.execute("DROP TABLE IF EXISTS wanted_seeds_raw;")
    con.execute("CREATE TEMP TABLE wanted_seeds_raw(seed VARCHAR);")
    con.executemany("INSERT INTO wanted_seeds_raw VALUES (?);", [(s,) for s in sorted(seeds)])

    # filtra seeds que realmente existem como categorias no snapshot (namespace 14) OU aparecem em page_to_category
    # (isso evita seeds inválidas e reduz ainda mais o trabalho)
    con.execute("DROP TABLE IF EXISTS wanted_seeds;")
    con.execute("""
        CREATE TEMP TABLE wanted_seeds AS
        SELECT DISTINCT r.seed
        FROM wanted_seeds_raw r
        WHERE EXISTS (
            SELECT 1 FROM snap.page_dim p
            WHERE p.page_namespace=14 AND p.page_title = r.seed
        )
        OR EXISTS (
            SELECT 1 FROM snap.page_to_category ptc
            WHERE ptc.category_title = r.seed
        );
    """)

    total_raw = con.execute("SELECT COUNT(*) FROM wanted_seeds_raw;").fetchone()[0]
    total_ok = con.execute("SELECT COUNT(*) FROM wanted_seeds;").fetchone()[0]
    print(f"[etl09] wanted_seeds: {total_ok:,} / {total_raw:,} (validas no snapshot)")

    # lista algumas seeds ignoradas (diagnóstico)
    missing = con.execute("""
        SELECT r.seed
        FROM wanted_seeds_raw r
        LEFT JOIN wanted_seeds w ON w.seed = r.seed
        WHERE w.seed IS NULL
        ORDER BY r.seed
        LIMIT 30;
    """).fetchall()
    if missing:
        print("[etl09] exemplos de seeds não encontradas no snapshot (ignoradas):")
        for (s,) in missing:
            print("  -", s)

    # seed_children: parent seed -> child category + m
    con.execute("DROP TABLE IF EXISTS seed_children;")
    con.execute("""
        CREATE TEMP TABLE seed_children AS
        SELECT
            c.parent_category AS seed,
            c.child_category  AS child_category,
            cpc.m             AS m
        FROM snap.cat_child_parent c
        JOIN snap.child_parent_counts cpc
          ON cpc.child_category = c.child_category
        JOIN wanted_seeds ws
          ON ws.seed = c.parent_category;
    """)

    n_sc = con.execute("SELECT COUNT(*) FROM seed_children;").fetchone()[0]
    print(f"[etl09] seed_children rows: {n_sc:,}")

    # direct weights: page in seed category -> 1/k
    con.execute("DROP TABLE IF EXISTS direct_w;")
    con.execute("""
        CREATE TEMP TABLE direct_w AS
        SELECT
            ptc.category_title AS seed,
            ptc.page_id        AS page_id,
            (1.0 / pcc.k)      AS w
        FROM snap.page_to_category ptc
        JOIN snap.page_cat_counts pcc
          ON pcc.page_id = ptc.page_id
        JOIN wanted_seeds ws
          ON ws.seed = ptc.category_title;
    """)

    n_dw = con.execute("SELECT COUNT(*) FROM direct_w;").fetchone()[0]
    print(f"[etl09] direct_w rows: {n_dw:,}")

    # child weights: page in child category -> 1/k/m for each parent seed
    con.execute("DROP TABLE IF EXISTS child_w;")
    con.execute("""
        CREATE TEMP TABLE child_w AS
        SELECT
            sc.seed      AS seed,
            ptc.page_id  AS page_id,
            (1.0 / pcc.k) / sc.m AS w
        FROM snap.page_to_category ptc
        JOIN snap.page_cat_counts pcc
          ON pcc.page_id = ptc.page_id
        JOIN seed_children sc
          ON sc.child_category = ptc.category_title;
    """)

    n_cw = con.execute("SELECT COUNT(*) FROM child_w;").fetchone()[0]
    print(f"[etl09] child_w rows: {n_cw:,}")

    # final weights aggregated
    con.execute("DROP TABLE IF EXISTS seed_page_weights;")
    con.execute("""
        CREATE TABLE seed_page_weights AS
        SELECT
            seed,
            page_id,
            SUM(w) AS weight
        FROM (
            SELECT * FROM direct_w
            UNION ALL
            SELECT * FROM child_w
        )
        GROUP BY 1,2;
    """)
    con.execute("ANALYZE seed_page_weights;")

    n_final = con.execute("SELECT COUNT(*) FROM seed_page_weights;").fetchone()[0]
    print(f"[etl09] ✅ wrote seed_page_weights | rows={n_final:,} -> {os.path.abspath(args.out_db)}")

    # estatísticas úteis
    n_seeds_final = con.execute("SELECT COUNT(DISTINCT seed) FROM seed_page_weights;").fetchone()[0]
    n_pages_final = con.execute("SELECT COUNT(DISTINCT page_id) FROM seed_page_weights;").fetchone()[0]
    print(f"[etl09] distinct seeds: {n_seeds_final:,} | distinct pages: {n_pages_final:,}")

    con.close()


if __name__ == "__main__":
    main()