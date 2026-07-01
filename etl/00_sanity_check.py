import datetime as dt
from etl.common import load_config, pageview_complete_url, iter_bz2_lines_from_url


def main():
    cfg = load_config()
    project = cfg["project"]
    agent = cfg["pageviews"]["agent"]

    # teste com uma data "segura" (ajuste se quiser)
    test_date = dt.date(2016, 1, 1)
    url = pageview_complete_url(test_date, agent)

    total = 0
    kept = 0
    missing_id = 0

    for line in iter_bz2_lines_from_url(url):
        total += 1
        parts = line.strip().split()
        if len(parts) < 4:
            continue
        if parts[0] != project:
            continue

        # Esperado (2015+): project title page_id daily_total ...
        if parts[2].isdigit():
            kept += 1
        else:
            missing_id += 1

        if kept >= 1000:
            break

    print("SANITY CHECK")
    print("URL:", url)
    print("lines_scanned:", total)
    print("kept_with_page_id:", kept)
    print("missing_page_id:", missing_id)


if __name__ == "__main__":
    main()