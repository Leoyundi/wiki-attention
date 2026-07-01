# etl/02_build_snapshot_db.py
import os
import duckdb

from etl.common import (
    load_config,
    ensure_dir,
    iter_sql_insert_rows,
    detect_categorylinks_schema,
    get_table_columns,
)


def main():
    cfg = load_config()
    wiki = cfg["snapshot"]["wiki"]
    dump_date = cfg["snapshot"]["dump_date"]

    ddir = cfg["paths"]["wikidumps"]
    idir = cfg["paths"]["intermediate"]
    pdir = cfg["paths"]["processed"]

    ensure_dir(idir)
    ensure_dir(pdir)

    page_path = os.path.join(ddir, f"{wiki}-{dump_date}-page.sql.gz")
    cl_path = os.path.join(ddir, f"{wiki}-{dump_date}-categorylinks.sql.gz")
    lt_path = os.path.join(ddir, f"{wiki}-{dump_date}-linktarget.sql.gz")

    schema_mode = detect_categorylinks_schema(cl_path)
    print("Detected categorylinks schema:", schema_mode)

    # Descobre a ordem real das colunas de categorylinks
    cl_cols = get_table_columns(cl_path, "categorylinks")
    print("categorylinks columns:", cl_cols)

    # Índices robustos (não dependem de posição fixa)
    idx_from = cl_cols.index("cl_from")
    idx_type = cl_cols.index("cl_type")

    if schema_mode == "cl_to":
        idx_to = cl_cols.index("cl_to")
    else:
        idx_target = cl_cols.index("cl_target_id")

    # Cria DB
    db_path = os.path.join(idir, f"{wiki}-{dump_date}-snapshot.duckdb")
    for p in (db_path, db_path + ".wal"):
        if os.path.exists(p):
            os.remove(p)

    con = duckdb.connect(db_path)

    # Ajustes para seu PC (i7 8c/16t, 16GB RAM, SSD D:)
    con.execute("PRAGMA threads=8;")
    con.execute("PRAGMA memory_limit='10GB';")
    con.execute(r"PRAGMA temp_directory='D:\duckdb_tmp';")

    BATCH_SIZE = 100_000

    # ------------------------------------------------------------
    # 1) page_dim: só namespaces 0 e 14
    # ------------------------------------------------------------
    con.execute(
        """
        CREATE TABLE page_dim (
            page_id BIGINT,
            page_namespace INTEGER,
            page_title VARCHAR
        );
        """
    )

    print("Loading page_dim (namespace 0 + 14 only)...")
    batch = []
    seen = 0
    kept = 0
    for row in iter_sql_insert_rows(page_path, "page"):
        seen += 1

        # page: (page_id, page_namespace, page_title, ...)
        page_id_raw = row[0]
        page_ns_raw = row[1]
        if page_id_raw is None or page_ns_raw is None:
            continue

        page_id = int(page_id_raw)
        page_ns = int(page_ns_raw)

        if page_ns not in (0, 14):
            continue

        title = row[2] or ""
        batch.append((page_id, page_ns, title))
        kept += 1

        if len(batch) >= BATCH_SIZE:
            con.executemany("INSERT INTO page_dim VALUES (?, ?, ?)", batch)
            batch.clear()

        if seen % 5_000_000 == 0:
            print(f"  page.sql rows scanned: {seen:,} | kept(ns 0/14): {kept:,}")

    if batch:
        con.executemany("INSERT INTO page_dim VALUES (?, ?, ?)", batch)
        batch.clear()

    con.execute("ANALYZE page_dim;")
    print("page_dim loaded.")

    # ------------------------------------------------------------
    # 2) linktarget (somente se schema_mode == cl_target_id)
    #    filtra lt_namespace=14 (Category)
    # ------------------------------------------------------------
    if schema_mode != "cl_to":
        con.execute(
            """
            CREATE TABLE linktarget (
                lt_id BIGINT,
                lt_namespace INTEGER,
                lt_title VARCHAR
            );
            """
        )
        print("Loading linktarget (only lt_namespace=14)...")
        batch = []
        seen = 0
        kept = 0

        for row in iter_sql_insert_rows(lt_path, "linktarget"):
            seen += 1
            lt_id_raw = row[0]
            lt_ns_raw = row[1]
            if lt_id_raw is None or lt_ns_raw is None:
                continue

            lt_ns = int(lt_ns_raw)
            if lt_ns != 14:
                continue

            lt_id = int(lt_id_raw)
            lt_title = row[2] or ""
            batch.append((lt_id, lt_ns, lt_title))
            kept += 1

            if len(batch) >= BATCH_SIZE:
                con.executemany("INSERT INTO linktarget VALUES (?, ?, ?)", batch)
                batch.clear()

            if seen % 5_000_000 == 0:
                print(f"  linktarget rows scanned: {seen:,} | kept(ns=14): {kept:,}")

        if batch:
            con.executemany("INSERT INTO linktarget VALUES (?, ?, ?)", batch)
            batch.clear()

        con.execute("ANALYZE linktarget;")
        print("linktarget loaded.")

    # ------------------------------------------------------------
    # 3) categorylinks_raw (somente cl_type in {page, subcat})
    # ------------------------------------------------------------
    if schema_mode == "cl_to":
        con.execute(
            """
            CREATE TABLE categorylinks_raw (
                cl_from BIGINT,
                cl_to VARCHAR,
                cl_type VARCHAR
            );
            """
        )
        print("Loading categorylinks_raw (cl_to, only cl_type in {page, subcat})...")
        batch = []
        seen = 0
        kept = 0

        for row in iter_sql_insert_rows(cl_path, "categorylinks"):
            seen += 1
            cl_type = row[idx_type]
            if cl_type not in ("page", "subcat"):
                continue

            cl_from_raw = row[idx_from]
            if cl_from_raw is None or not str(cl_from_raw).isdigit():
                continue
            cl_from = int(cl_from_raw)

            cl_to = row[idx_to] or ""
            batch.append((cl_from, cl_to, cl_type))
            kept += 1

            if len(batch) >= BATCH_SIZE:
                con.executemany("INSERT INTO categorylinks_raw VALUES (?, ?, ?)", batch)
                batch.clear()

            if seen % 10_000_000 == 0:
                print(f"  categorylinks rows scanned: {seen:,} | kept: {kept:,}")

        if batch:
            con.executemany("INSERT INTO categorylinks_raw VALUES (?, ?, ?)", batch)
            batch.clear()

    else:
        con.execute(
            """
            CREATE TABLE categorylinks_raw (
                cl_from BIGINT,
                cl_target_id BIGINT,
                cl_type VARCHAR
            );
            """
        )
        print("Loading categorylinks_raw (cl_target_id, only cl_type in {page, subcat})...")
        batch = []
        seen = 0
        kept = 0

        for row in iter_sql_insert_rows(cl_path, "categorylinks"):
            seen += 1
            cl_type = row[idx_type]
            if cl_type not in ("page", "subcat"):
                continue

            cl_from_raw = row[idx_from]
            if cl_from_raw is None or not str(cl_from_raw).isdigit():
                continue
            cl_from = int(cl_from_raw)

            target_raw = row[idx_target]
            if target_raw is None or not str(target_raw).isdigit():
                continue
            cl_target_id = int(target_raw)

            batch.append((cl_from, cl_target_id, cl_type))
            kept += 1

            if len(batch) >= BATCH_SIZE:
                con.executemany("INSERT INTO categorylinks_raw VALUES (?, ?, ?)", batch)
                batch.clear()

            if seen % 10_000_000 == 0:
                print(f"  categorylinks rows scanned: {seen:,} | kept: {kept:,}")

        if batch:
            con.executemany("INSERT INTO categorylinks_raw VALUES (?, ?, ?)", batch)
            batch.clear()

    con.execute("ANALYZE categorylinks_raw;")
    print("categorylinks_raw loaded.")

    # ------------------------------------------------------------
    # 4) page_to_category (artigos namespace 0)
    # ------------------------------------------------------------
    if schema_mode == "cl_to":
        con.execute(
            """
            CREATE TABLE page_to_category AS
            SELECT cl.cl_from AS page_id, cl.cl_to AS category_title
            FROM categorylinks_raw cl
            JOIN page_dim p ON p.page_id = cl.cl_from
            WHERE cl.cl_type='page' AND p.page_namespace=0;
            """
        )
    else:
        # linktarget já está filtrado para ns=14, então category_title é categoria
        con.execute(
            """
            CREATE TABLE page_to_category AS
            SELECT cl.cl_from AS page_id, lt.lt_title AS category_title
            FROM categorylinks_raw cl
            JOIN page_dim p ON p.page_id = cl.cl_from
            JOIN linktarget lt ON lt.lt_id = cl.cl_target_id
            WHERE cl.cl_type='page' AND p.page_namespace=0;
            """
        )

    con.execute("ANALYZE page_to_category;")
    print("page_to_category ready.")

    # ------------------------------------------------------------
    # 5) cat_child_parent (subcat -> parent)
    # child é a page_title do cl_from (namespace 14)
    # ------------------------------------------------------------
    if schema_mode == "cl_to":
        con.execute(
            """
            CREATE TABLE cat_child_parent AS
            SELECT child.page_title AS child_category, cl.cl_to AS parent_category
            FROM categorylinks_raw cl
            JOIN page_dim child ON child.page_id = cl.cl_from
            WHERE cl.cl_type='subcat' AND child.page_namespace=14;
            """
        )
    else:
        con.execute(
            """
            CREATE TABLE cat_child_parent AS
            SELECT child.page_title AS child_category, lt.lt_title AS parent_category
            FROM categorylinks_raw cl
            JOIN page_dim child ON child.page_id = cl.cl_from
            JOIN linktarget lt ON lt.lt_id = cl.cl_target_id
            WHERE cl.cl_type='subcat' AND child.page_namespace=14;
            """
        )

    con.execute("ANALYZE cat_child_parent;")
    print("cat_child_parent ready.")

    # ------------------------------------------------------------
    # 6) contagens para fracionamento
    # ------------------------------------------------------------
    con.execute(
        """
        CREATE TABLE page_cat_counts AS
        SELECT page_id, COUNT(*)::BIGINT AS k
        FROM page_to_category
        GROUP BY page_id;
        """
    )
    con.execute("ANALYZE page_cat_counts;")

    con.execute(
        """
        CREATE TABLE child_parent_counts AS
        SELECT child_category, COUNT(*)::BIGINT AS m
        FROM cat_child_parent
        GROUP BY child_category;
        """
    )
    con.execute("ANALYZE child_parent_counts;")

    print("Counts tables ready.")

    # Export edges depth1
    out_edges = os.path.join(pdir, "category_edges_depth1.parquet").replace("\\", "/")
    con.execute(f"COPY (SELECT * FROM cat_child_parent) TO '{out_edges}' (FORMAT PARQUET);")
    print("Exported:", out_edges)

    print("Snapshot DB ready:", db_path)


if __name__ == "__main__":
    main()