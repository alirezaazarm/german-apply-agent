#!/usr/bin/env python3
"""Compute exact model and token usage (in millions) from Antigravity transcript.jsonl logs."""

import argparse
from datetime import datetime
import json
import pathlib
import sys

BRAIN_DIR = pathlib.Path("/root/.gemini/antigravity-cli/brain")


MODEL_ALIASES = {
    "gemini-4-hydrogen-tiered-high": "flash (gemini-4-hydrogen-tiered-high)",
    "gemini-4-hydrogen-medium": "coordinator (gemini-4-hydrogen-medium)",
    "gemini-4-hydrogen-high": "pro (gemini-4-hydrogen-high)",
}


def format_model(raw: str) -> str:
    return MODEL_ALIASES.get(raw, raw)


def get_transcript_stats(conv_id: str, start_step: int = 0, end_step: int | None = None) -> dict:
    p = BRAIN_DIR / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    if not p.exists():
        return {"convId": conv_id, "error": "transcript_not_found"}

    models = []
    in_tok = 0
    cache_tok = 0
    out_tok = 0
    steps = 0
    first_ts = None
    last_ts = None

    for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts_str = obj.get("created_at")
        if ts_str:
            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                if first_ts is None or ts < first_ts:
                    first_ts = ts
                if last_ts is None or ts > last_ts:
                    last_ts = ts
            except ValueError:
                pass
        if obj.get("type") != "PLANNER_RESPONSE":
            continue
        s_idx = obj.get("step_index", 0)
        if s_idx < start_step:
            continue
        if end_step is not None and s_idx > end_step:
            continue
        steps += 1
        m = obj.get("model")
        if m:
            fm = format_model(m)
            if fm not in models:
                models.append(fm)
        in_tok += int(obj.get("input_tokens") or 0)
        cache_tok += int(obj.get("cache_read_tokens") or 0)
        out_tok += int(obj.get("output_tokens") or 0)

    dur_sec = round((last_ts - first_ts).total_seconds(), 1) if first_ts and last_ts else 0.0

    return {
        "convId": conv_id,
        "model": ", ".join(models) if models else "unknown",
        "steps": steps,
        "input_tokens": in_tok,
        "cache_read_tokens": cache_tok,
        "output_tokens": out_tok,
        "input_M": round(in_tok / 1_000_000, 4),
        "cache_M": round(cache_tok / 1_000_000, 4),
        "output_M": round(out_tok / 1_000_000, 4),
        "durationSec": dur_sec,
        "evalTime": f"{dur_sec:.1f}s",
        "formatted": f"In: {in_tok/1_000_000:.3f}M | Out: {out_tok/1_000_000:.4f}M",
    }


def main():
    parser = argparse.ArgumentParser(description="Read token usage (in millions) from transcript.jsonl")
    parser.add_argument("conv_ids", nargs="+", help="Conversation/Subagent UUID(s)")
    parser.add_argument("--start-step", type=int, default=0)
    parser.add_argument("--end-step", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    results = [get_transcript_stats(cid, args.start_step, args.end_step) for cid in args.conv_ids]
    tot_in = sum(r.get("input_tokens", 0) for r in results)
    tot_out = sum(r.get("output_tokens", 0) for r in results)
    tot_cache = sum(r.get("cache_read_tokens", 0) for r in results)

    if args.json:
        print(json.dumps({
            "items": results,
            "total": {
                "input_M": round(tot_in / 1_000_000, 4),
                "cache_M": round(tot_cache / 1_000_000, 4),
                "output_M": round(tot_out / 1_000_000, 4),
                "formatted": f"In: {tot_in/1_000_000:.3f}M | Out: {tot_out/1_000_000:.4f}M",
            },
        }, indent=2))
    else:
        for r in results:
            print(f"{r['convId']}: {r.get('model')} | {r.get('formatted')} (cache: {r.get('cache_M', 0):.3f}M)")
        if len(results) > 1:
            print(f"TOTAL: In: {tot_in/1_000_000:.3f}M | Out: {tot_out/1_000_000:.4f}M (cache: {tot_cache/1_000_000:.3f}M)")


if __name__ == "__main__":
    main()
