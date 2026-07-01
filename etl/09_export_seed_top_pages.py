# etl/08_export_seed_top_pages.py
import os
import io
import bz2
import csv
import time
import heapq
import datetime as dt
from collections import defaultdict
from typing import Dict, Iterator, List, Tuple, Optional, Set

import duckdb
import requests
from tqdm import tqdm

from etl.common import (
    load_config,
    ensure_dir,
    parse_date,
    daterange,
    pageview_complete_url,
)

# -----------------------------
# Parsing robusto do pageview_complete
# -----------------------------
def extract_page_id_and_views(parts: List[str]) -> Tuple[Optional[int], Optional[int]]:
    """
    Extrai (page_id, views) de uma linha do pageview_complete.
    Estratégia:
      - procurar token numérico como page_id entre posições [2..6]
      - views = primeiro token numérico após o page_id
    """
    for p in range(2, min(len(parts), 7)):
        tok = parts[p]
        if not tok or not tok.isdigit():
            continue
        pid = int(tok)

        j = p + 1
        while j < len(parts) and (not parts[j] or not parts[j].isdigit()):
            j += 1
        if j >= len(parts):
            continue

        v = int(parts[j])
        if v <= 0:
            continue

        return pid, v

    return None, None


def iter_bz2_lines_from_url_retry(
    url: str,
    encoding: str = "utf-8",
    timeout: int = 120,
    retries: int = 6,
    backoff_sec: float = 2.0,
) -> Iterator[str]:
    """
    Streaming + retry (recomeça do início em caso de falha de rede).
    """
    last_err = None
    for attempt in range(retries):
        try:
            with requests.get(url, stream=True, timeout=timeout) as r:
                if r.status_code == 404:
                    raise FileNotFoundError(f"404: {url}")
                r.raise_for_status()

                with bz2.BZ2File(r.raw) as bz:
                    text = io.TextIOWrapper(bz, encoding=encoding, errors="replace", newline="")
                    for line in text:
                        yield line
            return
        except FileNotFoundError:
            raise
        except Exception as e:
            last_err = e
            sleep_s = backoff_sec * (2 ** attempt)
            print(f"[download] erro: {type(e).__name__}: {e} | retry em {sleep_s:.1f}s ({attempt+1}/{retries})")
            time.sleep(sleep_s)

    raise RuntimeError(f"Falha após {retries} tentativas: {url}\nÚltimo erro: {last_err}")


# -----------------------------
# Lê seeds top-N por dia do macro selecionado
# -----------------------------
def load_top_seeds_for_macro_by_day(
    seeds_dir: str,
    macro: str,
    max_rank: int,
    start: dt.date,
    end: dt.date,
) -> Tuple[Dict[str, List[str]], Set[str]]:
    """
    Lê /seeds/<MACRO>.csv e retorna:
      - day_to_seeds: dateStr -> [seed...]
      - seeds_in_range: set(seeds) dentro do intervalo
    """
    path = os.path.join(seeds_dir, f"{macro}.csv")
    if not os.path.exists(path):
        raise FileNotFoundError(f"Arquivo do macro não encontrado: {path}")

    day_to_seeds: Dict[str, List[str]] = {}
    seeds_in_range: Set[str] = set()

    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or not {"date", "seed", "rank"}.issubset(reader.fieldnames):
            raise RuntimeError(f"CSV inválido (precisa de date,seed,rank): {path}")

        for row in reader:
            date_str = row["date"]
            try:
                d = dt.date.fromisoformat(date_str)
            except Exception:
                continue
            if d < start or d > end:
                continue

            try:
                rank = int(row["rank"])
            except Exception:
                continue
            if rank > max_rank:
                continue

            seed = row["seed"]
            day_to_seeds.setdefault(date_str, []).append(seed)
            seeds_in_range.add(seed)

    # dedup preservando ordem
    for dstr in list(day_to_seeds.keys()):
        uniq = []
        seen = set()
        for s in day_to_seeds[dstr]:
            if s not in seen:
                uniq.append(s)
                seen.add(s)
        day_to_seeds[dstr] = uniq

    return day_to_seeds, seeds_in_range


# -----------------------------
# Carrega pesos seed_page_weights em memória como page_id -> [(seed, weight)]
# -----------------------------
def load_page_to_seed_edges(
    con: duckdb.DuckDBPyConnection,
    seeds_needed: Set[str],
) -> Dict[int, List[Tuple[str, float]]]:
    """
    Lê seed_page_weights só para seeds_needed e constrói dict:
      page_id -> [(seed, weight), ...]
    """
    if not seeds_needed:
        return {}

    con.execute("DROP TABLE IF EXISTS wanted_seeds;")
    con.execute("CREATE TEMP TABLE wanted_seeds(seed VARCHAR);")
    con.executemany("INSERT INTO wanted_seeds VALUES (?);", [(s,) for s in sorted(seeds_needed)])

    has_tbl = con.execute("""
      SELECT COUNT(*)
      FROM information_schema.tables
      WHERE table_name='seed_page_weights'
    """).fetchone()[0]
    if has_tbl == 0:
        raise RuntimeError("Tabela seed_page_weights não encontrada no weights DB.")

    rows = con.execute("""
        SELECT spw.page_id, spw.seed, spw.weight
        FROM seed_page_weights spw
        JOIN wanted_seeds ws ON ws.seed = spw.seed
    """).fetchall()

    page_edges: Dict[int, List[Tuple[str, float]]] = defaultdict(list)
    for page_id, seed, w in rows:
        page_edges[int(page_id)].append((str(seed), float(w)))

    return page_edges


def fetch_titles_for_page_ids(
    con: duckdb.DuckDBPyConnection,
    page_ids: List[int],
) -> Dict[int, str]:
    """
    Busca page_title no snapshot (snap.page_dim) para os page_ids (ns0).
    """
    if not page_ids:
        return {}

    con.execute("DROP TABLE IF EXISTS wanted_pages;")
    con.execute("CREATE TEMP TABLE wanted_pages(page_id BIGINT);")
    con.executemany("INSERT INTO wanted_pages VALUES (?);", [(int(pid),) for pid in page_ids])

    rows = con.execute("""
        SELECT p.page_id, p.page_title
        FROM snap.page_dim p
        JOIN wanted_pages w ON w.page_id = p.page_id
        WHERE p.page_namespace = 0
    """).fetchall()

    return {int(pid): str(title) for pid, title in rows}


# -----------------------------
# MAIN (modo macro selecionado)
# -----------------------------
def main():
    cfg = load_config()

    default_seeds_dir = os.path.join("dashboard", "public", "data", "seeds")
    default_out_dir = os.path.join("dashboard", "public", "data", "seed_pages")
    default_weights_db = os.path.join(cfg["paths"]["intermediate"], "seed_weights.duckdb")

    import argparse
    parser = argparse.ArgumentParser(
        description="Exporta /seed_pages/<MACRO>.csv com Top-N páginas por (dia, seed) APENAS para um macro selecionado."
    )
    parser.add_argument("--start", type=str, default=cfg["pageviews"]["start_date"], help="YYYY-MM-DD")
    parser.add_argument("--end", type=str, default=cfg["pageviews"]["end_date"], help="YYYY-MM-DD")
    parser.add_argument("--macro", type=str, required=True, help="Nome do macro (ex: Culture_and_the_arts)")
    parser.add_argument("--seeds-dir", type=str, default=default_seeds_dir)
    parser.add_argument("--out-dir", type=str, default=default_out_dir)
    parser.add_argument("--weights-db", type=str, default=default_weights_db)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--memory", type=str, default="10GB")
    parser.add_argument("--tempdir", type=str, default=None, help="Ex: D:/duckdb_tmp")
    parser.add_argument("--top-pages", type=int, default=5)
    parser.add_argument("--max-seeds-per-day", type=int, default=15)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--verbose-day", action="store_true")
    parser.add_argument("--parse-log-every", type=int, default=5_000_000)
    args = parser.parse_args()

    start = parse_date(args.start)
    end = parse_date(args.end)

    project = cfg["project"]                  # "en.wikipedia"
    agent = cfg["pageviews"]["agent"]         # "user"
    wiki = cfg["snapshot"]["wiki"]            # "enwiki"
    dump_date = cfg["snapshot"]["dump_date"]  # "latest"
    snapshot_db = os.path.join(cfg["paths"]["intermediate"], f"{wiki}-{dump_date}-snapshot.duckdb")

    seeds_dir = args.seeds_dir
    out_dir = args.out_dir
    ensure_dir(out_dir)

    macro = args.macro

    print(f"[etl08-macro] macro={macro} start={start} end={end}")
    print(f"[etl08-macro] seeds_dir={os.path.abspath(seeds_dir)}")
    print(f"[etl08-macro] out_dir={os.path.abspath(out_dir)}")
    print(f"[etl08-macro] snapshot_db={os.path.abspath(snapshot_db)}")
    print(f"[etl08-macro] weights_db={os.path.abspath(args.weights_db)}")

    # 1) Seeds top-15 por dia desse macro
    day_to_seeds, seeds_in_range = load_top_seeds_for_macro_by_day(
        seeds_dir=seeds_dir,
        macro=macro,
        max_rank=args.max_seeds_per_day,
        start=start,
        end=end,
    )
    print(f"[etl08-macro] dias com seeds: {len(day_to_seeds)} | seeds únicas no range: {len(seeds_in_range)}")

    # 2) Overwrite (apaga o arquivo único de saída)
    out_path = os.path.join(out_dir, f"{macro}.csv")
    if args.overwrite and os.path.exists(out_path):
        os.remove(out_path)

    # 3) Conecta no weights DB e ATTACH snapshot
    con = duckdb.connect(args.weights_db)
    con.execute(f"PRAGMA threads={int(args.threads)};")
    con.execute(f"PRAGMA memory_limit='{args.memory}';")
    if args.tempdir:
        con.execute(f"PRAGMA temp_directory='{args.tempdir.replace('\\', '/')}';")
    con.execute(f"ATTACH '{snapshot_db.replace('\\', '/')}' AS snap;")

    # 4) Carrega edges page_id -> seeds/weights (só seeds desse macro no range)
    print("[etl08-macro] carregando seed_page_weights em memória (page_id -> seeds)...")
    t0 = time.time()
    page_edges = load_page_to_seed_edges(con, seeds_in_range)
    print(f"[etl08-macro] page_edges: {len(page_edges):,} page_ids (t={(time.time()-t0):.1f}s)")

    # 5) Writer único
    is_new = not os.path.exists(out_path)
    f = open(out_path, "a", encoding="utf-8", newline="")
    w = csv.writer(f)
    if is_new:
        w.writerow(["date", "seed", "page_title", "page_views", "rank"])

    try:
        for day in tqdm(list(daterange(start, end)), desc="Days"):
            date_str = day.isoformat()
            seeds_needed = set(day_to_seeds.get(date_str, []))
            if not seeds_needed:
                continue

            url = pageview_complete_url(day, agent)

            if args.verbose_day:
                print(f"[{date_str}] seeds_needed={len(seeds_needed)} | baixando+parseando...")

            # 5.1) parse streaming; só acumula views para páginas que conectam a alguma seed_needed
            interesting_views: Dict[int, int] = {}
            missing = 0
            lines_seen = 0
            proj_lines = 0
            hits = 0

            try:
                for line in iter_bz2_lines_from_url_retry(url):
                    lines_seen += 1
                    parts = line.strip().split()
                    if len(parts) < 4:
                        continue
                    if parts[0] != project:
                        continue
                    proj_lines += 1

                    pid, v = extract_page_id_and_views(parts)
                    if pid is None:
                        missing += 1
                        continue

                    edges = page_edges.get(pid)
                    if not edges:
                        continue

                    ok = False
                    for seed, _wt in edges:
                        if seed in seeds_needed:
                            ok = True
                            break
                    if not ok:
                        continue

                    interesting_views[pid] = interesting_views.get(pid, 0) + v
                    hits += 1

                    if args.verbose_day and args.parse_log_every > 0 and (lines_seen % args.parse_log_every == 0):
                        print(
                            f"[{date_str}] lines={lines_seen:,} proj={proj_lines:,} "
                            f"interesting_pages={len(interesting_views):,} hits={hits:,} missing={missing:,}"
                        )

            except FileNotFoundError:
                if args.verbose_day:
                    print(f"[{date_str}] 404 (sem arquivo) -> pulando")
                continue

            if not interesting_views:
                if args.verbose_day:
                    print(f"[{date_str}] WARNING: nenhum page_id interessante encontrado (pulando)")
                continue

            if args.verbose_day:
                print(
                    f"[{date_str}] parse ok: interesting_pages={len(interesting_views):,} hits={hits:,} missing={missing:,}"
                )

            # 5.2) top-N páginas por seed (heap)
            topn = int(args.top_pages)
            heaps: Dict[str, List[Tuple[float, int]]] = {s: [] for s in seeds_needed}

            for pid, views in interesting_views.items():
                for seed, wt in page_edges[pid]:
                    if seed not in seeds_needed:
                        continue
                    contrib = float(views) * float(wt)
                    h = heaps[seed]
                    if len(h) < topn:
                        heapq.heappush(h, (contrib, pid))
                    else:
                        if contrib > h[0][0]:
                            heapq.heapreplace(h, (contrib, pid))

            # 5.3) resolve títulos só dos page_ids usados no top
            needed_page_ids: List[int] = []
            for seed in seeds_needed:
                for _contrib, pid in heaps.get(seed, []):
                    needed_page_ids.append(pid)
            needed_page_ids = sorted(set(needed_page_ids))

            title_map = fetch_titles_for_page_ids(con, needed_page_ids)

            # 5.4) escreve no CSV único do macro
            rows_written = 0
            for seed in day_to_seeds.get(date_str, []):
                h = heaps.get(seed, [])
                if not h:
                    continue
                best = sorted(h, key=lambda x: x[0], reverse=True)
                for rank, (contrib, pid) in enumerate(best, start=1):
                    title = title_map.get(pid, str(pid))
                    page_views = int(round(contrib))
                    w.writerow([date_str, seed, title, page_views, rank])
                    rows_written += 1

            f.flush()
            if args.verbose_day:
                print(f"[{date_str}] done. seeds={len(seeds_needed)} rows_written={rows_written}")

    finally:
        f.close()
        con.close()

    print(f"[etl08-macro] Done. Output: {out_path}")


if __name__ == "__main__":
    main()


# python -m etl.09_export_seed_top_pages --macro <MACRO> --start 2016-01-01 --end 2025-12-31 --overwrite --weights-db data/intermediate/seed_weights.duckdb