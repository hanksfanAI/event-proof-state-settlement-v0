from __future__ import annotations

import re
import threading
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

try:
    import httpx  # type: ignore
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]


PROGRAM_ID = "trustless-agents"
REPO = "IntensiveCoLearning/trustless-agents"
RAW_URL_MAIN = "https://raw.githubusercontent.com/IntensiveCoLearning/trustless-agents/main/README.md"
RAW_URL_MASTER = "https://raw.githubusercontent.com/IntensiveCoLearning/trustless-agents/master/README.md"
TOKYO_TZ_NAME = "Asia/Tokyo"


def _now_iso8601_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tokyo_today() -> str:
    if ZoneInfo is None:
        return datetime.now().date().isoformat()
    return datetime.now(ZoneInfo(TOKYO_TZ_NAME)).date().isoformat()


def _safe_error(exc: BaseException) -> dict[str, str]:
    return {
        "type": exc.__class__.__name__,
        "message": str(exc),
        "trace": "".join(traceback.format_exception_only(exc.__class__, exc)).strip(),
    }


PROGRAM_CACHE: dict[str, Any] = {
    "program_id": PROGRAM_ID,
    "repo": REPO,
    "raw_source_url": None,
    "last_updated": None,
    "participants": [],
    "stats": {"active": 0, "failed": 0, "unknown": 0},
    "errors": None,
}

EXECUTION_CACHE: dict[str, Any] = {
    "last_run_at": None,
    "run_reason": None,
    "logs": [],
    "contributions_today_total": 0.0,
    "contributions_by_user_today": {},
    "errors": None,
}

TREASURY_CACHE: dict[str, Any] = {
    "balance_total": 0.0,
    "last_contribution_at": None,
    "history": [],
}

_CONTRIBUTIONS_BY_DATE: dict[str, dict[str, float]] = {}
CACHE_LOCK = threading.RLock()

# Full ledger: day_id -> participant -> amount
_CONTRIBUTIONS_LEDGER: dict[str, dict[str, float]] = {}

# Not exposed via API (kept small); used for backfilling contributions from the check-in table.
_LAST_TABLE: dict[str, Any] = {"day_ids": [], "cells_by_participant": {}}


@dataclass(frozen=True)
class ParsedProgram:
    raw_source_url: str
    participants: list[dict[str, Any]]
    day_ids: list[str]
    cells_by_participant: dict[str, list[str]]


def fetch_readme_markdown() -> tuple[str, str]:
    headers = {"User-Agent": "x402hackathon-demo/1.0"}
    last_error: Exception | None = None

    def _get_text(target_url: str) -> str:
        if httpx is not None:
            timeout = httpx.Timeout(20.0, connect=10.0)
            resp = httpx.get(target_url, headers=headers, timeout=timeout, follow_redirects=True)
            resp.raise_for_status()
            return resp.text

        import urllib.request

        req = urllib.request.Request(target_url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=20) as r:  # nosec - public raw URL
            raw = r.read()
            charset = "utf-8"
            content_type = r.headers.get("Content-Type") or ""
            m = re.search(r"charset=([\\w\\-]+)", content_type, flags=re.IGNORECASE)
            if m:
                charset = m.group(1)
            return raw.decode(charset, errors="replace")

    for url in (RAW_URL_MAIN, RAW_URL_MASTER):
        try:
            return _get_text(url), url
        except Exception as e:
            last_error = e
            continue
    raise RuntimeError(f"Failed to fetch README markdown from raw URL(s): {last_error}")


_HEADER_RE = re.compile(
    r"^\s{0,3}#{1,6}\s+.*(残酷共学打卡记录表|Intensive\s+Co-?learning\s+Check-?in\s+Record\s+Table).*?$",
    re.IGNORECASE | re.MULTILINE,
)


def _split_md_row(line: str) -> list[str]:
    raw = line.strip()
    if raw.startswith("|"):
        raw = raw[1:]
    if raw.endswith("|"):
        raw = raw[:-1]
    return [c.strip() for c in raw.split("|")]


def _find_checkin_table_lines(markdown: str) -> list[str]:
    match = _HEADER_RE.search(markdown)
    if not match:
        raise ValueError(
            "Check-in table header not found in README markdown (expected '残酷共学打卡记录表' or 'Intensive Co-learning Check-in Record Table')."
        )

    lines = markdown[match.end() :].splitlines()

    start_idx: int | None = None
    for i in range(len(lines) - 1):
        if "|" in lines[i] and "|" in lines[i + 1] and re.search(r"-{3,}", lines[i + 1]):
            start_idx = i
            break

    if start_idx is None:
        raise ValueError("Markdown table following the check-in header was not found.")

    table_lines: list[str] = []
    for line in lines[start_idx:]:
        if "|" not in line:
            break
        table_lines.append(line.rstrip("\n"))

    if len(table_lines) < 2:
        raise ValueError("Check-in table is too short to parse.")
    return table_lines


def _marker_counts(cells: list[str]) -> tuple[int, int, bool, bool]:
    done = sum(1 for c in cells if "✅" in c)
    missed = sum(1 for c in cells if "⭕" in c)
    has_fail = any("❌" in c for c in cells)
    missed_flags = [("⭕" in c) for c in cells]
    three_consecutive_missed = any(
        a and b and c for a, b, c in zip(missed_flags, missed_flags[1:], missed_flags[2:])
    )
    return done, missed, has_fail, three_consecutive_missed


_MD_LINK_RE = re.compile(r"^\s*\[([^\]]+)\]\(([^)]+)\)\s*$")


def _clean_name(raw: str) -> str:
    s = (raw or "").strip()
    m = _MD_LINK_RE.match(s)
    if m:
        return (m.group(1) or "").strip()
    return s


def _normalize_day_id(label: str, fallback_index: int) -> str:
    raw = (label or "").strip()
    if not raw:
        return f"day_{fallback_index}"
    raw = raw.replace("\u200b", "").strip()

    m = re.search(r"(\\d{4})[./-](\\d{1,2})[./-](\\d{1,2})", raw)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return datetime(y, mo, d).date().isoformat()
        except Exception:
            pass

    return raw


def parse_program_from_markdown(markdown: str, raw_source_url: str) -> ParsedProgram:
    table_lines = _find_checkin_table_lines(markdown)
    header_cells = _split_md_row(table_lines[0])
    if not header_cells:
        raise ValueError("Table header row is empty.")

    name_col = 0
    for i, cell in enumerate(header_cells):
        lowered = cell.lower()
        if any(k in lowered for k in ("name",)) or any(k in cell for k in ("姓名", "昵称", "成员", "参与者")):
            name_col = i
            break

    participants: list[dict[str, Any]] = []
    day_headers = [c for j, c in enumerate(header_cells) if j != name_col]
    day_ids = [_normalize_day_id(h, idx + 1) for idx, h in enumerate(day_headers)]
    cells_by_participant: dict[str, list[str]] = {}
    for line in table_lines[2:]:
        cells = _split_md_row(line)
        if len(cells) < 2:
            continue
        if name_col >= len(cells):
            continue
        name = _clean_name(cells[name_col])
        if not name:
            continue

        day_cells = [c for j, c in enumerate(cells) if j != name_col]
        cells_by_participant[name] = day_cells
        done_count, missed_count, has_fail, three_missed = _marker_counts(day_cells)
        failed = bool(has_fail or three_missed)
        if failed:
            status = "failed"
        elif (done_count + missed_count) > 0:
            status = "active"
        else:
            status = "unknown"

        participants.append(
            {
                "name": name,
                "done_count": int(done_count),
                "missed_count": int(missed_count),
                "failed": bool(failed),
                "status": status,
            }
        )

    return ParsedProgram(
        raw_source_url=raw_source_url,
        participants=participants,
        day_ids=day_ids,
        cells_by_participant=cells_by_participant,
    )


def get_latest_checkin_snapshot() -> dict[str, Any]:
    with CACHE_LOCK:
        return {
            "day_ids": list(_LAST_TABLE.get("day_ids") or []),
            "cells_by_participant": dict(_LAST_TABLE.get("cells_by_participant") or {}),
        }


def _recompute_program_cache(parsed: ParsedProgram) -> dict[str, Any]:
    stats = {"active": 0, "failed": 0, "unknown": 0}
    for p in parsed.participants:
        st = p.get("status")
        if st in stats:
            stats[st] += 1
        else:
            stats["unknown"] += 1

    return {
        "program_id": PROGRAM_ID,
        "repo": REPO,
        "raw_source_url": parsed.raw_source_url,
        "last_updated": _now_iso8601_utc(),
        "participants": parsed.participants,
        "stats": stats,
        "errors": None,
    }


def refresh_program_status() -> dict[str, Any]:
    with CACHE_LOCK:
        try:
            markdown, used_url = fetch_readme_markdown()
            parsed = parse_program_from_markdown(markdown, raw_source_url=used_url)
            new_cache = _recompute_program_cache(parsed)
            PROGRAM_CACHE.clear()
            PROGRAM_CACHE.update(new_cache)
            _LAST_TABLE["day_ids"] = parsed.day_ids
            _LAST_TABLE["cells_by_participant"] = parsed.cells_by_participant
            return PROGRAM_CACHE
        except Exception as e:
            PROGRAM_CACHE["errors"] = _safe_error(e)
            PROGRAM_CACHE["raw_source_url"] = PROGRAM_CACHE.get("raw_source_url") or RAW_URL_MAIN
            return PROGRAM_CACHE


def _log_execution(message: str) -> None:
    EXECUTION_CACHE["logs"].insert(0, {"ts": _now_iso8601_utc(), "message": str(message)})
    del EXECUTION_CACHE["logs"][300:]


def append_execution_log(message: str) -> None:
    with CACHE_LOCK:
        _log_execution(message)


def _treasury_add(amount: float, reason: str, participant: str | None = None) -> None:
    TREASURY_CACHE["balance_total"] = float(TREASURY_CACHE.get("balance_total") or 0.0) + float(amount)
    TREASURY_CACHE["last_contribution_at"] = _now_iso8601_utc()
    entry = {
        "ts": TREASURY_CACHE["last_contribution_at"],
        "amount": float(amount),
        "reason": str(reason),
        "participant": participant,
    }
    TREASURY_CACHE["history"].insert(0, entry)
    del TREASURY_CACHE["history"][500:]


def _cell_marker_kind(cell: str) -> str | None:
    s = cell or ""
    if "❌" in s:
        return "failed"
    if "✅" in s:
        return "done"
    if "⭕" in s:
        return "missed"
    return None


def _first_failure_day_index(day_cells: list[str]) -> int | None:
    fail_idx: int | None = None
    for i, c in enumerate(day_cells):
        if "❌" in (c or ""):
            fail_idx = i
            break

    missed = [("⭕" in (c or "")) for c in day_cells]
    three_idx: int | None = None
    for i in range(2, len(missed)):
        if missed[i - 2] and missed[i - 1] and missed[i]:
            three_idx = i
            break

    if fail_idx is None:
        return three_idx
    if three_idx is None:
        return fail_idx
    return min(fail_idx, three_idx)


def _backfill_contributions_from_table() -> int:
    day_ids: list[str] = list(_LAST_TABLE.get("day_ids") or [])
    cells_by_participant: dict[str, list[str]] = dict(_LAST_TABLE.get("cells_by_participant") or {})
    if not day_ids or not cells_by_participant:
        return 0

    created = 0
    for name, cells in cells_by_participant.items():
        if not isinstance(cells, list) or not name:
            continue

        aligned = cells[: len(day_ids)]
        if len(aligned) < len(day_ids):
            aligned = aligned + ([""] * (len(day_ids) - len(aligned)))

        failure_idx = _first_failure_day_index(aligned)
        limit = failure_idx if failure_idx is not None else len(aligned)

        for i in range(limit):
            kind = _cell_marker_kind(aligned[i])
            if kind is None:
                continue
            day_id = day_ids[i]
            day_ledger = _CONTRIBUTIONS_LEDGER.setdefault(day_id, {})
            if name in day_ledger:
                continue
            day_ledger[name] = 0.1
            _treasury_add(0.1, reason=f"daily_active:{day_id}", participant=name)
            created += 1

    return created


def run_daily_execution(run_reason: str) -> dict[str, Any]:
    with CACHE_LOCK:
        EXECUTION_CACHE["errors"] = None
        EXECUTION_CACHE["run_reason"] = run_reason
        EXECUTION_CACHE["last_run_at"] = _now_iso8601_utc()

        _log_execution(f"Run started (reason={run_reason})")

        program = refresh_program_status()
        if program.get("errors"):
            EXECUTION_CACHE["errors"] = program["errors"]
            _log_execution("Program refresh failed; keeping last known cache.")
            return EXECUTION_CACHE

        if program.get("raw_source_url"):
            _log_execution(f"Fetched README markdown from {program.get('raw_source_url')}")

        participants = program.get("participants") or []
        _log_execution(f"Parsed {len(participants)} participant rows.")

        stats = program.get("stats") or {}
        _log_execution(
            f"Status counts: active={stats.get('active', 0)} failed={stats.get('failed', 0)} unknown={stats.get('unknown', 0)}"
        )

        backfilled = _backfill_contributions_from_table()
        if backfilled:
            _log_execution(f"Backfilled {backfilled} contributions from the check-in record table.")

        tokyo_day = _tokyo_today()
        contributions_today = _CONTRIBUTIONS_LEDGER.setdefault(tokyo_day, {})
        created = 0

        for p in participants:
            if not isinstance(p, dict):
                continue
            if p.get("status") != "active":
                continue
            name = str(p.get("name") or "").strip()
            if not name:
                continue
            if name in contributions_today:
                continue
            contributions_today[name] = 0.1
            _treasury_add(0.1, reason=f"daily_active:{tokyo_day}", participant=name)
            created += 1

        if created:
            _log_execution(f"Recorded {created} new contributions for {tokyo_day}.")
        else:
            _log_execution(f"No new contributions needed for {tokyo_day} (daily cap enforced).")

        EXECUTION_CACHE["contributions_by_user_today"] = dict(contributions_today)
        EXECUTION_CACHE["contributions_today_total"] = float(sum(contributions_today.values()))
        _log_execution(f"Treasury balance now {TREASURY_CACHE.get('balance_total', 0.0):.4f} (mock).")

        return EXECUTION_CACHE
