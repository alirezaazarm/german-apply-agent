# German Apply Agent

Automated pipeline for discovering, auditing, and scoring German university study programmes (DAAD / Hochschulkompass + official university websites, *Prüfungsordnungen*, *Zulassungsordnungen*, and *Gebührensatzungen*) with Google Sheets & Google Drive integration.

## Repository Structure

```text
.
├── daad_search.py              # Search DAAD API & populate/update the Applications Google Sheet (32-col A:AF schema)
├── fetch_clean.py              # Lightweight HTML & in-memory PDF (pypdf) extractor (--admissions-only + /tmp/fc_cache)
├── deepseek_worker.py          # External DeepSeek worker for low-cost Gate-1 screening & extraction (reads .env)
├── token_stats.py              # Parse Antigravity transcript logs for per-programme & coordinator token telemetry (M tokens)
├── gdrive_mcp.py               # FastMCP server for Google Drive (Docs, PDFs, Sheets, file upload/download)
├── requirements.txt            # Python dependencies
└── skills/
    ├── daad-search/
    │   └── SKILL.md            # Skill instructions for DAAD programme search & sheet setup
    └── daad-evaluate/
        └── SKILL.md            # Skill instructions for zero-trust evaluation, external/subagent routing & token tracking
```

## Setup

1. Install Python dependencies:
   ```bash
   pip install -r requirements.txt
   # On Debian/Ubuntu PEP 668 environments:
   # pip install --break-system-packages -r requirements.txt
   ```
2. Place your Google Service Account JSON key at `/root/AGY/gsheets-sa.json` (gitignored; never commit credentials).
3. Optional (for external DeepSeek Gate-1 screening): add `DEEPSEEK_API_KEY=...` to `/root/AGY/.env` (gitignored).
4. Share your target Google Sheet / Drive folder with the service account email.

## Key Scripts

### 1. `daad_search.py`
Searches the DAAD All Degree Programmes API and writes deduplicated results to a tab in the `Applications` Google Sheet using the 31-column (`A:AE`) schema with live `overallScore` formulas, filters, and conditional formatting.
- Excludes `"part time degree programmes for professionals"` (*weiterbildende* / paid executive tracks) by default; pass `--include-professional` to include them.
- Supports `--master`, `--bachelor`, `--english`, `--german`, `--no-tuition`, `--winter`, `--summer`, `--university`, `--uas`, `--limit`, `--dry-run`, etc.

Example:
```bash
python3 daad_search.py "energy" --master --english --no-tuition --winter --tab "Energy"
```

### 2. `fetch_clean.py`
Extracts clean main-body text, relevant admission/regulation links, DAAD fee/detail blocks, and keyword-filtered text from large German *Prüfungsordnung* / *Zulassungsordnung* PDFs. Supports `--admissions-only` (~5,000 chars of admission/fee/deadline/language lines + top 12 links) and a 6-hour `/tmp/fc_cache` HTTP cache (`--no-cache` to bypass):
```bash
python3 fetch_clean.py "https://example.edu/admission" --admissions-only --links
```

### 3. `deepseek_worker.py`
Offloads Gate-1 dealbreaker screening (or full extraction) to DeepSeek (`deepseek-chat` via `DEEPSEEK_API_KEY` in `.env`) using `fetch_clean.py` function calling with concurrent threads (`--workers 10`) and outputs compact JSON + exact token & `evalTime` telemetry:
```bash
python3 deepseek_worker.py --tab Energy --rows 57-66 --only-pending --mode extract --workers 10
```

### 4. `token_stats.py`
Computes exact input/output token usage (in millions), human-readable model labels (`flash (gemini-4-hydrogen-tiered-high)`, `coordinator (gemini-4-hydrogen-medium)`), and `evalTime` duration from Antigravity conversation transcripts for columns `AD:AF` and sheet `INSIGHTS`:
```bash
python3 token_stats.py <conversation_id> [--start-step N --end-step M] --json
```

### 5. `gdrive_mcp.py`
MCP server exposing Google Drive operations (`list_files`, `search_files`, `read_document`, `download_file`, `upload_file`, `create_google_doc`, `create_folder`).

## Skills
- `skills/daad-search/SKILL.md`: End-to-end DAAD search workflow and filter caveats (including bilingual DAAD listings and 32-col `A:AF` schema).
- `skills/daad-evaluate/SKILL.md`: Zero-trust multi-agent evaluation workflow with configurable worker model (`deepseek-chat` external, `flash`, or `flash_lite`), real-time `--live-sheet` status updates, `Logs` & `INSIGHTS` updates, 0–10 × 0–10 = 0–100 scoring, and per-row `tokens`/`model`/`evalTime` telemetry.
