import os
import sys
import bz2
import gzip
import io
import re
import json
import yaml
import shutil
import pathlib
import datetime as dt
from dataclasses import dataclass
from typing import Iterator, Optional, Tuple

import requests
from tqdm import tqdm


def load_config(path: str = "config/config.yaml") -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def ensure_dir(path: str) -> None:
    pathlib.Path(path).mkdir(parents=True, exist_ok=True)


def daterange(start: dt.date, end: dt.date) -> Iterator[dt.date]:
    cur = start
    while cur <= end:
        yield cur
        cur += dt.timedelta(days=1)


def parse_date(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def pageview_complete_url(date: dt.date, agent: str) -> str:
    # https://dumps.wikimedia.org/other/pageview_complete/YYYY/YYYY-MM/pageviews-YYYYMMDD-user.bz2
    y = date.strftime("%Y")
    ym = date.strftime("%Y-%m")
    ymd = date.strftime("%Y%m%d")
    return f"https://dumps.wikimedia.org/other/pageview_complete/{y}/{ym}/pageviews-{ymd}-{agent}.bz2"


def wikidump_url(wiki: str, dump_date: str, filename: str) -> str:
    # exemplo: https://dumps.wikimedia.org/enwiki/latest/enwiki-latest-page.sql.gz
    return f"https://dumps.wikimedia.org/{wiki}/{dump_date}/{wiki}-{dump_date}-{filename}"


def download_file(url: str, dest_path: str, chunk_size: int = 1024 * 1024) -> None:
    ensure_dir(os.path.dirname(dest_path))
    if os.path.exists(dest_path) and os.path.getsize(dest_path) > 0:
        return  # já existe

    with requests.get(url, stream=True, timeout=120) as r:
        if r.status_code == 404:
            raise FileNotFoundError(f"404: {url}")
        r.raise_for_status()

        total = int(r.headers.get("Content-Length", 0))
        tmp_path = dest_path + ".part"

        with open(tmp_path, "wb") as f, tqdm(
            total=total if total > 0 else None,
            unit="B",
            unit_scale=True,
            desc=os.path.basename(dest_path),
        ) as pbar:
            for chunk in r.iter_content(chunk_size=chunk_size):
                if chunk:
                    f.write(chunk)
                    pbar.update(len(chunk))

        os.replace(tmp_path, dest_path)


def iter_bz2_lines_from_url(url: str, encoding: str = "utf-8") -> Iterator[str]:
    # Streaming: baixa e descomprime bz2 sem salvar o arquivo inteiro
    with requests.get(url, stream=True, timeout=120) as r:
        if r.status_code == 404:
            raise FileNotFoundError(f"404: {url}")
        r.raise_for_status()
        # r.raw é file-like; bz2 consegue ler
        with bz2.BZ2File(r.raw) as bz:
            text = io.TextIOWrapper(bz, encoding=encoding, errors="replace", newline="")
            for line in text:
                yield line


def open_maybe_gzip(path: str) -> io.TextIOBase:
    # dumps SQL são .sql.gz
    f = gzip.open(path, "rt", encoding="utf-8", errors="replace", newline="")
    return f


_INSERT_RE = re.compile(r"^INSERT INTO `(?P<table>[^`]+)` VALUES ")


def iter_sql_insert_rows(sql_gz_path: str, table_name: str):
    """
    Parser robusto para linhas do tipo:
      INSERT INTO `table` VALUES (...),(...),...;
    Retorna cada tuple como lista de strings/None (NULL -> None).
    Lida com aspas simples e escapes com backslash.
    """
    import gzip

    prefix = f"INSERT INTO `{table_name}` VALUES "
    with gzip.open(sql_gz_path, "rt", encoding="utf-8", errors="replace", newline="") as f:
        for line in f:
            if not line.startswith(prefix):
                continue

            s = line[len(prefix):].strip()
            # remove ';' final, se existir
            if s.endswith(";"):
                s = s[:-1]

            i = 0
            n = len(s)

            while i < n:
                # pula até o próximo '('
                while i < n and s[i] != "(":
                    i += 1
                if i >= n:
                    break

                i += 1  # pula '('
                row = []
                field_chars = []

                in_str = False
                esc = False

                while i < n:
                    ch = s[i]

                    if in_str:
                        if esc:
                            field_chars.append(ch)
                            esc = False
                        elif ch == "\\":
                            esc = True
                        elif ch == "'":
                            in_str = False
                        else:
                            field_chars.append(ch)
                    else:
                        if ch == "'":
                            in_str = True
                        elif ch == ",":
                            raw = "".join(field_chars).strip()
                            row.append(None if raw == "NULL" else raw)
                            field_chars = []
                        elif ch == ")":
                            raw = "".join(field_chars).strip()
                            row.append(None if raw == "NULL" else raw)
                            field_chars = []
                            i += 1  # consome ')'
                            break
                        else:
                            field_chars.append(ch)

                    i += 1

                yield row


def detect_categorylinks_schema(categorylinks_sql_gz: str) -> str:
    """
    Retorna "cl_to" ou "cl_target_id" dependendo do CREATE TABLE do dump.
    """
    with open_maybe_gzip(categorylinks_sql_gz) as f:
        in_create = False
        buf = []
        for line in f:
            if line.startswith("CREATE TABLE `categorylinks`"):
                in_create = True
            if in_create:
                buf.append(line)
                if line.strip().endswith(";"):
                    break

    ddl = "".join(buf)
    if "cl_to" in ddl:
        return "cl_to"
    if "cl_target_id" in ddl:
        return "cl_target_id"
    raise RuntimeError("Não consegui detectar schema de categorylinks (cl_to vs cl_target_id).")

def get_table_columns(sql_gz_path: str, table_name: str) -> list[str]:
    """
    Lê o CREATE TABLE do dump e devolve a lista de colunas na ordem correta.
    Funciona bem com dumps MySQL do Wikimedia.
    """
    import re

    cols = []
    with open_maybe_gzip(sql_gz_path) as f:
        in_create = False
        for line in f:
            if line.startswith(f"CREATE TABLE `{table_name}`"):
                in_create = True
                continue
            if in_create:
                # linhas de coluna começam com: `colname`
                m = re.match(r"^\s*`([^`]+)`\s+", line)
                if m:
                    cols.append(m.group(1))
                # fim do CREATE TABLE
                if line.strip().startswith(")"):
                    break

    if not cols:
        raise RuntimeError(f"Não encontrei colunas no CREATE TABLE de {table_name}.")
    return cols