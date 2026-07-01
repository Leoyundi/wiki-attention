# etl/07_export_seed_top15_daily.py
import os
import argparse
import duckdb
from etl.common import load_config, ensure_dir, parse_date

def to_sql_path(p: str) -> str:
    return os.path.abspath(p).replace("\\", "/")

def main():
    cfg = load_config()

    parser = argparse.ArgumentParser(description="Exporta Top-15 seeds por dia para cada macro (12 arquivos).")
    parser.add_argument("--start", type=str, default=cfg["pageviews"]["start_date"], help="YYYY-MM-DD")
    parser.add_argument("--end", type=str, default=cfg["pageviews"]["end_date"], help="YYYY-MM-DD")
    parser.add_argument("--k", type=int, default=15, help="Top-K seeds por dia")
    parser.add_argument("--drop-other", action="store_true", help="Ignora macro=Other")
    args = parser.parse_args()

    start = parse_date(args.start)
    end = parse_date(args.end)
    start_ymd = start.strftime("%Y%m%d")
    end_ymd = end.strftime("%Y%m%d")

    category_dir = os.path.join(cfg["paths"]["processed"], "category_views_daily")
    mapping_seed_path = os.path.join(cfg["paths"]["processed"], "category_to_macro_seed.parquet")

    if not os.path.exists(mapping_seed_path):
        raise FileNotFoundError(
            f"Mapping não encontrado: {mapping_seed_path}. Rode o etl.04_build_macrothemes atualizado."
        )

    out_dir = os.path.join(cfg["paths"]["processed"], "seed_top15_daily")
    ensure_dir(out_dir)

    cat_glob = to_sql_path(os.path.join(category_dir, "category_views_*.parquet"))
    map_sql = to_sql_path(mapping_seed_path)

    con = duckdb.connect()
    con.execute("PRAGMA threads=8;")

    # lê parquets do intervalo (date dentro do parquet é YYYYMMDD)
    con.execute(f"""
        CREATE TEMP VIEW cat_views AS
        SELECT *
        FROM read_parquet('{cat_glob}')
        WHERE date >= '{start_ymd}' AND date <= '{end_ymd}';
    """)

    con.execute(f"""
        CREATE TEMP VIEW cat_macro_seed AS
        SELECT category, macro, seed, weight
        FROM read_parquet('{map_sql}');
    """)

    macros = [r[0] for r in con.execute("SELECT DISTINCT macro FROM cat_macro_seed ORDER BY macro;").fetchall()]
    if args.drop_other:
        macros = [m for m in macros if m != "Other"]

    print("Macros:", macros)

    for macro in macros:
        out_path = os.path.join(out_dir, f"seed_top{args.k}_daily__{macro}__{start_ymd}_{end_ymd}.csv")
        out_path_sql = to_sql_path(out_path)

        # Top-K por dia para este macro
        # - agrega contribuições float
        # - cria também views_total inteiro (round 0)
        # - rankeia por float para não “empatar” por arredondamento
        query = f"""
        WITH joined AS (
            SELECT
                cv.date AS ymd,
                cms.seed AS seed,
                (cv.views_total * cms.weight) AS contrib
            FROM cat_views cv
            JOIN cat_macro_seed cms
              ON cms.category = cv.category
            WHERE cms.macro = '{macro}'
        ),
        agg AS (
            SELECT
                ymd,
                seed,
                SUM(contrib) AS views_float,
                CAST(ROUND(SUM(contrib), 0) AS BIGINT) AS views_total
            FROM joined
            GROUP BY ymd, seed
        ),
        ranked AS (
            SELECT
                ymd,
                seed,
                views_float,
                views_total,
                ROW_NUMBER() OVER (PARTITION BY ymd ORDER BY views_float DESC) AS rnk
            FROM agg
        )
        SELECT
            strftime(strptime(ymd, '%Y%m%d'), '%Y-%m-%d') AS date,
            seed,
            views_total,
            rnk AS rank
        FROM ranked
        WHERE rnk <= {int(args.k)}
        ORDER BY date, rank
        """

        con.execute(f"""
            COPY ({query})
            TO '{out_path_sql}'
            (FORMAT CSV, HEADER TRUE, DELIMITER ',');
        """)
        print("Wrote:", out_path_sql)

if __name__ == "__main__":
    main()

#python -m etl.07_export_seed_top15_daily --start 2016-01-01 --end 2025-12-31 --k 15 --drop-other