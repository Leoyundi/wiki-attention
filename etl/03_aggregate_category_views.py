# etl/03_aggregate_category_views.py
import os
import time
import tempfile
import urllib3
import http.client
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from tqdm import tqdm
import requests

from etl.common import (
    load_config,
    ensure_dir,
    parse_date,
    daterange,
    pageview_complete_url,
    iter_bz2_lines_from_url,
)

ADMIN_CATEGORY_REGEX = (
    r".*("
    r"wikipedia|wikiproject|wikidata|commons|"
    r"articles_|all_articles_|all_wikipedia|pages_|template_|"
    r"category_main_article|article_namespace_categories|"
    r"short_description|cs1|cite|citation|webarchive|noindexed|"
    r"tracking_categories|tracking_category|hidden_categories|automatic_category_toc|"
    r"maintenance|clean[-_]?up|"
    r"disambiguation|stub|stubs|redirect|redirects|printworthy|"
    r"use_(dmy|mdy)_dates|american_english|british_english|indian_english|"
    r"category_series_navigation|"
    r"categories_requiring|"
    r"sister_project_links|"
    r"certification_table_entry"
    r").*"
)

META_CATEGORY_REGEX = r".*(living_people|good_articles|people_by_status|births_by_year|deaths_by_year).*"

MAX_RETRIES_PER_DAY = 6
BACKOFF_BASE_SECONDS = 10  # 10, 20, 40...


def _sql_path(p: str) -> str:
    return p.replace("\\", "/")


def write_day_parquet(tmp_path: str, rows: list[tuple[int, int]]) -> None:
    arr_id = pa.array([r[0] for r in rows], type=pa.int64())
    arr_v = pa.array([r[1] for r in rows], type=pa.int64())
    table = pa.table({"page_id": arr_id, "views": arr_v})
    pq.write_table(table, tmp_path, compression="zstd")


def extract_page_id_and_views(parts: list[str]) -> tuple[int | None, int | None]:
    """
    Extrai (page_id, daily_total) de uma linha do pageviews-YYYYMMDD-user.bz2.
    Robusto contra tokens vazios e variações (desktop/mobile etc).
    """
    # tenta primeiro a posição padrão (rápido)
    if len(parts) > 3:
        try:
            if parts[2].isdigit():
                page_id = int(parts[2])
                j = 3
                while j < len(parts) and not parts[j].isdigit():
                    j += 1
                if j < len(parts):
                    views = int(parts[j])
                    if views > 0:
                        return page_id, views
        except ValueError:
            pass

    # fallback: varre algumas posições
    for p in range(2, min(len(parts), 12)):
        s = parts[p]
        if not s or not s.isdigit():
            continue
        try:
            page_id = int(s)
        except ValueError:
            continue

        j = p + 1
        while j < len(parts) and not parts[j].isdigit():
            j += 1
        if j >= len(parts):
            continue

        try:
            views = int(parts[j])
        except ValueError:
            continue

        if views <= 0:
            continue

        return page_id, views

    return None, None


def main():
    cfg = load_config()

    project = cfg["project"]  # "en.wikipedia"
    agent = cfg["pageviews"]["agent"]  # "user"
    start = parse_date(cfg["pageviews"]["start_date"])
    end = parse_date(cfg["pageviews"]["end_date"])

    wiki = cfg["snapshot"]["wiki"]
    dump_date = cfg["snapshot"]["dump_date"]
    snapshot_db = os.path.join(cfg["paths"]["intermediate"], f"{wiki}-{dump_date}-snapshot.duckdb")

    out_dir = os.path.join(cfg["paths"]["processed"], "category_views_daily")
    ensure_dir(out_dir)

    con = duckdb.connect(snapshot_db)
    con.execute("PRAGMA threads=8;")

    for day in tqdm(list(daterange(start, end)), desc="Days"):
        ymd = day.strftime("%Y%m%d")
        out_path = os.path.join(out_dir, f"category_views_{ymd}.parquet")

        if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            continue

        url = pageview_complete_url(day, agent)

        rows: list[tuple[int, int]] | None = None

        for attempt in range(MAX_RETRIES_PER_DAY):
            try:
                views_by_page: dict[int, int] = {}
                missing = 0

                for line in iter_bz2_lines_from_url(url):
                    # CRÍTICO: split() sem argumento (não gera tokens vazios)
                    parts = line.strip().split()
                    if len(parts) < 4:
                        continue
                    if parts[0] != project:
                        continue

                    page_id, views = extract_page_id_and_views(parts)
                    if page_id is None:
                        missing += 1
                        continue

                    views_by_page[page_id] = views_by_page.get(page_id, 0) + views

                if not views_by_page:
                    print(f"[{ymd}] WARNING: nenhum page_id detectado (dia vazio/formato inesperado).")
                    rows = None
                    break

                if missing > 0:
                    print(f"[{ymd}] WARNING: {missing} linhas sem page_id foram ignoradas.")

                rows = list(views_by_page.items())
                print(f"[{ymd}] unique_pages_with_page_id={len(rows):,} | rows_missing_page_id={missing:,}")
                break

            except FileNotFoundError:
                rows = None
                break

            except (
                requests.exceptions.ChunkedEncodingError,
                requests.exceptions.ConnectionError,
                requests.exceptions.ReadTimeout,
                requests.exceptions.RequestException,   # pega vários erros de rede do requests
                urllib3.exceptions.ProtocolError,       # <-- seu erro atual
                urllib3.exceptions.HTTPError,           # base class do urllib3
                http.client.IncompleteRead,             # fallback comum
                ConnectionResetError,
                OSError,
            ) as e:
                if attempt == MAX_RETRIES_PER_DAY - 1:
                    raise
                sleep_s = BACKOFF_BASE_SECONDS * (2 ** attempt)
                print(f"[{ymd}] network error: {e} | retry em {sleep_s}s ({attempt+1}/{MAX_RETRIES_PER_DAY})")
                time.sleep(sleep_s)

        if rows is None:
            continue

        with tempfile.TemporaryDirectory() as tmpd:
            pv_parquet = os.path.join(tmpd, f"pv_{ymd}.parquet")
            write_day_parquet(pv_parquet, rows)

            pv_parquet_sql = _sql_path(pv_parquet)
            out_path_sql = _sql_path(out_path)

            con.execute("DROP TABLE IF EXISTS pv_day;")
            con.execute(f"CREATE TEMP TABLE pv_day AS SELECT * FROM read_parquet('{pv_parquet_sql}');")

            matched_pages = con.execute(
                """
                SELECT COUNT(DISTINCT pv.page_id)
                FROM pv_day pv
                JOIN page_to_category ptc ON ptc.page_id = pv.page_id
                """
            ).fetchone()[0]

            join_rows = con.execute(
                """
                SELECT COUNT(*)
                FROM pv_day pv
                JOIN page_to_category ptc ON ptc.page_id = pv.page_id
                """
            ).fetchone()[0]

            print(f"[{ymd}] matched_distinct_pages_in_page_to_category: {matched_pages:,}")
            print(f"[{ymd}] join_rows (page x categories): {join_rows:,}")

            con.execute("DROP TABLE IF EXISTS direct;")
            con.execute(
                """
                CREATE TEMP TABLE direct AS
                SELECT
                    ptc.category_title AS category,
                    SUM(pv.views / pcc.k) AS views_direct
                FROM pv_day pv
                JOIN page_to_category ptc ON ptc.page_id = pv.page_id
                JOIN page_cat_counts pcc ON pcc.page_id = pv.page_id
                GROUP BY ptc.category_title;
                """
            )

            con.execute("DROP TABLE IF EXISTS children_rollup;")
            con.execute(
                """
                CREATE TEMP TABLE children_rollup AS
                SELECT
                    ccp.parent_category AS category,
                    SUM(d.views_direct / cpc.m) AS views_children
                FROM direct d
                JOIN cat_child_parent ccp ON ccp.child_category = d.category
                JOIN child_parent_counts cpc ON cpc.child_category = d.category
                GROUP BY ccp.parent_category;
                """
            )

            con.execute("DROP TABLE IF EXISTS final_day;")
            con.execute(
                f"""
                CREATE TEMP TABLE final_day AS
                SELECT
                    '{ymd}'::VARCHAR AS date,
                    COALESCE(d.category, cr.category) AS category,
                    COALESCE(d.views_direct, 0.0) AS views_direct,
                    COALESCE(cr.views_children, 0.0) AS views_children,
                    COALESCE(d.views_direct, 0.0) + COALESCE(cr.views_children, 0.0) AS views_total
                FROM direct d
                FULL OUTER JOIN children_rollup cr
                ON d.category = cr.category;
                """
            )

            con.execute("DROP TABLE IF EXISTS final_day_filtered;")
            con.execute(
                f"""
                CREATE TEMP TABLE final_day_filtered AS
                SELECT *
                FROM final_day
                WHERE NOT regexp_matches(lower(category), '{ADMIN_CATEGORY_REGEX}')
                  AND NOT regexp_matches(lower(category), '{META_CATEGORY_REGEX}');
                """
            )

            n_final = con.execute("SELECT COUNT(*) FROM final_day").fetchone()[0]
            n_filt = con.execute("SELECT COUNT(*) FROM final_day_filtered").fetchone()[0]
            print(f"[{ymd}] final_day rows: {n_final:,} | after admin/meta-filter: {n_filt:,}")

            con.execute(
                f"""
                COPY (SELECT * FROM final_day_filtered)
                TO '{out_path_sql}'
                (FORMAT PARQUET);
                """
            )

    print("Done. Output in:", out_dir)


if __name__ == "__main__":
    main()