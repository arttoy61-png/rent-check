"""Bounded Seoul pilot. Never reads/writes existing Seoul or Gangseo snapshots."""
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from collectors import molit_api as molit
from config import MOLIT_API_KEY, DEAL_TYPES

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "seoul_data" / "pilot"
DISTRICTS = {"11470": "양천구", "11560": "영등포구"}
MAX_CALLS = 48
MAX_SECONDS = 180
KST = ZoneInfo("Asia/Seoul")


def main():
    started = time.monotonic()
    now = datetime.now(KST)
    previous = now.replace(day=1)
    from datetime import timedelta
    months = [now.strftime("%Y%m"), (previous - timedelta(days=1)).strftime("%Y%m")]
    plan = [(lawd, month, kind) for lawd in DISTRICTS for month in months for kind in DEAL_TYPES]
    calls = 0
    actual_get = molit.requests.get
    results = []
    frames = []
    stop_reason = None

    def bounded_get(*args, **kwargs):
        nonlocal calls
        if calls >= MAX_CALLS or time.monotonic() - started >= MAX_SECONDS:
            raise RuntimeError("pilot safety cap reached")
        calls += 1
        return actual_get(*args, **kwargs)

    if not MOLIT_API_KEY:
        stop_reason = "missing_api_key"
    else:
        molit.requests.get = bounded_get
        try:
            for lawd, month, kind in plan:
                if calls >= MAX_CALLS or time.monotonic() - started >= MAX_SECONDS:
                    stop_reason = "pilot_safety_cap"
                    break
                item = {"lawd_cd": lawd, "gu": DISTRICTS[lawd], "deal_ym": month, "deal_type": kind}
                before = calls
                try:
                    df = molit.fetch_one_month(MOLIT_API_KEY, lawd, month, kind,
                                              use_cache=False, max_retries=1, timeout=8)
                    if not df.empty:
                        assert df["lawd_cd"].eq(lawd).all()
                        assert df["deal_ym"].eq(month).all()
                        assert df["deal_type"].eq(kind).all()
                        df["gu_name"] = DISTRICTS[lawd]
                        frames.append(df)
                    item.update(status="success", rows=len(df), api_calls=calls - before)
                    results.append(item)
                    print(f"{DISTRICTS[lawd]} {month} {kind}: {len(df)} rows", flush=True)
                except Exception as exc:
                    # Never print exception text: it can contain a service-key query string.
                    item.update(status="failed", rows=None, api_calls=calls - before,
                                error_type=type(exc).__name__)
                    results.append(item)
                    stop_reason = "pilot_safety_cap" if calls >= MAX_CALLS or time.monotonic() - started >= MAX_SECONDS else "collection_error_stop_on_first_failure"
                    break
                time.sleep(0.3)
        finally:
            molit.requests.get = actual_get

    complete = len(results) == len(plan) and all(x["status"] == "success" for x in results)
    OUT.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_at_kst": datetime.now(KST).isoformat(),
        "scope": "isolated_pilot_only", "districts": DISTRICTS, "months": months,
        "expected_partitions": len(plan),
        "attempted_partitions": len(results),
        "successful_partitions": sum(x["status"] == "success" for x in results),
        "complete": complete, "stop_reason": stop_reason,
        "api_calls": calls, "max_api_calls": MAX_CALLS,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "rows": sum(x["rows"] or 0 for x in results),
        "partitions": results,
    }

    # Publish raw pilot rows only after EVERY requested partition succeeds.
    if complete:
        if frames:
            pd.concat(frames, ignore_index=True).to_csv(OUT / "last_good.csv", index=False, encoding="utf-8-sig")
        else:
            pd.DataFrame(columns=["lawd_cd", "gu_name", "deal_ym", "deal_type"]).to_csv(OUT / "last_good.csv", index=False, encoding="utf-8-sig")
        (OUT / "last_good.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "last_attempt.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "partitions"}, ensure_ascii=False), flush=True)
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
