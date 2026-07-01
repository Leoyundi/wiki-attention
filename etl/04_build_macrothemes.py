# etl/04_build_macrothemes.py
import os
import duckdb
from etl.common import load_config, ensure_dir

MAX_DEPTH_DEFAULT = 6

# (mantive exatamente seu MACROS atual)
MACROS = {
    "Culture_and_the_arts": [
        "The_arts", "Literature", "Poetry", "Comics",
        "Film", "Television", "Music", "Opera", "Theatre",
        "Visual_arts", "Architecture", "Painting", "Photography", "Sculpture", "Design",
        "Dance", "Museums",
        "Video_games", "Board_games", "Card_games", "Role-playing_games",
        "Fashion", "Humor",
    ],
    "Geography_and_places": [
        "Countries", "Cities", "Populated_places", "Regions", "Territories",
        "Mountains", "Rivers", "Lakes", "Oceans", "Islands", "Deserts",
        "Landforms", "Protected_areas",
    ],
    "Health_and_fitness": [
        "Medicine", "Diseases", "Public_health", "Mental_health",
        "Epidemiology", "Pharmacy", "Hospitals",
        "Nutrition", "Dietetics",
        "Physical_exercise", "Running", "Walking", "Weight_training", "Yoga",
        "Hygiene", "Oral_hygiene",
    ],
    "History_and_events": [
        "History", "Military_history", "Wars", "Revolutions", "Empires",
        "Historiography", "Timelines", "Decades", "Centuries",
    ],
    "Human_activities": [
        "Politics", "Government", "Elections",
        "Law", "Crime", "Education",
        "Transport", "Travel", "Aviation",
        "Agriculture", "Industry", "Manufacturing",
        "Work", "Trade",
        "War",
        "Communication",
    ],
    "Mathematics_and_logic": [
        "Mathematics", "Applied_mathematics", "Discrete_mathematics", "Mathematical_analysis",
        "Mathematical_concepts", "Mathematical_theorems",
        "Algebra", "Geometry", "Calculus", "Trigonometry", "Number_theory",
        "Statistics", "Probability", "Regression_analysis", "Time_series",
        "Graph_theory", "Combinatorics", "Set_theory", "Mathematical_logic",
        "Optimization", "Operations_research",
    ],
    "Natural_and_physical_sciences": [
        "Natural_sciences", "Physical_sciences", "Earth_sciences", "Life_sciences",
        "Biology", "Botany", "Zoology", "Ecology", "Evolution",
        "Physics", "Chemistry", "Astronomy", "Space", "Universe",
        "Earth_sciences", "Geology", "Geophysics", "Meteorology", "Oceanography", "Hydrology",
        "Environmental_science", "Climate",
        "Neuroscience",
    ],
    "People_and_self": [
        "Actors", "Musicians", "Singers", "Writers",
        "Politicians", "Scientists", "Astronauts", "Inventors",
        "Athletes", "Sportspeople",
        "Personal_life", "Employment", "Interpersonal_relationships", "Love",
        "Surnames",
    ],
    "Philosophy_and_thinking": [
        "Philosophical_concepts", "Schools_of_philosophy", "Philosophers",
        "Philosophy", "Ethics", "Epistemology", "Metaphysics", "Aesthetics",
        "Cognition", "Cognitive_biases", "Memory", "Perception", "Problem_solving",
        "Intelligence",
    ],
    "Religion_and_belief_systems": [
        "Religion", "Theology", "Prayer", "Ritual",
        "Christianity", "Islam", "Judaism", "Buddhism", "Hinduism", "Sikhism",
        "Atheism", "Agnosticism",
    ],
    "Society_and_social_sciences": [
        "Economics", "Finance", "Business", "Money",
        "Sociology", "Psychology", "Anthropology", "Archaeology",
        "International_relations", "Political_science", "Public_administration",
        "Demography", "Population",
        "Media_studies", "Mass_media", "Linguistics",
        "Rights", "Organizations",
    ],
    "Technology_and_applied_sciences": [
        "Information_technology", "Computer_programming", "Programming_languages",
        "Electrical_engineering", "Mechanical_engineering", "Civil_engineering",
        "Computing", "Computer_science", "Software", "Software_engineering",
        "Artificial_intelligence", "Computer_security", "Internet", "Telecommunications",
        "Electronics", "Semiconductors",
        "Engineering", "Robotics", "Energy",
        "Biotechnology", "Nanotechnology",
        "Construction", "Manufacturing",
        "Aerospace_engineering", "Civil_engineering", "Mechanical_engineering",
    ],
}

def main():
    cfg = load_config()
    wiki = cfg["snapshot"]["wiki"]
    dump_date = cfg["snapshot"]["dump_date"]
    snapshot_db = os.path.join(cfg["paths"]["intermediate"], f"{wiki}-{dump_date}-snapshot.duckdb")

    out_dir = cfg["paths"]["processed"]
    ensure_dir(out_dir)

    out_macro = os.path.join(out_dir, "category_to_macro.parquet").replace("\\", "/")
    out_macro_seed = os.path.join(out_dir, "category_to_macro_seed.parquet").replace("\\", "/")

    max_depth = cfg.get("macrothemes", {}).get("max_depth", MAX_DEPTH_DEFAULT)

    con = duckdb.connect(snapshot_db)
    con.execute("PRAGMA threads=8;")

    # Universo de categorias
    con.execute("DROP TABLE IF EXISTS all_categories;")
    con.execute("""
        CREATE TEMP TABLE all_categories AS
        SELECT DISTINCT category_title AS category FROM page_to_category
        UNION
        SELECT DISTINCT child_category AS category FROM cat_child_parent
        UNION
        SELECT DISTINCT parent_category AS category FROM cat_child_parent;
    """)

    # Seeds raw
    con.execute("DROP TABLE IF EXISTS macro_seeds_raw;")
    con.execute("CREATE TEMP TABLE macro_seeds_raw(seed VARCHAR, macro VARCHAR);")

    seed_rows = []
    for macro, seeds in MACROS.items():
        for s in seeds:
            seed_rows.append((s, macro))
    con.executemany("INSERT INTO macro_seeds_raw VALUES (?, ?)", seed_rows)

    # Seeds válidas (existem como Category ns=14 no snapshot)
    con.execute("DROP TABLE IF EXISTS macro_seeds;")
    con.execute("""
        CREATE TEMP TABLE macro_seeds AS
        SELECT r.seed, r.macro
        FROM macro_seeds_raw r
        JOIN page_dim p
          ON p.page_namespace=14 AND p.page_title = r.seed;
    """)

    missing = con.execute("""
        SELECT r.macro, r.seed
        FROM macro_seeds_raw r
        LEFT JOIN macro_seeds s
          ON s.seed=r.seed AND s.macro=r.macro
        WHERE s.seed IS NULL
        ORDER BY r.macro, r.seed;
    """).fetchall()

    if missing:
        print("WARNING: seeds não encontradas no snapshot (serão ignoradas):")
        for macro, seed in missing[:100]:
            print(f"  - {macro}: {seed}")
        if len(missing) > 100:
            print(f"  ... ({len(missing)-100} outras)")

    n_seeds = con.execute("SELECT COUNT(*) FROM macro_seeds").fetchone()[0]
    print(f"Using {n_seeds} valid seeds. BFS max_depth={max_depth}")

    # BFS: inclui seed no estado, para conseguirmos atribuir seed depois
    con.execute("DROP TABLE IF EXISTS bfs_reach_seed;")
    con.execute(f"""
        CREATE TEMP TABLE bfs_reach_seed AS
        WITH RECURSIVE bfs(macro, seed, category, depth) AS (
            SELECT macro, seed, seed AS category, 0 AS depth
            FROM macro_seeds
            UNION ALL
            SELECT b.macro, b.seed, c.child_category AS category, b.depth + 1 AS depth
            FROM bfs b
            JOIN cat_child_parent c
              ON c.parent_category = b.category
            WHERE b.depth < {int(max_depth)}
        )
        SELECT
            category,
            macro,
            seed,
            MIN(depth) AS min_depth
        FROM bfs
        GROUP BY category, macro, seed;
    """)

    # Mantém só categorias relevantes
    con.execute("DROP TABLE IF EXISTS reach_seed;")
    con.execute("""
        CREATE TEMP TABLE reach_seed AS
        SELECT r.*
        FROM bfs_reach_seed r
        JOIN all_categories ac ON ac.category = r.category;
    """)

    # min_depth por (category, macro) (agrega sobre seeds)
    con.execute("DROP TABLE IF EXISTS reach_macro;")
    con.execute("""
        CREATE TEMP TABLE reach_macro AS
        SELECT category, macro, MIN(min_depth) AS min_depth
        FROM reach_seed
        GROUP BY category, macro;
    """)

    # Escolhe macros mais próximos (menor min_depth global por categoria)
    con.execute("DROP TABLE IF EXISTS best_macros;")
    con.execute("""
        CREATE TEMP TABLE best_macros AS
        SELECT
            category,
            macro,
            min_depth,
            MIN(min_depth) OVER (PARTITION BY category) AS best_depth
        FROM reach_macro
        QUALIFY min_depth = best_depth;
    """)

    # Peso do macro (empates entre macros)
    con.execute("DROP TABLE IF EXISTS macro_weighted;")
    con.execute("""
        CREATE TEMP TABLE macro_weighted AS
        SELECT
            category,
            macro,
            min_depth,
            1.0 / COUNT(*) OVER (PARTITION BY category) AS macro_weight
        FROM best_macros;
    """)

    # ---- Export 1: category_to_macro (como você já usa hoje)
    con.execute("DROP TABLE IF EXISTS category_to_macro;")
    con.execute("""
        CREATE TEMP TABLE category_to_macro AS
        SELECT category, macro, macro_weight AS weight, min_depth
        FROM macro_weighted
        UNION ALL
        SELECT ac.category, 'Other' AS macro, 1.0 AS weight, NULL::INTEGER AS min_depth
        FROM all_categories ac
        LEFT JOIN (SELECT DISTINCT category FROM macro_weighted) m
          ON m.category = ac.category
        WHERE m.category IS NULL;
    """)
    con.execute(f"""
        COPY (SELECT category, macro, weight, min_depth FROM category_to_macro)
        TO '{out_macro}' (FORMAT PARQUET);
    """)
    print("Wrote:", out_macro)

    # ---- Agora: escolher SEEDS “mais próximas” para cada (category, macro) escolhido
    # Seeds candidatas = aquelas que atingem a categoria com min_depth == macro min_depth.
    con.execute("DROP TABLE IF EXISTS best_seeds;")
    con.execute("""
        CREATE TEMP TABLE best_seeds AS
        SELECT
            rs.category,
            rs.macro,
            rs.seed,
            rs.min_depth,
            mw.macro_weight
        FROM reach_seed rs
        JOIN macro_weighted mw
          ON mw.category = rs.category AND mw.macro = rs.macro
        WHERE rs.min_depth = mw.min_depth;
    """)

    # Peso do seed dentro do macro (empates entre seeds no mesmo macro)
    con.execute("DROP TABLE IF EXISTS category_to_macro_seed;")
    con.execute("""
        CREATE TEMP TABLE category_to_macro_seed AS
        SELECT
            category,
            macro,
            seed,
            min_depth,
            macro_weight,
            (1.0 / COUNT(*) OVER (PARTITION BY category, macro)) AS seed_weight,
            (macro_weight * (1.0 / COUNT(*) OVER (PARTITION BY category, macro))) AS weight
        FROM best_seeds;
    """)

    con.execute(f"""
        COPY (SELECT category, macro, seed, weight, macro_weight, seed_weight, min_depth
              FROM category_to_macro_seed)
        TO '{out_macro_seed}' (FORMAT PARQUET);
    """)
    print("Wrote:", out_macro_seed)

    # Stats rápidas
    total = con.execute("SELECT COUNT(*) FROM all_categories").fetchone()[0]
    mapped = con.execute("SELECT COUNT(DISTINCT category) FROM macro_weighted").fetchone()[0]
    other = total - mapped
    print(f"Total categories: {total:,}")
    print(f"Mapped (non-Other): {mapped:,} ({mapped/total:.2%})")
    print(f"Unmapped (Other): {other:,} ({other/total:.2%})")

if __name__ == "__main__":
    main()