---
name: daad-search
description: Search and extract study programmes across all German universities from DAAD (All Degree Programmes / Hochschulkompass API) and automatically populate Google Sheets. Supports keywords and boolean filters (Master, Bachelor, English, German, University, UAS/Hochschule, No tuition fee, Winter/Summer semester).
---

# DAAD Programme Search & Google Sheets Exporter

This skill allows agents to search, filter, and export German university study programmes from the official DAAD All Degree Programmes database into a Google Spreadsheet in Google Drive.

## When to Use

Use this skill when:
- The user wants to search for study programs in Germany across **all** universities and programmes (German-taught, English-taught, national, and international).
- The user asks to filter DAAD courses by keywords (e.g., Robotics, AI, Mechatronics, Data Science).
- The user requests filtering by degree (Master, Bachelor), language (English, German), or institution type (University, Hochschule / UAS). Do **not** filter on DAAD tuition or intake semester—those DAAD fields are unreliable and must be verified directly on official university pages during `daad-evaluate`.
- The user wants the resulting programs exported to an existing or new Google Spreadsheet.

## Core Script Location

- **Script Path:** `/root/AGY/daad_search.py`
- **Default Spreadsheet ID:** `1gugFJeO5c1PEVdQYNR6OwFVNujtJkWS1i0szMvwnPDY`
- **Default Service Account Path:** `/root/AGY/gsheets-sa.json`

## Data Source & Master Spreadsheet (`Applications`)

- **API Endpoint:** `https://api.daad.de/api/ajax/hsk/list/en` (All Degree Programmes / Hochschulkompass API with automatic pagination).
- **Columns exported:** `id`, `courseName`, `university`, `institutionType`, `degree`, `languages`, `duration`, `location`, `studyMode`, `link`, `officialUrl` (initializing the full **32-column `Applications` schema `A:AF`** including `status`, `admissionScore`, `fitScore`, `overallScore` formula, `scoreReasons`, `lastStep`, `updatedAt`, `admissionTerm`, `tokens`, `model`, `evalTime` + Basic Filter + pastel Conditional Formatting when creating/overwriting a tab). Unreliable DAAD `tuitionFees` and `admissionTerm` fields are intentionally omitted so `daad-evaluate` verifies them directly from official university sites.
- Master of Education / `Lehramt` teaching programmes are automatically excluded unless `--include-teaching` is passed.
- Continuing-education `part time degree programmes for professionals` (which almost universally charge €14k–€36k tuition and require post-degree work experience) are automatically excluded unless `--include-professional` is passed.
- **Note on `--english`:** DAAD's English filter (`hec-teachingLanguage=2`) still returns bilingual programmes (`English` + `German` or German-language tracks) that may require German A1–DSH2; `daad-evaluate` must always verify language requirements on official university pages.

## Stage 0 Behavior (Cross-Tab Deduplicated Append-Only)

By default, `daad_search.py` targets the unified **`Applications`** spreadsheet (`1gugFJeO5c1PEVdQYNR6OwFVNujtJkWS1i0szMvwnPDY`) with **one tab per field/keyword** (via `--sheet-name <Field>`, e.g. `Robotics`, `Mechatronics`, `Automation`):
- **Cross-Tab Deduplication:** Scans all existing field tabs (ignoring `Logs`/`Insights`) and **skips any programme `id` already present in any other tab**, preventing duplicate evaluations across related keywords.
- Within the target tab, skips any existing `id`—never overwriting enriched columns, scores, statuses, or `Logs`.
- Appends only newly discovered unique programmes, initializing `status = PENDING` and `lastStep = 0_FETCHED` (if those columns exist).

## Command-Line Usage

```bash
python3 /root/AGY/daad_search.py [OPTIONS]
```

### Supported Flags

| Flag | Type | Description |
| :--- | :--- | :--- |
| `-q`, `--keywords`, `--query` | String(s) | Keywords to search (e.g. `-q robotics`, `-q "data science"`) |
| `--master` | Boolean | Filter for Master's degree |
| `--bachelor` | Boolean | Filter for Bachelor's degree |
| `--english` | Boolean | Filter for English-taught courses |
| `--german` | Boolean | Filter for German-taught courses |
| `--uas`, `--hochschule` | Boolean | Filter for Universities of Applied Sciences / Fachhochschule |
| `--uni` | Boolean | Filter for traditional Universities |
| `--include-teaching` | Boolean | Include Master of Education / Lehramt teaching degrees (excluded by default) |
| `--include-professional` | Boolean | Include continuing-education `part time for professionals` degrees (excluded by default) |
| `--spreadsheet-id` | String | Target Google Spreadsheet ID (defaults to active user sheet) |
| `--sheet-name` | String | Target tab name (default: `Results`) |
| `--dry-run` | Boolean | Preview how many existing IDs would be skipped vs. new rows appended |
| `--overwrite` | Boolean | Clear and overwrite the target tab (never deletes other tabs) |

## Examples

### 1. All Master's in Energy across all German universities (English, into `Energy` tab of `Applications`)
```bash
python3 /root/AGY/daad_search.py -q energy --master --english --sheet-name Energy
```

### 2. All Master's in Robotics (both English and German, all universities)
```bash
python3 /root/AGY/daad_search.py -q robotics --master --sheet-name Robotics
```

### 3. Bachelor's in Mechatronics at Universities of Applied Sciences (Dry Run)
```bash
python3 /root/AGY/daad_search.py -q mechatronics --bachelor --uas --sheet-name Mechatronics --dry-run
```

### 4. Custom Spreadsheet Target
```bash
python3 /root/AGY/daad_search.py -q mechatronics --master --spreadsheet-id "<SPREADSHEET_ID>" --sheet-name Mechatronics
```
