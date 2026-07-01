import duckdb

con = duckdb.connect()
df = con.execute("""
  SELECT category, views_total
  FROM read_parquet('data/processed/category_views_daily/category_views_20160101.parquet')
  ORDER BY views_total DESC
  LIMIT 20
""").df()
print(df)