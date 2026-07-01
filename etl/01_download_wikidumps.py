import os
from etl.common import load_config, ensure_dir, wikidump_url, download_file

FILES = [
    "page.sql.gz",
    "categorylinks.sql.gz",
    "linktarget.sql.gz",  # só é usado se schema for cl_target_id
]


def main():
    cfg = load_config()
    wiki = cfg["snapshot"]["wiki"]
    dump_date = cfg["snapshot"]["dump_date"]
    out_dir = cfg["paths"]["wikidumps"]
    ensure_dir(out_dir)

    for fname in FILES:
        url = wikidump_url(wiki, dump_date, fname)
        dest = os.path.join(out_dir, f"{wiki}-{dump_date}-{fname}")
        print("Downloading:", url)
        try:
            download_file(url, dest)
        except FileNotFoundError as e:
            print("WARNING:", e)
            print("Se você estiver usando dump_date='latest', alguns arquivos podem mudar de nome.")
            raise


if __name__ == "__main__":
    main()