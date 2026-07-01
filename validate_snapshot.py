import duckdb

con = duckdb.connect("data/intermediate/enwiki-latest-snapshot.duckdb")

def q(sql):
    return con.execute(sql).fetchone()[0]

print("=== BASIC COUNTS ===")
print("pages ns0:", q("SELECT COUNT(*) FROM page_dim WHERE page_namespace=0"))
print("categories ns14:", q("SELECT COUNT(*) FROM page_dim WHERE page_namespace=14"))
print("page_to_category rows:", q("SELECT COUNT(*) FROM page_to_category"))
print("distinct categories used by pages:", q("SELECT COUNT(DISTINCT category_title) FROM page_to_category"))
print("cat_child_parent edges:", q("SELECT COUNT(*) FROM cat_child_parent"))
print("distinct child categories:", q("SELECT COUNT(DISTINCT child_category) FROM cat_child_parent"))
print("distinct parent categories:", q("SELECT COUNT(DISTINCT parent_category) FROM cat_child_parent"))

print("\n=== NULL/EMPTY CHECKS ===")
print("null category_title in page_to_category:", q("SELECT COUNT(*) FROM page_to_category WHERE category_title IS NULL OR category_title=''"))
print("null parent_category in cat_child_parent:", q("SELECT COUNT(*) FROM cat_child_parent WHERE parent_category IS NULL OR parent_category=''"))

print("\n=== JOIN CONSISTENCY ===")
# todo page_id em page_to_category deve existir em page_dim (ns0)
print("page_to_category missing page_dim:", q("""
    SELECT COUNT(*)
    FROM page_to_category ptc
    LEFT JOIN page_dim p ON p.page_id = ptc.page_id
    WHERE p.page_id IS NULL
"""))
# todo child_category em cat_child_parent deve existir como uma categoria (ns14)
print("child_category not in ns14:", q("""
    SELECT COUNT(*)
    FROM cat_child_parent c
    LEFT JOIN page_dim p ON p.page_namespace=14 AND p.page_title = c.child_category
    WHERE p.page_id IS NULL
"""))

print("\n=== SAMPLES ===")
print("sample categories from page_to_category:")
rows = con.execute("""
    SELECT category_title, COUNT(*) AS n
    FROM page_to_category
    GROUP BY category_title
    ORDER BY n DESC
    LIMIT 10
""").fetchall()
for r in rows:
    print(r)

print("\nDone.")