#!/usr/bin/env python3
"""
DAAD All Degree Programmes (HSK) Search -> Google Sheets
=========================================================
Queries the official DAAD All Degree Programmes (Hochschulkompass / HSK)
JSON API (`https://api.daad.de/api/ajax/hsk/list/en`), which searches across ALL
German universities and programmes.

Boolean & Filter Arguments:
  -q / --keywords       Search query keyword(s) (e.g. robotics, mechatronics)
  --master              Filter for Master's degree
  --bachelor            Filter for Bachelor's degree
  --english             Filter for English-taught courses
  --german              Filter for German-taught courses
  --uas / --hochschule  Filter for Universities of Applied Sciences (Fachhochschule)
  --uni                 Filter for Universities
  --include-teaching    Include Master of Education / Lehramt teaching degrees (excluded by default)
  --include-professional Include continuing-education 'part time degree programmes for professionals' (excluded by default)
"""

import argparse
from datetime import datetime, timezone
import html as html_lib
import re
from concurrent.futures import ThreadPoolExecutor
import requests
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

HSK_API = "https://api.daad.de/api/ajax/hsk/list/en"
HSK_BASE = "https://www.daad.de"

DEFAULT_SA_PATH = "/root/AGY/gsheets-sa.json"
DEFAULT_SPREADSHEET_ID = "1gugFJeO5c1PEVdQYNR6OwFVNujtJkWS1i0szMvwnPDY"

HSK_COLUMNS = [
    "id", "courseName", "university", "institutionType",
    "degree", "languages", "duration", "location", "studyMode",
    "link", "officialUrl"
]

HSK_INSTITUTION_TYPES = {
    1: "University",
    2: "University of Applied Sciences (UAS)",
    3: "Artistic College",
    4: "University of Applied Administrative Sciences",
    5: "Other Higher Education Institution",
}


def fix_link(raw):
    if not raw:
        return ""
    raw = str(raw).strip()
    return raw if raw.startswith("http") else HSK_BASE + ("" if raw.startswith("/") else "/") + raw


def parse_detail_page(url):
    """Fetch an HSK detail page and extract only the official university website lead."""
    if not url:
        return ""
    try:
        html = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15).text
    except Exception:
        return ""

    web_match = re.search(
        r'<a[^>]+href="([^"]+)"[^>]*>(?:(?!</a>).)*?>\s*Website\s*<',
        html,
        re.DOTALL | re.IGNORECASE,
    )
    return html_lib.unescape(web_match.group(1).strip()) if web_match else ""


def _fetch_paginated_items(params):
    """Fetch all items for a given HSK API parameter dict."""
    limit = 100
    offset = 0
    all_items = []
    seen_ids = set()
    total_count = None

    while True:
        page_params = {**params, "hec-limit": limit, "hec-offset": offset}
        resp = requests.get(HSK_API, params=page_params, headers={"Accept": "application/json"}, timeout=60)
        resp.raise_for_status()
        data = resp.json()

        results = data.get("results", {})
        if total_count is None:
            total_count = results.get("count", 0)

        items = results.get("items", [])
        if not items:
            break

        for item in items:
            pid = item.get("id")
            if pid not in seen_ids:
                seen_ids.add(pid)
                all_items.append(item)

        offset += len(items)
        if offset >= total_count:
            break

    return total_count or 0, all_items


def _resolve_languages(base_params, all_items, args):
    """Attach teaching language(s) to each HSK item via fast API facet queries."""
    if args.english and not args.german:
        for item in all_items:
            item["_languages"] = "English"
        return
    if args.german and not args.english:
        for item in all_items:
            item["_languages"] = "German"
        return

    def get_lang_ids(lang_code):
        p = {**base_params, "hec-teachingLanguage": lang_code}
        _, items = _fetch_paginated_items(p)
        return {it.get("id") for it in items}

    with ThreadPoolExecutor(max_workers=2) as ex:
        en_future = ex.submit(get_lang_ids, "2")
        de_future = ex.submit(get_lang_ids, "1")
        en_ids = en_future.result()
        de_ids = de_future.result()

    for item in all_items:
        pid = item.get("id")
        langs = []
        if pid in en_ids:
            langs.append("English")
        if pid in de_ids:
            langs.append("German")
        item["_languages"] = ", ".join(langs) if langs else "Other"


def fetch_hsk_programmes(args):
    """Fetch all matching programmes from DAAD All Degree Programmes (HSK) API with pagination."""
    params = {}
    query_str = " ".join(args.keywords).strip()
    if query_str:
        params["hec-q"] = query_str

    degrees = []
    if args.master:
        degrees.append("37")
    if args.bachelor:
        degrees.append("24")
    if degrees:
        params["hec-degreeType"] = ",".join(degrees)

    langs = []
    if args.english:
        langs.append("2")
    if args.german:
        langs.append("1")
    if langs:
        params["hec-teachingLanguage"] = ",".join(langs)

    insts = []
    if args.uni:
        insts.append("1")
    if args.uas:
        insts.append("2")
    if insts:
        params["hec-institutionType"] = ",".join(insts)

    print(f"Connecting to DAAD All Degree Programmes (HSK) API with parameters: {params}...")
    total_count, all_items = _fetch_paginated_items(params)
    print(f"✓ Found {total_count} matching programs (retrieved {len(all_items)} unique courses).")

    if all_items:
        _resolve_languages(params, all_items, args)

    if all_items and not getattr(args, "include_teaching", False):
        before = len(all_items)
        filtered = []
        for it in all_items:
            deg = ""
            for entry in it.get("items", []):
                if entry.get("name") == "Degree":
                    deg = str(entry.get("text", ""))
                    break
            headline = str(it.get("headline", ""))
            if "master of education" in deg.lower() or "lehramt" in (deg + " " + headline).lower():
                continue
            filtered.append(it)
        if len(filtered) < before:
            print(f"✓ Excluded {before - len(filtered)} Master of Education / Lehramt teaching programme(s).")
        all_items = filtered

    if not getattr(args, "include_professional", False) and all_items:
        before = len(all_items)
        filtered = []
        for it in all_items:
            sm = ""
            for entry in it.get("items", []):
                if entry.get("name") == "Study Mode":
                    t = entry.get("text", "")
                    sm = (" | ".join(str(x) for x in t) if isinstance(t, list) else str(t)).lower()
                    break
            if "part time degree programmes for professionals" in sm:
                continue
            filtered.append(it)
        if len(filtered) < before:
            print(f"✓ Excluded {before - len(filtered)} continuing-education ('part time for professionals') programme(s).")
        all_items = filtered

    columns = list(HSK_COLUMNS)
    if all_items:
        print(f"Fetching officialUrl leads from DAAD detail pages across {len(all_items)} courses...")
        urls = [fix_link(it.get("link", {}).get("url", "")) for it in all_items]
        with ThreadPoolExecutor(max_workers=10) as ex:
            detail_results = list(ex.map(parse_detail_page, urls))

        for item, official_url in zip(all_items, detail_results):
            item["_official_url"] = official_url

    return columns, [hsk_to_row(p) for p in all_items]


def hsk_to_row(item):
    meta = {}
    for entry in item.get("items", []):
        name = entry.get("name", "")
        text = entry.get("text", "")
        if isinstance(text, list):
            text = " | ".join(str(x) for x in text)
        meta[name] = str(text)

    link_url = item.get("link", {}).get("url", "")
    inst_type = HSK_INSTITUTION_TYPES.get(item.get("institutionTypeId"), str(item.get("institutionTypeId") or ""))

    return [
        str(item.get("id", "")),
        str(item.get("headline", "")),
        str(item.get("subline", "")),
        inst_type,
        meta.get("Degree", ""),
        item.get("_languages", ""),
        meta.get("Standard Period of Study", ""),
        meta.get("Location", ""),
        meta.get("Study Mode", ""),
        fix_link(link_url),
        item.get("_official_url", ""),
    ]


def _col_letter(col_idx_1based):
    """Convert 1-based column index to A1 column letter(s) (e.g., 1->A, 27->AA)."""
    result = ""
    while col_idx_1based > 0:
        col_idx_1based, rem = divmod(col_idx_1based - 1, 26)
        result = chr(65 + rem) + result
    return result


def write_to_sheets(columns, data_rows, spreadsheet_id, sheet_name, sa_path, overwrite=False, dry_run=False):
    creds = Credentials.from_service_account_file(sa_path, scopes=["https://www.googleapis.com/auth/spreadsheets"])
    svc = build("sheets", "v4", credentials=creds).spreadsheets()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    meta = svc.get(spreadsheetId=spreadsheet_id).execute()
    existing_sheets = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}

    if sheet_name not in existing_sheets:
        if dry_run:
            print(f"[dry-run] Tab '{sheet_name}' does not exist; would create it and write {len(data_rows)} programs.")
            return
        r = svc.batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"requests": [{"addSheet": {"properties": {"title": sheet_name}}}]}
        ).execute()
        for reply in r.get("replies", []):
            if "addSheet" in reply:
                p = reply["addSheet"]["properties"]
                existing_sheets[p["title"]] = p["sheetId"]
        sheet_empty = True
        existing_values = []
    else:
        existing_values = svc.values().get(
            spreadsheetId=spreadsheet_id,
            range=f"'{sheet_name}'!A1:ZZ"
        ).execute().get("values", [])
        sheet_empty = len(existing_values) == 0

    # Cross-tab deduplication across all field tabs (except Logs / Insights)
    cross_tab_ids = set()
    for tab_title in existing_sheets:
        if tab_title.strip().lower() in ("logs", "insights") or tab_title == sheet_name:
            continue
        tab_vals = svc.values().get(
            spreadsheetId=spreadsheet_id,
            range=f"'{tab_title}'!A1:A"
        ).execute().get("values", [])
        for r in tab_vals[1:]:
            if not r:
                continue
            val = str(r[0]).strip()
            if val.startswith("=== INSIGHTS"):
                break
            if val:
                cross_tab_ids.add(val)

    src_id_idx = columns.index("id") if "id" in columns else 0
    if cross_tab_ids:
        before_ct = len(data_rows)
        data_rows = [r for r in data_rows if not (len(r) > src_id_idx and str(r[src_id_idx]).strip() in cross_tab_ids)]
        ct_skipped = before_ct - len(data_rows)
        if ct_skipped:
            print(f"✓ Cross-tab dedup: skipped {ct_skipped} duplicate(s) already present in other tabs.")

    if overwrite or sheet_empty:
        full_columns = [
            "id", "courseName", "university", "institutionType", "degree", "languages", "duration", "location", "studyMode", "link",
            "status", "admissionScore", "fitScore", "overallScore", "scoreReasons",
            "officialUrl", "applicationPortal", "deadlines", "tuitionAndFee", "minGpa", "subjectPrereqs", "languageReqs",
            "testsAndInterview", "requiredDocs", "appFee", "specialNotes", "lastStep", "updatedAt", "admissionTerm",
            "tokens", "model", "evalTime",
        ]
        enriched_rows = []
        for idx, r in enumerate(data_rows, start=2):
            # r has 11 items: id..link (0..9), officialUrl (10)
            row_32 = (
                list(r[0:10])
                + ["PENDING", "", "", f'=IF(OR(ISBLANK(L{idx}),ISBLANK(M{idx})),"",L{idx}*M{idx})', ""]
                + [r[10] if len(r) > 10 else "", "", "", "", "", "", "", "", "", "", "", "0_FETCHED", now_iso, "", "", "", ""]
            )
            enriched_rows.append(row_32)

        if dry_run:
            print(f"[dry-run] Would write {len(enriched_rows)} programs (overwrite={overwrite}) into '{sheet_name}'.")
            return

        rows = [full_columns] + enriched_rows
        if not sheet_empty:
            svc.values().clear(spreadsheetId=spreadsheet_id, range=f"'{sheet_name}'!A1:ZZ").execute()
        svc.values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{sheet_name}'!A1",
            valueInputOption="USER_ENTERED",
            body={"values": rows}
        ).execute()
        print(f"✓ Written {len(enriched_rows)} programs (+ header) into tab '{sheet_name}' (32-col schema).")

        sheet_id = existing_sheets[sheet_name]
        n_rows = len(rows)
        def rgb(r, g, b):
            return {"red": r / 255.0, "green": g / 255.0, "blue": b / 255.0}

        format_reqs = [
            {"updateSheetProperties": {"properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}}, "fields": "gridProperties.frozenRowCount"}},
            {"repeatCell": {"range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 32}, "cell": {"userEnteredFormat": {"textFormat": {"bold": True}, "backgroundColor": rgb(232, 238, 245)}}, "fields": "userEnteredFormat(textFormat.bold,backgroundColor)"}},
            {"setBasicFilter": {"filter": {"range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": n_rows, "startColumnIndex": 0, "endColumnIndex": 32}}}},
            {"addConditionalFormatRule": {"rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": n_rows, "startColumnIndex": 10, "endColumnIndex": 11}], "booleanRule": {"condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": "DONE"}]}, "format": {"backgroundColor": rgb(217, 234, 211)}}}, "index": 0}},
            {"addConditionalFormatRule": {"rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": n_rows, "startColumnIndex": 10, "endColumnIndex": 11}], "booleanRule": {"condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": "IN_PROGRESS"}]}, "format": {"backgroundColor": rgb(207, 226, 243)}}}, "index": 1}},
            {"addConditionalFormatRule": {"rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": n_rows, "startColumnIndex": 10, "endColumnIndex": 11}], "booleanRule": {"condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": "PENDING"}]}, "format": {"backgroundColor": rgb(255, 242, 204)}}}, "index": 2}},
            {"addConditionalFormatRule": {"rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": n_rows, "startColumnIndex": 10, "endColumnIndex": 11}], "booleanRule": {"condition": {"type": "TEXT_CONTAINS", "values": [{"userEnteredValue": "ERROR"}]}, "format": {"backgroundColor": rgb(244, 204, 204)}}}, "index": 3}},
            {"addConditionalFormatRule": {"rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": n_rows, "startColumnIndex": 11, "endColumnIndex": 13}], "booleanRule": {"condition": {"type": "NUMBER_EQ", "values": [{"userEnteredValue": "0"}]}, "format": {"backgroundColor": rgb(244, 204, 204)}}}, "index": 4}},
            {"addConditionalFormatRule": {"rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": n_rows, "startColumnIndex": 11, "endColumnIndex": 13}], "booleanRule": {"condition": {"type": "NUMBER_BETWEEN", "values": [{"userEnteredValue": "1"}, {"userEnteredValue": "5"}]}, "format": {"backgroundColor": rgb(255, 242, 204)}}}, "index": 5}},
            {"addConditionalFormatRule": {"rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": n_rows, "startColumnIndex": 11, "endColumnIndex": 13}], "booleanRule": {"condition": {"type": "NUMBER_GREATER_THAN_EQ", "values": [{"userEnteredValue": "6"}]}, "format": {"backgroundColor": rgb(217, 234, 211)}}}, "index": 6}},
            {"addConditionalFormatRule": {"rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": n_rows, "startColumnIndex": 13, "endColumnIndex": 14}], "booleanRule": {"condition": {"type": "NUMBER_EQ", "values": [{"userEnteredValue": "0"}]}, "format": {"backgroundColor": rgb(244, 204, 204)}}}, "index": 7}},
            {"addConditionalFormatRule": {"rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": n_rows, "startColumnIndex": 13, "endColumnIndex": 14}], "booleanRule": {"condition": {"type": "NUMBER_GREATER_THAN_EQ", "values": [{"userEnteredValue": "40"}]}, "format": {"backgroundColor": rgb(217, 234, 211)}}}, "index": 8}},
            {"addConditionalFormatRule": {"rule": {"ranges": [{"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": n_rows, "startColumnIndex": 25, "endColumnIndex": 26}], "booleanRule": {"condition": {"type": "TEXT_CONTAINS", "values": [{"userEnteredValue": "EARLY EXIT"}]}, "format": {"backgroundColor": rgb(244, 204, 204)}}}, "index": 9}},
        ]
        svc.batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": format_reqs}).execute()
        return

    # Append-only mode: deduplicate by `id` and map fields by existing header name
    existing_headers = [str(h).strip() for h in existing_values[0]]
    header_idx = {h: i for i, h in enumerate(existing_headers) if h}
    id_col = header_idx.get("id", 0)

    existing_ids = set()
    for r in existing_values[1:]:
        if len(r) > id_col:
            val = str(r[id_col]).strip()
            if val.startswith("=== INSIGHTS"):
                break
            if val:
                existing_ids.add(val)

    src_id_idx = columns.index("id") if "id" in columns else 0
    new_aligned_rows = []
    skipped = 0

    for row in data_rows:
        pid = str(row[src_id_idx]).strip() if len(row) > src_id_idx else ""
        if pid and pid in existing_ids:
            skipped += 1
            continue
        if pid:
            existing_ids.add(pid)

        src_map = dict(zip(columns, row))
        if "status" in header_idx:
            src_map["status"] = "PENDING"
        if "lastStep" in header_idx:
            src_map["lastStep"] = "0_FETCHED"
        if "updatedAt" in header_idx:
            src_map["updatedAt"] = now_iso

        aligned = [""] * len(existing_headers)
        for col_name, idx in header_idx.items():
            if col_name in src_map:
                aligned[idx] = src_map[col_name]
        new_aligned_rows.append(aligned)

    if dry_run:
        print(f"[dry-run] Tab '{sheet_name}': {skipped} existing IDs skipped, {len(new_aligned_rows)} new programs would be appended.")
        return

    if not new_aligned_rows:
        print(f"✓ No new programs to append into '{sheet_name}' ({skipped} existing programs preserved).")
        return

    end_col = _col_letter(len(existing_headers))
    svc.values().append(
        spreadsheetId=spreadsheet_id,
        range=f"'{sheet_name}'!A:{end_col}",
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": new_aligned_rows}
    ).execute()
    print(f"✓ Appended {len(new_aligned_rows)} new programs into '{sheet_name}' ({skipped} existing programs preserved).")


def main():
    parser = argparse.ArgumentParser(description="DAAD All Degree Programmes Search -> Google Sheets")
    parser.add_argument("-q", "--keywords", "--query", nargs="*", default=[], help="Keywords to search (e.g. robotics)")

    parser.add_argument("--master", action="store_true", help="Filter for Master's degree")
    parser.add_argument("--bachelor", action="store_true", help="Filter for Bachelor's degree")

    parser.add_argument("--english", action="store_true", help="Filter for English-taught courses")
    parser.add_argument("--german", action="store_true", help="Filter for German-taught courses")

    parser.add_argument("--uas", "--hochschule", action="store_true", dest="uas", help="Filter for Universities of Applied Sciences")
    parser.add_argument("--uni", action="store_true", help="Filter for Universities")
    parser.add_argument("--include-teaching", action="store_true", help="Include Master of Education / Lehramt programmes (excluded by default)")
    parser.add_argument("--include-professional", action="store_true", help="Include continuing-education 'part time for professionals' programmes (excluded by default)")

    parser.add_argument("--spreadsheet-id", default=DEFAULT_SPREADSHEET_ID, help="Google Spreadsheet ID")
    parser.add_argument("--sheet-name", default="Results", help="Tab name in Google Sheet (default: Results)")
    parser.add_argument("--sa-path", default=DEFAULT_SA_PATH, help="Service Account JSON path")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite target tab instead of appending only new IDs")
    parser.add_argument("--dry-run", action="store_true", help="Preview how many new programs would be added without editing the sheet")

    args = parser.parse_args()

    columns, data_rows = fetch_hsk_programmes(args)
    write_to_sheets(
        columns,
        data_rows,
        args.spreadsheet_id,
        args.sheet_name,
        args.sa_path,
        overwrite=args.overwrite,
        dry_run=args.dry_run,
    )

    print(f"\n🎉 Done! View your results here:")
    print(f"👉 https://docs.google.com/spreadsheets/d/{args.spreadsheet_id}")


if __name__ == "__main__":
    main()
