# etl/06_export_macro_views_wide.py
import os
import re
import argparse
import datetime as dt
from typing import List, Tuple

import duckdb

from etl.common import load_config, ensure_dir, parse_date

FNAME_RE = re.compile(r"^category_views_(\d{8})\.parquet$")


def to_sql_path(p: str) -> str:
    return os.path.abspath(p).replace("\\", "/")


def list_daily_parquets(dir_path: str, start: dt.date, end: dt.date) -> List[Tuple[str, str]]:
    out = []
    if not os.path.isdir(dir_path):
        raise FileNotFoundError(f"Diretório não encontrado: {dir_path}")

    for name in os.listdir(dir_path):
        m = FNAME_RE.match(name)
        if not m:
            continue
        ymd = m.group(1)
        d = dt.datetime.strptime(ymd, "%Y%m%d").date()
        if start <= d <= end:
            out.append((ymd, os.path.join(dir_path, name)))

    out.sort(key=lambda x: x[0])
    return out


def main():
    cfg = load_config()

    parser = argparse.ArgumentParser(
        description="Exporta macro_views_daily em formato WIDE (uma linha por dia, colunas por macro)."
    )
    parser.add_argument("--start", type=str, default=cfg["pageviews"]["start_date"], help="YYYY-MM-DD")
    parser.add_argument("--end", type=str, default=cfg["pageviews"]["end_date"], help="YYYY-MM-DD")
    parser.add_argument("--drop-other", action="store_true", help="Remove macro=Other do output.")
    parser.add_argument("--out", type=str, default=None, help="Caminho do arquivo de saída (.csv ou .parquet).")
    parser.add_argument("--format", choices=["csv", "parquet"], default="csv")
    parser.add_argument(
        "--include-components",
        action="store_true",
        help="Se setado, exporta também colunas *_direct e *_children (além de *_total).",
    )
    args = parser.parse_args()

    start = parse_date(args.start)
    end = parse_date(args.end)

    category_dir = os.path.join(cfg["paths"]["processed"], "category_views_daily")
    mapping_path = os.path.join(cfg["paths"]["processed"], "category_to_macro.parquet")

    if not os.path.exists(mapping_path):
        raise FileNotFoundError(f"Mapping não encontrado: {mapping_path}")

    files = list_daily_parquets(category_dir, start, end)
    if not files:
        raise RuntimeError(f"Nenhum parquet encontrado entre {start} e {end} em {category_dir}")

    ymd_first, _ = files[0]
    ymd_last, _ = files[-1]

    ensure_dir(cfg["paths"]["processed"])
    if args.out:
        out_path = args.out
    else:
        ext = "csv" if args.format == "csv" else "parquet"
        out_path = os.path.join(cfg["paths"]["processed"], f"macro_views_wide_{ymd_first}_{ymd_last}.{ext}")

    out_path_sql = to_sql_path(out_path)
    mapping_sql = to_sql_path(mapping_path)
    file_paths_sql = [to_sql_path(p) for _, p in files]
    file_list_sql = "[" + ",".join([f"'{p}'" for p in file_paths_sql]) + "]"

    con = duckdb.connect()
    con.execute("PRAGMA threads=8;")

    con.execute(f"CREATE TEMP VIEW cat_views AS SELECT * FROM read_parquet({file_list_sql});")
    con.execute(f"CREATE TEMP VIEW cat_macro AS SELECT category, macro, weight FROM read_parquet('{mapping_sql}');")

    where_other = "" if not args.drop_other else "WHERE macro <> 'Other'"

    # 1) cria tabela LONG agregada (inteiros + total = direct + children)
    con.execute("DROP TABLE IF EXISTS macro_long;")
    con.execute(
        f"""
        CREATE TEMP TABLE macro_long AS
        WITH joined AS (
            SELECT
                cv.date AS ymd,
                m.macro AS macro,
                (cv.views_direct   * m.weight) AS vdir,
                (cv.views_children * m.weight) AS vchild
            FROM cat_views cv
            JOIN cat_macro m
              ON m.category = cv.category
        ),
        agg AS (
            SELECT
                strftime(strptime(ymd, '%Y%m%d'), '%Y-%m-%d') AS date,
                macro,
                CAST(ROUND(SUM(vdir))   AS BIGINT) AS views_direct,
                CAST(ROUND(SUM(vchild)) AS BIGINT) AS views_children
            FROM joined
            {where_other}
            GROUP BY 1,2
        )
        SELECT
            date,
            macro,
            views_direct,
            views_children,
            (views_direct + views_children) AS views_total
        FROM agg;
        """
    )

    # 2) lista de macros para gerar colunas
    macros = [r[0] for r in con.execute("SELECT DISTINCT macro FROM macro_long ORDER BY macro;").fetchall()]
    if not macros:
        raise RuntimeError("Nenhum macro encontrado em macro_long (talvez tudo ficou como Other e você usou --drop-other).")

    # 3) monta SELECT WIDE dinamicamente
    select_cols = ["date"]

    # total sempre
    for m in macros:
        col = m.replace("'", "''")
        select_cols.append(
            f"COALESCE(MAX(CASE WHEN macro='{col}' THEN views_total END), 0) AS \"{m}\""
        )

    if args.include_components:
        for m in macros:
            col = m.replace("'", "''")
            select_cols.append(
                f"COALESCE(MAX(CASE WHEN macro='{col}' THEN views_direct END), 0) AS \"{m}__direct\""
            )
        for m in macros:
            col = m.replace("'", "''")
            select_cols.append(
                f"COALESCE(MAX(CASE WHEN macro='{col}' THEN views_children END), 0) AS \"{m}__children\""
            )

    wide_query = f"""
    SELECT
        {", ".join(select_cols)}
    FROM macro_long
    GROUP BY date
    ORDER BY date
    """

    # 4) export
    if args.format == "csv":
        con.execute(
            f"""
            COPY ({wide_query})
            TO '{out_path_sql}'
            (FORMAT CSV, HEADER TRUE, DELIMITER ',');
            """
        )
    else:
        con.execute(f"COPY ({wide_query}) TO '{out_path_sql}' (FORMAT PARQUET);")

    n_days = con.execute("SELECT COUNT(*) FROM (SELECT DISTINCT date FROM macro_long)").fetchone()[0]
    print("Wrote:", out_path_sql)
    print("Days covered:", n_days)
    print("Macros:", len(macros))
    print("Columns:", 1 + len(macros) + (2 * len(macros) if args.include_components else 0))


if __name__ == "__main__":
    main()

# python -m etl.06_export_macro_views_wide --start 2016-01-01 --end 2016-01-07 --format csv --drop-other
# OR
# python -m etl.06_export_macro_views_wide --start 2016-01-01 --end 2016-01-07 --format csv --drop-other --include-components