import duckdb

con = duckdb.connect("data/intermediate/enwiki-latest-snapshot.duckdb")
tables = [
    "page_dim",
    "categorylinks_raw",
    "page_to_category",
    "cat_child_parent",
    "page_cat_counts",
    "child_parent_counts",
]

for t in tables:
    n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    print(f"{t}: {n:,}")