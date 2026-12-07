#!/usr/bin/env python3
"""
External DeepSeek worker for DAAD Zero-Trust Gate-1 screening and extraction.

Uses DEEPSEEK_API_KEY from /root/AGY/.env and fetch_clean.fetch_url_clean()
to offload high-volume Gate-1 dealbreaker checks (and optional full extraction)
from Antigravity's quota to DeepSeek (`deepseek-chat`).

Usage examples:
  # Single programme Gate-1 / full extract (prints compact JSON + token telemetry):
  python3 /root/AGY/deepseek_worker.py \
    --id w12345 --course "Energy Systems" --university "TU Example" \
    --daad-url "https://www.daad.de/..." --mode gate1

  # Batch-screen PENDING rows in Applications/<Field> (prints JSON list):
  python3 /root/AGY/deepseek_worker.py --tab Energy --rows 57-61 --mode gate1
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from fetch_clean import fetch_url_clean

ENV_PATH = Path("/root/AGY/.env")
DEFAULT_SA_PATH = "/root/AGY/gsheets-sa.json"
DEFAULT_SPREADSHEET_ID = "1gugFJeO5c1PEVdQYNR6OwFVNujtJkWS1i0szMvwnPDY"
DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"

DEFAULT_PROFILE_SUMMARY = (
    "Iranian (non-EU) applying from Iran for Winter 2027/28. "
    "B.Sc. Mechanical Engineering (Shahrekord Univ, 09/2014-09/2018): 141/148 credits, 14.16/20 (2.75 Bavarian at Nmin=10; 3.19 at uni-assist Iran Nmin=12). "
    "M.Sc. Mechanical Engineering - Applied Design (IUT, 09/2018-11/2021): 32/36 credits, 14.53/20 (3.05 Bavarian). "
    "English: TOEFL iBT 100/120 (5.0/6 C1). German: max A2, NO official German certificate. "
    "Work: 2 yrs Mechanical Design Engineer + AI projects. "
    "Hard Dealbreakers: €0 tuition only (semester contributions & uni-assist fees OK); NO GRE/GMAT; "
    "NO mandatory interview or entrance exam; NO German cert; accepts Auflagen; Konkoor obtainable."
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": (
                "Fetch a DAAD, university HTML page, or PDF (in-memory pypdf) cleanly. "
                "Use admissions_only=true for HTML pages unless you need full curriculum details."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Exact HTTP/HTTPS URL to fetch"},
                    "admissions_only": {
                        "type": "boolean",
                        "description": "True to filter HTML to admission/fee/deadline/language lines (~5000 chars)",
                    },
                    "pdf_query": {
                        "type": "string",
                        "description": "Optional comma-separated keywords for filtering large PDFs",
                    },
                },
                "required": ["url"],
            },
        },
    }
]


def load_deepseek_key() -> str:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH)
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY not found in /root/AGY/.env or environment.")
    return key


def _call_deepseek(
    api_key: str,
    messages: list[dict[str, Any]],
    model: str = "deepseek-chat",
    tools: list[dict[str, Any]] | None = None,
    json_mode: bool = False,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.1,
    }
    if tools:
        payload["tools"] = tools
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    resp = requests.post(DEEPSEEK_API_URL, headers=headers, json=payload, timeout=(10, 45))
    resp.raise_for_status()
    return resp.json()


def run_programme(
    api_key: str,
    prog_id: str,
    course_name: str,
    university: str,
    daad_url: str,
    mode: str = "gate1",
    model: str = "deepseek-chat",
    profile_summary: str = DEFAULT_PROFILE_SUMMARY,
) -> dict[str, Any]:
    """Run Zero-Trust Gate-1 or full extraction for one programme using DeepSeek."""
    t_start = time.monotonic()
    max_turns = 5 if mode == "gate1" else 7
    max_prog_seconds = 55.0 if mode == "gate1" else 75.0

    system_prompt = (
        "You are a strict Zero-Trust German University Admissions Auditor. "
        "NEVER trust DAAD fields (tuition, language, deadlines, GPA) as ground truth—always verify on the official university website and/or Prüfungsordnung/Zulassungsordnung/Gebührensatzung PDFs using fetch_url.\n"
        "RULES:\n"
        "1. Check Gate 1 first: (a) active & open for targetIntake; (b) €0 tuition vs paid/weiterbildend/BW €1,500/TUM fees; "
        "(c) no mandatory GRE/GMAT/exam/interview (check waivers!); (d) no German cert required; (e) GPA cutoff vs applicant (check exceptions!) and subject match (DO NOT early-exit on subject gaps if Auflagen/bridge courses are allowed).\n"
        "2. VERIFIED EARLY EXIT: If an unbridgeable Gate-1 dealbreaker is officially confirmed with zero waiver/Auflagen rescue, STOP fetching immediately! Do NOT fetch enrollment/semester-fee/docs pages.\n"
        "3. In 'gate1' mode: if Gate 1 passes (no dealbreaker found), return verdict='PASS_TO_DEEP' with the officialUrl and regulation links so a deeper worker completes Gate 2; if blocked, return verdict='2_EARLY_EXIT' with complete P..Z+AC fields (setting applicationPortal/requiredDocs/appFee to 'SKIPPED (disqualified)').\n"
        "4. In 'extract' mode: complete Gate 2 as well if Gate 1 passes, returning verdict='3_REQS_EXTRACTED' or '2_EARLY_EXIT'.\n"
        "5. Output ONLY a single valid JSON object with keys: "
        "id, verdict ('2_EARLY_EXIT' | 'PASS_TO_DEEP' | '3_REQS_EXTRACTED'), earlyExitReason, "
        "officialUrl, applicationPortal, deadlines, tuitionAndFee, minGpa, subjectPrereqs, languageReqs, "
        "testsAndInterview, requiredDocs, appFee, specialNotes, admissionTerm, "
        "visitedUrls (array), daadMismatches (array), suggestedAdmitScore (0-10 or null), suggestedFitScore (0-10 or null)."
    )

    user_prompt = (
        f"Mode: {mode}\n"
        f"Programme: id={prog_id} | courseName={course_name} | university={university}\n"
        f"DAAD URL: {daad_url}\n\n"
        f"Applicant Profile:\n{profile_summary}\n\n"
        "Start by calling fetch_url on the DAAD URL (with links), then follow officialUrl and relevant regulation/fee links."
    )

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    total_in = 0
    total_out = 0
    visited: list[str] = []

    raw_content = ""
    for turn in range(max_turns):
        time_exceeded = (time.monotonic() - t_start) >= max_prog_seconds
        is_last = (turn == max_turns - 1) or time_exceeded
        if is_last:
            messages.append(
                {
                    "role": "user",
                    "content": "Time/tool budget reached. Do NOT call any more tools. Output ONLY the final valid JSON object now based on the evidence already fetched.",
                }
            )
        data = _call_deepseek(
            api_key,
            messages,
            model=model,
            tools=None if is_last else TOOLS,
            json_mode=is_last,
        )
        usage = data.get("usage") or {}
        total_in += int(usage.get("prompt_tokens", 0) or 0)
        total_out += int(usage.get("completion_tokens", 0) or 0)

        choice = data["choices"][0]
        msg = choice["message"]
        messages.append(msg)

        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            raw_content = (msg.get("content") or "").strip()
            if raw_content:
                break
            continue

        for tc in tool_calls:
            fn = tc.get("function", {})
            args = json.loads(fn.get("arguments") or "{}")
            url = args.get("url", "")
            admissions_only = bool(args.get("admissions_only", True))
            pdf_query = args.get("pdf_query")
            if url and url in visited:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": f"ALREADY_FETCHED: {url} was already fetched above. Do not loop; use the earlier output or fetch a different URL.",
                    }
                )
                continue
            if url:
                visited.append(url)
            out = fetch_url_clean(
                url,
                show_links=True,
                max_chars=5000 if admissions_only else 12000,
                pdf_query=pdf_query,
                admissions_only=admissions_only,
                use_cache=True,
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": out[:14000],
                }
            )

    if not raw_content:
        messages.append(
            {
                "role": "user",
                "content": "Output ONLY the final valid JSON object now based on the fetched evidence.",
            }
        )
        data = _call_deepseek(api_key, messages, model=model, tools=None, json_mode=True)
        usage = data.get("usage") or {}
        total_in += int(usage.get("prompt_tokens", 0) or 0)
        total_out += int(usage.get("completion_tokens", 0) or 0)
        raw_content = (data["choices"][0]["message"].get("content") or "").strip()

    # Parse final JSON cleanly; if model stopped early with prose, run 1 json_mode conversion turn
    def _try_parse(txt: str) -> dict[str, Any] | None:
        cleaned = txt.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        try:
            obj = json.loads(cleaned)
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None

    result = _try_parse(raw_content)
    if result is None:
        messages.append(
            {
                "role": "user",
                "content": (
                    "Convert your findings above into ONLY a single valid JSON object matching the schema: "
                    "id, verdict, earlyExitReason, officialUrl, applicationPortal, deadlines, tuitionAndFee, minGpa, "
                    "subjectPrereqs, languageReqs, testsAndInterview, requiredDocs, appFee, specialNotes, admissionTerm, "
                    "visitedUrls, daadMismatches, suggestedAdmitScore, suggestedFitScore."
                ),
            }
        )
        data = _call_deepseek(api_key, messages, model=model, tools=None, json_mode=True)
        usage = data.get("usage") or {}
        total_in += int(usage.get("prompt_tokens", 0) or 0)
        total_out += int(usage.get("completion_tokens", 0) or 0)
        raw_content = (data["choices"][0]["message"].get("content") or "").strip()
        result = _try_parse(raw_content) or {"id": prog_id, "verdict": "ERROR", "raw": raw_content[:1000]}

    elapsed = round(time.monotonic() - t_start, 2)
    result.setdefault("id", prog_id)
    if visited and not result.get("visitedUrls"):
        result["visitedUrls"] = visited
    result["tokens"] = f"In: {total_in / 1_000_000:.3f}M | Out: {total_out / 1_000_000:.4f}M"
    result["model"] = f"external ({model})"
    result["evalTime"] = f"{elapsed:.1f}s"
    result["durationSec"] = elapsed
    result["raw_tokens"] = {"input": total_in, "output": total_out}
    result["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return result


def fetch_sheet_rows(spreadsheet_id: str, tab: str, start_row: int, end_row: int) -> list[tuple[int, list[str]]]:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_file(
        DEFAULT_SA_PATH,
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
    )
    svc = build("sheets", "v4", credentials=creds)
    rng = f"{tab}!A{start_row}:K{end_row}"
    resp = svc.spreadsheets().values().get(spreadsheetId=spreadsheet_id, range=rng).execute()
    rows = resp.get("values", [])
    return [(start_row + idx, r) for idx, r in enumerate(rows)]


def _get_write_service():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_file(
        DEFAULT_SA_PATH,
        scopes=["https://www.googleapis.com/auth/spreadsheets"],
    )
    return build("sheets", "v4", credentials=creds).spreadsheets().values()


def _mark_in_progress(svc, spreadsheet_id: str, tab: str, jobs: list[tuple[int, str, str, str, str]], now_iso: str) -> None:
    data = []
    for r_num, *_ in jobs:
        data.append({"range": f"'{tab}'!K{r_num}", "values": [["IN_PROGRESS"]]})
        data.append({"range": f"'{tab}'!AA{r_num}:AB{r_num}", "values": [["1_GATE1_RUNNING", now_iso]]})
    if data:
        svc.batchUpdate(spreadsheetId=spreadsheet_id, body={"valueInputOption": "USER_ENTERED", "data": data}).execute()


def _write_live_row(svc, spreadsheet_id: str, tab: str, res: dict[str, Any]) -> None:
    r_num = res["row"]
    verdict = res.get("verdict", "ERROR")
    if verdict == "2_EARLY_EXIT":
        status = "DONE"
        last_step = "2_EARLY_EXIT"
        admit = 0
        fit_val = res.get("suggestedFitScore")
        fit = int(fit_val) if isinstance(fit_val, (int, float)) else 1
        reasons = f"EARLY EXIT: {str(res.get('earlyExitReason') or '')[:350]}"
    elif verdict in ("3_REQS_EXTRACTED", "PASS_TO_DEEP"):
        status = "EXTRACTED"
        last_step = verdict
        admit = ""
        fit = ""
        reasons = ""
    else:
        status = "ERROR"
        last_step = "ERROR"
        admit = ""
        fit = ""
        reasons = str(res.get("error") or res.get("raw") or "")[:300]

    cols_pz = [
        str(res.get(c) or "")[:1200]
        for c in (
            "officialUrl", "applicationPortal", "deadlines", "tuitionAndFee", "minGpa",
            "subjectPrereqs", "languageReqs", "testsAndInterview", "requiredDocs", "appFee", "specialNotes",
        )
    ]
    row_k_m = [[status, admit, fit]]
    row_o_af = [[reasons] + cols_pz + [last_step, res.get("updatedAt", ""), str(res.get("admissionTerm") or ""), res.get("tokens", ""), res.get("model", ""), res.get("evalTime", "")]]
    svc.batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={
            "valueInputOption": "USER_ENTERED",
            "data": [
                {"range": f"'{tab}'!K{r_num}:M{r_num}", "values": row_k_m},
                {"range": f"'{tab}'!O{r_num}:AF{r_num}", "values": row_o_af},
            ],
        },
    ).execute()


def parse_range_arg(spec: str) -> tuple[int, int]:
    if "-" in spec:
        a, b = spec.split("-", 1)
        return int(a), int(b)
    n = int(spec)
    return n, n


def main() -> None:
    p = argparse.ArgumentParser(description="DeepSeek external worker for DAAD evaluation")
    p.add_argument("--id", help="Programme ID (e.g. w12345)")
    p.add_argument("--course", default="", help="Course name")
    p.add_argument("--university", default="", help="University name")
    p.add_argument("--daad-url", default="", help="DAAD detail URL")
    p.add_argument("--tab", help="Google Sheet tab name (batch mode)")
    p.add_argument("--rows", help="Row or range in tab, e.g. 57-61")
    p.add_argument("--spreadsheet-id", default=DEFAULT_SPREADSHEET_ID)
    p.add_argument("--mode", choices=["gate1", "extract"], default="gate1")
    p.add_argument("--model", default="deepseek-chat")
    p.add_argument("--workers", type=int, default=10, help="Concurrent worker threads in batch mode (default 10)")
    p.add_argument("--only-pending", action="store_true", help="Skip non-PENDING rows in batch mode")
    p.add_argument("--only-incomplete", action="store_true", help="Process PENDING, IN_PROGRESS, and ERROR rows (skip DONE/EXTRACTED)")
    p.add_argument("--live-sheet", action="store_true", help="Update Google Sheet in real time (IN_PROGRESS -> EXTRACTED/DONE as each worker finishes)")
    p.add_argument("--out", default=None, help="Optional file path to write JSON output cleanly")
    args = p.parse_args()

    api_key = load_deepseek_key()

    if args.tab and args.rows:
        s_row, e_row = parse_range_arg(args.rows)
        items = fetch_sheet_rows(args.spreadsheet_id, args.tab, s_row, e_row)
        jobs = []
        for r_num, vals in items:
            if len(vals) < 11:
                continue
            pid, cname, uni, _, _, _, _, _, _, link, status = vals[:11]
            if args.only_pending and status != "PENDING":
                continue
            if args.only_incomplete and status in ("DONE", "EXTRACTED"):
                continue
            jobs.append((r_num, pid, cname, uni, link))

        t_wall_start = time.monotonic()
        sheet_lock = threading.Lock()
        write_svc = _get_write_service() if (args.live_sheet and jobs) else None
        if write_svc is not None:
            _mark_in_progress(write_svc, args.spreadsheet_id, args.tab, jobs, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

        def _work(job: tuple[int, str, str, str, str]) -> dict[str, Any]:
            r_num, pid, cname, uni, link = job
            t0 = time.monotonic()
            try:
                res = run_programme(api_key, pid, cname, uni, link, mode=args.mode, model=args.model)
            except Exception as exc:
                el = round(time.monotonic() - t0, 2)
                res = {
                    "id": pid,
                    "verdict": "ERROR",
                    "error": str(exc),
                    "tokens": "In: 0.000M | Out: 0.0000M",
                    "model": f"external ({args.model})",
                    "evalTime": f"{el:.1f}s",
                    "durationSec": el,
                    "raw_tokens": {"input": 0, "output": 0},
                    "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            res["row"] = r_num
            if write_svc is not None:
                with sheet_lock:
                    _write_live_row(write_svc, args.spreadsheet_id, args.tab, res)
            return res

        results: list[dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            results = list(pool.map(_work, jobs))
        results.sort(key=lambda x: x.get("row", 0))

        wall_sec = round(time.monotonic() - t_wall_start, 2)
        tot_in = sum(r["raw_tokens"]["input"] for r in results)
        tot_out = sum(r["raw_tokens"]["output"] for r in results)
        tot_dur = round(sum(r.get("durationSec", 0.0) for r in results), 2)
        summary = {
            "model": f"external ({args.model})",
            "count": len(results),
            "wall_time": f"{wall_sec:.1f}s",
            "sum_eval_time": f"{tot_dur:.1f}s",
            "total_tokens": f"In: {tot_in / 1_000_000:.3f}M | Out: {tot_out / 1_000_000:.4f}M",
            "results": results,
        }
        out_str = json.dumps(summary, ensure_ascii=False, indent=2)
        if args.out:
            Path(args.out).write_text(out_str, encoding="utf-8")
        else:
            print(out_str)
        return

    if not (args.id and args.daad_url):
        p.error("Provide either (--id and --daad-url) or (--tab and --rows).")

    res = run_programme(
        api_key,
        args.id,
        args.course,
        args.university,
        args.daad_url,
        mode=args.mode,
        model=args.model,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
