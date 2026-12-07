---
name: daad-evaluate
description: Deeply inspect German university study programmes from a field's Google Sheet (following DAAD and nested university links/PDFs), maintain resumable checkpoints and logs on Google Drive/Sheets, collect structured applicant profile & preferences without guessing defaults, and assign calibrated 0-10 admission, fit, and 0-100 overall scores with detailed justifications.
---

# DAAD Programme Deep Evaluator & Scorer

This skill turns a Stage-0 DAAD programme list (`daad-search`) into a fully researched, checkpointed, and scored shortlist—keeping **100% of applicant documents, profiles, sheets, and logs on Google Drive** (only code and skills remain local).

## Core Architecture & Storage Rules

1. **Drive-Only Data Rule:** Never store applicant documents, profiles, or permanent run logs on local disk. If a binary file (`.pdf` or `.docx`) from Drive or a university scanned PDF must be downloaded to `/tmp` temporarily to extract its text, delete the temporary copy immediately after reading.
2. **Profile-Driven Rules (Never Hardcode Applicant Preferences):** Never hardcode specific applicant constraints (such as `€0` tuition, no-GRE, no-interview, no-German-certificate, or Winter-only) inside the workflow logic. Always read the active applicant's exact constraints, preferences, and credentials dynamically from `Applicant Profile` (`hardDealbreakers`, `tuitionConstraint`, `conditionalAdmissionPreference`, `targetIntake`, `greScore`, `germanLevel`, etc.) and evaluate strictly against *that* applicant's profile.
3. **Drive Layout (Auto-Discovered under root Drive folder):**
   - `Shared Docs/`: Common documents across all fields (`Applicant Profile` Google Sheet, `CV` Google Doc, Bachelor/Master Transcripts, TOEFL/IELTS, etc.).
   - `SOP's/`: Field-specific `SOP` Google Docs (e.g., `Robotics`).
   - **`Applications`** (Single Master Google Spreadsheet in root):
     - **One tab per field/keyword** (e.g., `Robotics`, `Mechatronics`, `Automation`) with the exact **32-column schema (`A:AF`)**: *DAAD Base* `id..link`, *Status & Scores* `status, admissionScore, fitScore, overallScore, scoreReasons`, *Extracted Details* `officialUrl..specialNotes`, *Checkpoints* `lastStep, updatedAt, admissionTerm`, *Telemetry* `tokens` (In/Out in millions, e.g. `In: 0.420M | Out: 0.0120M`), `model`, `evalTime` (evaluation duration in seconds, e.g. `14.2s`).
     - **Bottom-of-Tab `Insights`:** Instead of separate `Insights` tabs, append the compact zero-overlap `=== INSIGHTS (<Field>) ===` synthesis block directly below that field's table (leaving 1–2 blank rows after the last programme row).
     - **One Unified `Logs` Tab:** `id`, `field`, `status`, `lastStep`, `visitedUrls`, `rawExtractsJson`, `pendingQuestions`, `errorDetail`, `updatedAt`.
     - **Cross-Tab Deduplication:** Programmes already present in another field tab of `Applications` are excluded by `daad_search.py` and never duplicated.

> **Service Account Note:** Google Service Accounts cannot create brand-new files inside a personal Google Drive (`storageQuotaExceeded`). If `Applicant Profile` does not exist inside `Shared Docs/` yet, ask the user to create an empty Google Sheet named `Applicant Profile` inside `Shared Docs/`, then populate and update it via `google-sheets` tools.

> **Sheet Write Reliability Rule:** Always write to Google Sheets with `google-sheets:update_cells` in clean, bounded chunks (never call `batch_update_cells`, and never combine large multi-row `update_cells` writes with `invoke_subagent` calls in the same turn).

---

## Execution Workflow

### Step 1: Discover Drive Structure & Report Status
1. Call `google-drive:list_files` on the root Drive folder to locate `Shared Docs/`, `SOP's/`, and the master `Applications` spreadsheet.
2. Ask the user which field tab (`<Field>`) in `Applications` to evaluate (or whether to run Stage 0 `daad-search` first to create/append newly discovered cross-tab-deduplicated programmes).
3. Inspect the target `<Field>` tab (`google-sheets:get_sheet_data`):
   - Ensure `<Field>` has all required 32 headers (`A:AF`, including `overallScore` formula `=IF(OR(ISBLANK(L<r>),ISBLANK(M<r>)),"",L<r>*M<r>)` and `tokens`, `model`, `evalTime`) without disturbing existing rows/columns.
   - Ensure `<Field>` has a `Basic Filter` across the table and **soft pastel Conditional Formatting** (`batch_update`) for `status` (`DONE` green, `IN_PROGRESS` blue, `PENDING` yellow, `ERROR`/`NEEDS_USER_INPUT` red), score columns (`0` pastel red, mid pastel yellow, high pastel green), and red-flag cells (`EARLY EXIT`/`HARD FAIL`/`DEALBREAKER`/paid non-EU tuition in soft red/peach).
   - Ensure the unified `Logs` tab exists, creating it if absent.
4. Summarize current counts in `<Field>`: `DONE`, `PENDING`, `PARTIAL`, `NEEDS_USER_INPUT`, `ERROR`, and `IN_PROGRESS`.

### Step 2: Applicant Profile Onboarding & Document Reading (Zero Guessing)
1. Read `Applicant Profile` in `Shared Docs/` (if already populated, only check if any Drive documents were modified more recently).
2. Read raw documents from `Shared Docs/` (Transcripts, Language reports, etc.) and `<Field>/` (`CV` and `SOP` Google Docs directly—do **not** duplicate or summarize CV/SOP into extra tabs).
3. Auto-populate verified facts into `Applicant Profile`, including:
   - Bavarian-formula German grade conversions (using each degree's exact $N_{\max}$ and $N_{\min}$ passing mark),
   - `bscCourseList` (compact course-by-course credits, grades, and German equivalents so workers can check single-subject grade/module rules without re-reading files or asking the user),
   - `hardDealbreakers` (concise summary reflecting *this* applicant's actual constraints from onboarding—never assumed defaults).
4. If required profile facts or preferences are missing, ask the user in one concise batch and save answers to `Applicant Profile`.

### Step 3: Ask Batch Size, Concurrency & Worker Model
Ask the user:
1. **How many programmes to process?** (All remaining `PENDING` / `PARTIAL` / `NEEDS_USER_INPUT`, a specific count `N`, or retry `ERROR` rows).
2. **Max concurrent workers?** (e.g., `5` or `10`).
3. **Which worker model/backend to use?**
   - `deepseek-chat` (external via `deepseek_worker.py` + `DEEPSEEK_API_KEY` in `.env` — very low cost, does not consume Antigravity quota, supports `--live-sheet`)
   - `flash` (Antigravity `invoke_subagent` `Model: "flash"` — strong extraction, subject to 5h quota)
   - `flash_lite` (Antigravity `invoke_subagent` `Model: "flash_lite"` — lightweight Gate-1 screening)
   *(Tip: You can also combine them, e.g., `deepseek-chat` or `flash_lite` for Gate-1 screening, then `flash` or `coordinator` for complex `PASS_TO_DEEP` / ambiguous PDFs.)*

## Accuracy-First Principle

- **Accuracy and completeness of admission verification always take top priority over token savings.** Token optimization must only eliminate *redundant boilerplate* (raw HTML nav/footers, library-checking turns, duplicate messages, and scraping unrelated enrollment forms after an unbridgeable dealbreaker is legally confirmed). Never skip verifying official university sources or exception/waiver clauses just to save tokens.

### Step 4: Phase 1 — State/Uni Cache & Two-Gate Official-Site Extraction
1. Build a queue of selected `id`s (strictly skipping `DONE` rows unless the user explicitly asks to re-check them).
2. **Build In-Memory State/University Fact Cache (Zero Extra Tokens):** Scan already-`DONE` rows in `Results` (and `Logs`) for verified university-wide or state-wide facts (e.g., Baden-Württemberg non-EU €1,500/semester tuition, a specific university's verified portal/tuition/fee policy). Pass these cached facts to workers as *leads to confirm on the programme's official page* (never blindly reject from stale DAAD text alone—always confirm on the official university page, because DAAD can be inaccurate, e.g., listing `"Cost-covering tuition fees"` on a €0 public programme or missing a discontinued notice).
3. For any `PARTIAL` row, pass its existing `Logs` checkpoint (`visitedUrls`, `rawExtractsJson`, `lastStep`) so the worker resumes instead of restarting.
4. Mark queued items `IN_PROGRESS` in `Results` and `Logs`.
5. **Configurable Worker Dispatch (External or Native Subagent):**
   - **If `deepseek-chat` is selected** (when `DEEPSEEK_API_KEY` is configured in `/root/AGY/.env`): run `python3 /root/AGY/deepseek_worker.py --tab <Field> --rows <start>-<end> --only-pending --mode <gate1|extract> --workers <N> --live-sheet` to offload Gate-1 screening or full extraction at minimal cost and zero Antigravity quota usage (updating `IN_PROGRESS` -> `DONE`/`EXTRACTED` in real time). Rows confirmed as `2_EARLY_EXIT` with official university citations are saved directly (`model = "external (deepseek-chat)"`, `tokens` & `evalTime` from JSON output); rows returning `PASS_TO_DEEP` or ambiguous PDFs are escalated to `flash` or `coordinator`.
   - **If `flash` or `flash_lite` is selected (`invoke_subagent`):** Use `TypeName: "self"` and the chosen `Model: "flash"` or `Model: "flash_lite"` (never `"research"`, because `"research"` has no network access; escalate complex regulations to the primary model).
   - Assign **1 `id` per subagent** (or **batch 2–3 rows from the same university** into one worker when sharing portal/fee/statute lookups) with: the row's DAAD info (`link`, `officialUrl`, `admissionTerm`, `tuitionFees`), any relevant State/Uni cached facts, any prior `Logs` checkpoint, and a compact read-only summary of *this* applicant's `Applicant Profile` (including `hardDealbreakers`, `conditionalAdmissionPreference`, and `bscCourseList`).
6. **Worker Subagent Instructions (Two-Gate + Verified Early Exit):**
   - **Fetcher Tool:** Use `python3 /root/AGY/fetch_clean.py --admissions-only --links <url1> [<url2> ...]` via `run_command` for HTML pages (keeps ~5,000 chars of admission/fee/deadline/language lines + top 12 links and uses `/tmp/fc_cache` 6h HTTP cache; drop `--admissions-only` only when full curriculum text is needed). For PDFs, `pypdf` extracts in-memory (if `OMITTED_PAGES` appears on a large PDF, re-run with `--pdf-query`; only if `PDF_SAVED: /tmp/fc_*.pdf` appears for scanned PDFs, read with `read_file` and `rm -f` immediately after).
   - **ZERO-TRUST DAAD RULE (CRITICAL):** Treat DAAD fields (`tuitionFees`, `admissionTerm`, `minGpa`, `deadlines`, `languageReqs`, active status) **strictly as unverified discovery leads—never as ground truth**. Never reject, early-exit, or skip a programme from DAAD text alone. Always fetch and verify directly on the official university programme page, fee schedule, and latest `SPO`/`Zulassungsordnung` **plus any newer `Änderungssatzung` (amendment statutes)** (if `officialUrl` from DAAD is missing, 404, or generic, locate the true official programme page on the university domain via `fetch_clean.py` or `search_web`).
   - **Gate 1 — Official-Source Dealbreaker Check (Verify Exceptions First!):** Always open the official university programme page (and relevant fee/admission/regulation page) to check dealbreakers against *this* applicant's `Applicant Profile`—paying special attention to `weiterbildend` / executive / `part time degree programmes for professionals` (which frequently charge paid tuition & require post-degree work experience), state-level non-EU tuition (e.g., Baden-Württemberg `€1,500/sem`, Bavaria/TUM non-EU fees), and joint-degree cooperative rules:
     1) Is the programme still active and open for the applicant's `targetIntake`?
     2) Tuition / mandatory non-EU service fee (and any official exemptions/scholarships) vs the applicant's `tuitionConstraint`?
     3) Mandatory `GRE`, entrance exam, or interview (including any GPA/profile waiver clauses!) vs the applicant's profile?
     4) Language certificates (including whether proof is due at application vs enrollment vs end of studies) vs the applicant's `englishTest` and `germanLevel`?
     5) Hard GPA cutoff (including any individual-case / top-X% / committee discretion clauses!) or hard subject-ECTS deficit?
   - **CONDITIONAL ADMISSION (`Auflagen`) PROTECTION RULE (CRITICAL):** If the applicant's profile accepts conditional bridge courses (`conditionalAdmissionPreference = Accepts`), **DO NOT early-exit or reject on subject/CS prerequisite deficits if the university allows conditional admission (`Auflagen`) / pre-master bridge courses to make up missing credits!** Only treat subject ECTS as a Gate-1 disqualifier if the official regulation explicitly **forbids** `Auflagen` (or caps `Auflagen` strictly below the applicant's deficit, leaving an unbridgeable gap).
   - **VERIFIED EARLY EXIT RULE:** Only trigger `lastStep = "2_EARLY_EXIT"` **after** confirming on the official university source that (a) the dealbreaker truly applies to this programme and (b) no waiver/exemption/`Auflagen`/individual-exception clause rescues it. Once verified unbridgeable, **STOP immediately**—do NOT fetch secondary `deadlines`, `Semesterbeitrag`, `requiredDocs`, or enrollment pages; set `requiredDocs` / `applicationPortal` / `appFee` to `"SKIPPED (disqualified)"`, cite exact official evidence in `specialNotes`, and return immediately.
   - **Gate 2 — Deep Extraction (If Gate 1 passes or is borderline/exception-dependent):** Follow nested links (Admissions/Requirements, Deadlines for applicant's residency & intake, Fees, `Zulassungsordnung` PDF) until `requiredDocs`, `applicationPortal`, `appFee`, and exact `subjectPrereqs` (including exact `Auflagen` cap/rules) are verified (`lastStep = "3_REQS_EXTRACTED"`).
   - **STRICT NO-GUESSING RULE:** Only set `status = "NEEDS_USER_INPUT"` if an admission/fit check genuinely depends on an applicant fact NOT in `Applicant Profile` / `bscCourseList` / `hardDealbreakers`.
   - **Output Rule:** Return **ONLY** a single compact valid JSON object in your final response (no markdown essays or extra prose, to minimize output tokens; do **not** call `send_message`, and **never** write to Google Sheets or Drive). Include an optional `insights` array (0–2 concise `{type, detail}` items, zero extra fetches) **only** for non-redundant signals not already clear from a single `Results` row: `DAAD_MISMATCH` (where DAAD contradicted the official university site) or `DOC_LEVERAGE` (whether M.Sc./CV/SOP/Work Exp actually helped or was legally ignored).
7. **Single-Writer Coordinator Loop:**
   - As each subagent finishes (reactive wakeup), immediately launch the next queued `id` so up to `max_concurrency` workers remain active.
   - Write the worker's extracted fields, status (`EXTRACTED`, `NEEDS_USER_INPUT`, `PARTIAL`, or `ERROR`), and telemetry (`tokens` in millions `In: X.XXXM | Out: Y.YYYYM`, `model`, and `evalTime` in seconds retrieved via `python3 /root/AGY/token_stats.py <subagent_conv_id>` or `deepseek_worker.py`) into `<Field>` (`AD:AF`) and `Logs` matched strictly by `id` via `update_cells`, and retain `insights` signals for the bottom-of-tab `Insights` block.

### Step 5: Resolve Missing User Inputs (If Any)
If any processed programmes returned `NEEDS_USER_INPUT`:
1. Deduplicate and group all `pendingQuestions` across those programmes.
2. Present them clearly to the user and wait for answers.
3. Save the user's answers into `Applicant Profile` on Drive (so future programmes never ask the same questions again) and clear `pendingQuestions` in `Logs`.

### Step 6: Phase 2 — Calibrated Scoring (`4_SCORED`)
Score all `EXTRACTED` (including `2_PREFILTERED` and newly unblocked `NEEDS_USER_INPUT`) programmes using a unified rubric against `Applicant Profile`, transcripts, and the field's full `CV` & `SOP` (staying on the primary model for committee-level judgment).

**Admissions Committee Perspective (Critical Calibration Rule):**
- Be **strictly realistic—neither optimistic nor pessimistic**.
- Put yourself directly in the shoes of an **admissions committee reviewer at that specific German university and department** (`TU`/`Uni` vs `FH/UAS`, selective NC programme vs open admission).
- Evaluate the applicant's exact degree background (noting German Master's admissions primarily assess the qualifying Bachelor's degree unless explicitly stated otherwise), course-by-course credits/ECTS match (explicitly accounting for whether `Auflagen` bridge courses are permitted), German-converted grade (Bavarian formula), language certificates, and CV/SOP alignment against that programme's actual `Zulassungsordnung` and selectivity.

- **`admissionScore` (0–10):**
  - `0`: Missing a hard mandatory prerequisite (e.g., strict GPA cutoff missed, mandatory GRE/German cert missing, missing mandatory subject ECTS with no `Auflagen` / unbridgeable deficit, or programme discontinued/ineligible for target intake).
  - `1–4`: Weak / risky (borderline GPA vs NC or discretionary exception needed, notable ECTS gap needing `Auflagen`, heavy competition).
  - `5–7`: Realistic / competitive (meets hard requirements or bridgeable via allowed `Auflagen`, plausible committee approval).
  - `8–10`: Strong / very high chance (clearly exceeds GPA & subject requirements, strong profile alignment).
- **`fitScore` (0–10):**
  - Alignment with *this* applicant's goals, hard constraints in `Applicant Profile`, curriculum/subfield relevance, and language. Violating an active hard constraint in `Applicant Profile` drops `fitScore` to `0–1`.
- **`overallScore` (0–100):**
  - Multiplicative combined score (`admissionScore * fitScore`, e.g., as a live sheet formula `=IF(OR(ISBLANK(L2),ISBLANK(M2)),"",L2*M2)`) so any `0` admission or `0` fit constraint violation automatically drops `overallScore` to `0`.
- **`scoreReasons`:**
  - Concise, evidence-backed justification citing exact program thresholds/requirements vs. user credentials and preferences.

Write `admissionScore`, `fitScore`, `overallScore` (formula if not already set), `scoreReasons`, `status = DONE`, `lastStep = 4_SCORED` (or **preserve `lastStep = 2_EARLY_EXIT`** on Gate-1 early-exit rows so `2_EARLY_EXIT` remains filterable!), and `updatedAt` to `Results` and `Logs` matched by `id` via `update_cells`.
- Because extraction (`rawExtractsJson` in `Logs`) is decoupled from scoring, if `Applicant Profile` changes later, re-run Step 6 alone to re-score the entire sheet without re-scraping university websites.

### Step 7: Bottom-of-Tab `Insights` Synthesis (Zero-Overlap Executive View)
After scoring completes for a `<Field>` tab (or a major batch), run a single lightweight Meta-Analyzer pass reading **only** `<Field>!A:O` (plus worker `DAAD_MISMATCH` / `DOC_LEVERAGE` signals, never re-scraping web pages) and write one compact, zero-duplication **`=== INSIGHTS (<Field>) ===`** block directly below the `<Field>` table (leaving 1–2 blank rows after the last programme row: `Category | Item / Metric | Finding / Implication | Actionable Takeaway`):
1. **Macro Bottlenecks & Strategic Pivot:** Exact Pareto counts/% of disqualifiers across the field, why this keyword/field succeeds or fails, recommended next search keywords, and single-constraint "What-If" unlocks.
2. **Document ROI Audit:** Cross-programme reality check on which applicant assets (`B.Sc.`, `M.Sc.`, `CV`, `SOP`, `Work Exp`, `Projects`) actually mattered vs were legally ignored under `Erststudium` rules.
3. **Verified DAAD Mismatches:** Compact list of genuine discrepancies where DAAD contradicted official university regulations/sites (never duplicate `<Field>` `scoreReasons` or `specialNotes` row-by-row).
4. **Token Usage Summary (Millions):** Exact totals in millions (`In: X.XXXM | Out: Y.YYYYM`) computed via `python3 /root/AGY/token_stats.py` (and `deepseek_worker.py` JSON telemetry when used), broken down by: (a) **Workers total** (`flash` / `flash_lite` / `external (deepseek-chat)`) across all evaluated rows in this `<Field>` batch, and (b) **Coordinator (stronger model) scoring + insights total** (including coordinator model name).
