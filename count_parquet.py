import duckdb

con = duckdb.connect()
n = con.execute("""
  SELECT COUNT(*)
  FROM read_parquet('data/processed/category_views_daily/category_views_20160101.parquet')
""").fetchone()[0]
print("rows_in_parquet:", n)