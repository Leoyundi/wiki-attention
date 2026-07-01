# Wiki-Attention

**Wiki-Attention** is a reproducible ETL pipeline and D3.js dashboard for retrospective analysis of Wikipedia attention dynamics. The project combines Wikimedia pageview dumps with Wikipedia structural dumps to aggregate daily attention into category-derived macrothemes, inspect temporal patterns, and drill down into seed/page-level explanations.

The current implementation focuses on `en.wikipedia` and covers the historical period from **2016-01-01 to 2025-12-31** for macrotheme-level and seed-level analysis.

---

## 1. Project Overview

Wikipedia pageviews provide a large-scale signal of information seeking, but page-level traffic is difficult to interpret when the goal is to understand broad thematic dynamics. This project addresses that problem by mapping Wikipedia pages and categories into 12 analytical macrothemes and by providing an interactive dashboard for exploring attention patterns over time.

The final dashboard supports four coordinated views:

1. **Macrotheme overview**
   A weekly 100% stacked streamgraph showing the relative share of 12 macrothemes over time.

2. **Year-over-year macrotheme comparison**
   A vertical streamgraph aligned by day/month of the year for the selected macrotheme.

3. **Daily macrotheme series**
   A daily time series with raw, baseline, and residual modes.

4. **Seed/page-level explanation**
   A Top-15 seed ranking for the selected macrotheme and day, with tooltips showing Top-5 weighted explanatory pages when available.

---

## 2. Repository Structure

```text
wiki-attention/
├── config/
│   └── config.yaml
├── dashboard/
│   ├── index.html
│   ├── package.json
│   ├── public/
│   │   └── data/
│   │       ├── macro_views_wide.csv
│   │       ├── seeds/
│   │       └── seed_pages/
│   └── src/
│       ├── main.js
│       └── style.css
├── data/
│   ├── raw/
│   │   └── wikidumps/
│   ├── intermediate/
│   └── processed/
├── etl/
│   ├── 00_sanity_check.py
│   ├── 01_download_wikidumps.py
│   ├── 02_build_snapshot_db.py
│   ├── 03_aggregate_category_views.py
│   ├── 04_build_macrothemes.py
│   ├── 05_export_macro_views.py
│   ├── 06_export_macro_views_wide.py
│   ├── 07_export_seed_top15_daily.py
│   ├── 08_build_seed_page_weights.py
│   ├── 09_export_seed_top_pages.py
│   └── common.py
├── .env.example
├── .gitignore
├── requirements.txt
├── validate_snapshot.py
├── check_snapshot_counts.py
├── count_parquet.py
├── inspect_day.py
└── README.md
```

The `data/` directory contains large generated artifacts and is not intended to be committed to Git. It contains raw Wikimedia dumps, intermediate DuckDB databases, processed Parquet files, and CSV exports.

---

## 3. Requirements

### 3.1 Python

The ETL pipeline requires Python and the packages listed in `requirements.txt`:

```text
duckdb>=1.0.0
polars>=1.0.0
pyarrow>=16.0.0
tqdm>=4.66.0
requests>=2.32.0
PyYAML>=6.0.1
python-dotenv>=1.0.1
```

### 3.2 Node.js

The dashboard uses:

```text
D3.js 7.9.0
Vite 7.3.1
```

Node.js and npm are required to run the dashboard locally.

---

## 4. Local Setup

### 4.1 Create and activate Python environment

On Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

### 4.2 Install dashboard dependencies

```powershell
cd dashboard
npm install
cd ..
```

---

## 5. Configuration

The main configuration file is:

```text
config/config.yaml
```

Example:

```yaml
project: "en.wikipedia"

pageviews:
  agent: "user"
  start_date: "2025-10-28"
  end_date: "2025-12-31"

snapshot:
  dump_date: "latest"
  wiki: "enwiki"

hierarchy:
  depth: 1

paths:
  raw: "data/raw"
  wikidumps: "data/raw/wikidumps"
  intermediate: "data/intermediate"
  processed: "data/processed"
```

The dates in `config.yaml` define the default processing interval for pageview-related stages. For the final 2016–2025 dataset, the pipeline was executed in multiple smaller date windows due to the large processing time, network interruptions, and local hardware limitations. Therefore, the current dates in `config.yaml` may correspond to the last processed window rather than the full historical period represented in the final exports.

For long runs, update `start_date` and `end_date` in `config.yaml` or use command-line arguments where supported.

---

## 6. ETL Pipeline

The ETL pipeline is organized into numbered stages.

### ETL 00 — Sanity check

Checks whether the Wikimedia `pageview_complete` format contains the expected `page_id` field.

```powershell
python -m etl.00_sanity_check
```

### ETL 01 — Download Wikimedia SQL dumps

Downloads the structural Wikimedia dumps required to build the snapshot:

* `page.sql.gz`
* `categorylinks.sql.gz`
* `linktarget.sql.gz`

```powershell
python -m etl.01_download_wikidumps
```

### ETL 02 — Build snapshot database

Builds the DuckDB structural snapshot from Wikimedia SQL dumps.

```powershell
python -m etl.02_build_snapshot_db
```

The snapshot contains page dimensions, article-to-category links, category-child-to-parent links, and auxiliary count tables used for fractional allocation.

The implementation uses DuckDB and may require a large temporary directory. On the original development machine, a local temporary directory such as `D:\duckdb_tmp` was used.

### ETL 03 — Aggregate daily category views

Aggregates daily pageviews into category-level daily Parquet files using fractional allocation.

```powershell
python -m etl.03_aggregate_category_views
```

This stage processes Wikimedia `pageview_complete` data day by day and may take a long time for large date ranges. For the final historical dataset, this stage was executed in multiple smaller windows.

### ETL 04 — Build macrothemes

Builds the mapping between Wikipedia categories and the 12 analytical macrothemes using manually defined seeds and BFS traversal over the category hierarchy.

```powershell
python -m etl.04_build_macrothemes
```

This stage produces category-to-macrotheme and category-to-macrotheme-seed mappings.

### ETL 05 — Export macrotheme views in LONG format

Exports daily macrotheme time series in LONG format.

```powershell
python -m etl.05_export_macro_views --start 2016-01-01 --end 2025-12-31 --format csv --drop-other
```

### ETL 06 — Export macrotheme views in WIDE format

Exports daily macrotheme time series in WIDE format for the dashboard.

```powershell
python -m etl.06_export_macro_views_wide --start 2016-01-01 --end 2025-12-31 --format csv --drop-other
```

The resulting file is used by the dashboard as:

```text
dashboard/public/data/macro_views_wide.csv
```

### ETL 07 — Export Top-15 seeds per macrotheme and day

Exports Top-15 seed rankings for each macrotheme and day.

```powershell
python -m etl.07_export_seed_top15_daily --start 2016-01-01 --end 2025-12-31 --k 15 --drop-other
```

The resulting files are copied/materialized to:

```text
dashboard/public/data/seeds/
```

There is one seed file per macrotheme.

### ETL 08 — Build seed-page weights

Builds the DuckDB table connecting seeds to pages through weighted category relationships.

```powershell
python -m etl.08_build_seed_page_weights --threads 8 --memory 10GB --tempdir D:/duckdb_tmp --rebuild
```

This stage creates the intermediate `seed_weights.duckdb` database.

### ETL 09 — Export Top explanatory pages per seed and day

Exports Top-5 weighted explanatory pages for selected macrothemes and date windows.

Example:

```powershell
python -m etl.09_export_seed_top_pages ^
  --macro Human_activities ^
  --start 2024-06-01 ^
  --end 2024-12-01 ^
  --top-pages 5 ^
  --max-seeds-per-day 15 ^
  --threads 8 ^
  --memory 10GB ^
  --tempdir D:/duckdb_tmp ^
  --overwrite
```

The resulting files are stored in:

```text
dashboard/public/data/seed_pages/
```

Important: page-level explanation files are generated on demand for selected macrothemes and date windows. Generating seed-page explanations for the full 2016–2025 period and all macrothemes is computationally expensive. On the original development machine, a window of approximately six months for a macrotheme could take roughly 1 to 3 hours to process. For this reason, the final implementation precomputes page-level explanations only for analytically relevant windows.

---

## 7. Dashboard

The dashboard is located in:

```text
dashboard/
```

To run it locally:

```powershell
cd dashboard
npm run dev
```

Then open the local URL shown by Vite in the browser.

To build the dashboard:

```powershell
npm run build
```

To preview a production build:

```powershell
npm run preview
```

---

## 8. Dashboard Data Requirements

The dashboard expects the following data structure:

```text
dashboard/public/data/
├── macro_views_wide.csv
├── seeds/
│   ├── Culture_and_the_arts.csv
│   ├── Geography_and_places.csv
│   ├── Health_and_fitness.csv
│   ├── History_and_events.csv
│   ├── Human_activities.csv
│   ├── Mathematics_and_logic.csv
│   ├── Natural_and_physical_sciences.csv
│   ├── People_and_self.csv
│   ├── Philosophy_and_thinking.csv
│   ├── Religion_and_belief_systems.csv
│   ├── Society_and_social_sciences.csv
│   └── Technology_and_applied_sciences.csv
└── seed_pages/
    ├── Culture_and_the_arts.csv
    ├── Geography_and_places.csv
    ├── Health_and_fitness.csv
    ├── History_and_events.csv
    ├── Human_activities.csv
    ├── Mathematics_and_logic.csv
    ├── Natural_and_physical_sciences.csv
    ├── People_and_self.csv
    ├── Philosophy_and_thinking.csv
    ├── Religion_and_belief_systems.csv
    ├── Society_and_social_sciences.csv
    └── Technology_and_applied_sciences.csv
```

The `macro_views_wide.csv` file is required for the main macrotheme and time-series visualizations.

The files in `seeds/` are required for the Top-15 seed ranking.

The files in `seed_pages/` are required for the Top-5 weighted explanatory page tooltips. These files may cover only selected date windows, depending on which macrothemes and periods were precomputed.

---

## 9. Data Artifacts

The complete local data directory contains large files and is excluded from the repository.

Observed local structure:

```text
data/
├── raw/
│   └── wikidumps/
│       ├── enwiki-latest-categorylinks.sql.gz
│       ├── enwiki-latest-linktarget.sql.gz
│       └── enwiki-latest-page.sql.gz
├── intermediate/
│   ├── enwiki-latest-snapshot.duckdb
│   ├── seed_weights.duckdb
│   └── seed_weights.duckdb.tmp/
└── processed/
    ├── category_views_daily/
    ├── seed_top15_daily/
    ├── category_edges_depth1.parquet
    ├── category_to_macro.parquet
    ├── category_to_macro_seed.parquet
    ├── macro_views_daily_20160101_20251231.csv
    └── macro_views_wide_20160101_20251231.csv
```

Some large local artifacts observed during development:

* `enwiki-latest-snapshot.duckdb`: approximately 3.56 GB
* `seed_weights.duckdb`: approximately 7.57 GB
* `category_edges_depth1.parquet`: approximately 146 MB
* `category_to_macro.parquet`: approximately 46 MB
* `category_to_macro_seed.parquet`: approximately 53 MB
* `macro_views_daily_20160101_20251231.csv`: approximately 2.5 MB
* `macro_views_wide_20160101_20251231.csv`: approximately 404 KB
* daily category Parquet files: approximately 68 MB per day in early 2016

---

## 10. Macrothemes

The project uses 12 analytical macrothemes:

1. Culture and the arts
2. Geography and places
3. Health and fitness
4. History and events
5. Human activities
6. Mathematics and logic
7. Natural and physical sciences
8. People and self
9. Philosophy and thinking
10. Religion and belief systems
11. Society and social sciences
12. Technology and applied sciences

These macrothemes are analytical categories, not official Wikipedia taxonomy classes. They are generated through seed-based traversal of Wikipedia categories.

---

## 11. Development Environment

The project was developed and executed locally on a laptop with the following environment:

```text
Operating system: Windows 11, version 25H2
CPU: 11th Gen Intel(R) Core(TM) i7-11800H @ 2.30GHz
RAM: 16 GB
Storage: 1 TB
Execution mode: local
```

Due to local hardware constraints and the size of the 2016–2025 pageview period, the ETL pipeline was executed incrementally across smaller time windows. Network interruptions during long processing runs were also a practical limitation.

---

## 12. Notes on Reproducibility

The pipeline is modular and can be rerun stage by stage. However, complete reproduction of the full 2016–2025 processing requires substantial time, disk space, and stable network access.

The macrotheme-level and seed-level datasets were generated for the full 2016–2025 period. The page-level explanatory datasets were generated on demand for selected macrothemes and time windows, due to the computational cost of producing them for all macrothemes and all dates.

---

## 13. Known Limitations

* The structural snapshot uses `enwiki-latest` dumps and is static, while pageviews cover 2016–2025.
* Wikipedia categories are noisy and not designed as a strict taxonomy.
* Macrotheme mapping depends on manually selected seed categories and BFS traversal depth.
* Pageviews are attention signals, not direct measures of social importance or causality.
* Top-K seed/page explanations improve readability but hide the long tail of smaller contributors.
* Page-level explanation files may only cover selected date windows.
* Full processing of all macrothemes and all page-level explanations is costly on local hardware.

---

## 14. Author

Leonardo Yundi Aikawa
Master's Dissertation Project
Mestrado em Engenharia da Computação e Ciência de Dados
Instituto Superior Técnico, Universidade de Lisboa
