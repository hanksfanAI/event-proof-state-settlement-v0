from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import httpx  # type: ignore
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]


RAW_README_URL = "https://raw.githubusercontent.com/IntensiveCoLearning/trustless-agents/main/README.md"
TABLE_HEADER_NEEDLE = "Intensive Co-Learning Check-in Record Table"

_LOCK = threading.RLock()
_LAST_SETTLED_DAY: str | None = None


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def utc_day_key() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _now_iso_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def links_path() -> Path:
    return _repo_root() / "data" / "links.json"


def ledger_path() -> Path:
    return _repo_root() / "data" / "treasury_ledger.json"


def _read_json_file(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json_file(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_links_wallet_to_github() -> dict[str, str]:
    raw = _read_json_file(links_path(), {})
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, str):
            out[k.strip()] = v.strip()
    return {k: v for k, v in out.items() if k and v}


def load_links_github_to_wallet() -> dict[str, str]:
    wallet_to_github = load_links_wallet_to_github()
    github_to_wallet: dict[str, str] = {}
    for wallet, github in wallet_to_github.items():
        if github and wallet:
            github_to_wallet[github] = wallet
    return github_to_wallet


def load_ledger() -> list[dict[str, Any]]:
    raw = _read_json_file(ledger_path(), [])
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            out.append(item)
    return out


def save_ledger(entries: list[dict[str, Any]]) -> None:
    _write_json_file(ledger_path(), entries)


def fetch_readme_markdown() -> str:
    headers = {"User-Agent": "x402hackathon-demo/1.0"}
    if httpx is not None:
        timeout = httpx.Timeout(20.0, connect=10.0)
        resp = httpx.get(RAW_README_URL, headers=headers, timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
        return resp.text

    import urllib.request

    req = urllib.request.Request(RAW_README_URL, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=20) as r:  # nosec - public raw URL
        raw = r.read()
        return raw.decode("utf-8", errors="replace")


def _split_md_row(line: str) -> list[str]:
    raw = line.strip()
    if raw.startswith("|"):
        raw = raw[1:]
    if raw.endswith("|"):
        raw = raw[:-1]
    return [c.strip() for c in raw.split("|")]


def extract_checkin_table(markdown: str) -> list[str]:
    # Locate header line, then collect following markdown table lines.
    lines = markdown.splitlines()
    header_idx: int | None = None
    needle = TABLE_HEADER_NEEDLE.lower()
    for i, line in enumerate(lines):
        if needle in line.lower():
            header_idx = i
            break
    if header_idx is None:
        raise ValueError("Check-in table header not found.")

    after = lines[header_idx + 1 :]
    start_idx: int | None = None
    for i in range(len(after) - 1):
        if "|" in after[i] and "|" in after[i + 1] and re.search(r"-{3,}", after[i + 1]):
            start_idx = i
            break
    if start_idx is None:
        raise ValueError("Check-in table not found under header.")

    table: list[str] = []
    for line in after[start_idx:]:
        if "|" not in line:
            break
        table.append(line)
    if len(table) < 2:
        raise ValueError("Check-in table too short.")
    return table


_MD_LINK_RE = re.compile(r"^\s*\[([^\]]+)\]\(([^)]+)\)\s*$")


def _clean_username(raw: str) -> str:
    s = (raw or "").strip()
    m = _MD_LINK_RE.match(s)
    if m:
        return (m.group(1) or "").strip()
    return s


def _normalize_day_id(label: str, fallback_index: int) -> str:
    raw = (label or "").strip()
    if not raw:
        return f"day_{fallback_index}"
    m = re.search(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})", raw)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return datetime(y, mo, d).date().isoformat()
        except Exception:
            return raw
    return raw


def _find_username_col(header_cells: list[str]) -> int:
    for i, c in enumerate(header_cells):
        lc = c.lower()
        if "github" in lc or "username" in lc or lc.strip() in {"name"}:
            return i
        if any(k in c for k in ("GitHub", "用户名", "姓名")):
            return i
    return 0

def _active_cell(cell: str) -> bool:
    s = (cell or "").strip()
    if s == "":
        return False
    # Any non-empty cell counts as active for the day.
    return True

def _parse_checkin_table(markdown: str) -> tuple[list[str], list[tuple[str, list[str]]]]:
    table = extract_checkin_table(markdown)
    header = _split_md_row(table[0])
    if not header:
        return [], []

    username_col = _find_username_col(header)
    day_headers = [c for j, c in enumerate(header) if j != username_col]
    day_ids = [_normalize_day_id(h, idx + 1) for idx, h in enumerate(day_headers)]

    rows: list[tuple[str, list[str]]] = []
    for line in table[2:]:
        cells = _split_md_row(line)
        if not cells or username_col >= len(cells):
            continue
        username = _clean_username(cells[username_col])
        if not username:
            continue
        day_cells = [c for j, c in enumerate(cells) if j != username_col]
        rows.append((username, day_cells))

    return day_ids, rows


def compute_active_githubs_for_day(markdown: str, day_key: str) -> set[str]:
    day_ids, rows = _parse_checkin_table(markdown)
    if not day_ids:
        return set()

    try:
        day_idx = day_ids.index(day_key)
    except ValueError:
        day_idx = len(day_ids) - 1

    active: set[str] = set()
    for username, day_cells in rows:
        if day_idx < len(day_cells) and _active_cell(day_cells[day_idx]):
            active.add(username)
    return active


def _first_failure_day_index(day_cells: list[str]) -> int | None:
    fail_idx: int | None = None
    for i, c in enumerate(day_cells):
        if "\u274C" in (c or ""):
            fail_idx = i
            break

    missed = [("\u2B55" in (c or "")) for c in day_cells]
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

def _eligible_active_day_indices(day_cells: list[str], limit_exclusive: int) -> list[int]:
    idxs: list[int] = []
    for i in range(min(len(day_cells), limit_exclusive)):
        if _active_cell(day_cells[i]):
            idxs.append(i)
    return idxs


def run_daily_settlement(day_key: str) -> dict[str, Any]:
    markdown = fetch_readme_markdown()
    day_ids, rows = _parse_checkin_table(markdown)
    active_githubs = compute_active_githubs_for_day(markdown, day_key=day_key)
    github_to_wallet = load_links_github_to_wallet()
    ledger = load_ledger()

    by_day_and_github: set[tuple[str, str]] = set()
    counts_by_github: dict[str, int] = {}
    for e in ledger:
        day = e.get("day")
        gh = e.get("github")
        if isinstance(day, str) and isinstance(gh, str):
            by_day_and_github.add((day, gh))
            counts_by_github[gh] = counts_by_github.get(gh, 0) + 1

    appended = 0
    row_map: dict[str, list[str]] = {u: c for u, c in rows}

    for gh, wallet in sorted(github_to_wallet.items(), key=lambda kv: kv[0]):
        day_cells = row_map.get(gh) or []
        if not day_cells:
            continue

        failure_idx = _first_failure_day_index(day_cells)
        limit = failure_idx if failure_idx is not None else len(day_cells)
        eligible_idxs = _eligible_active_day_indices(day_cells, limit_exclusive=limit)

        # Backfill in chronological order, respecting per-day uniqueness and 14-cap.
        for i in eligible_idxs:
            if counts_by_github.get(gh, 0) >= 14:
                break
            if i >= len(day_ids):
                continue
            day_id = day_ids[i]
            if isinstance(day_id, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day_id):
                if day_id > day_key:
                    continue
            if (day_id, gh) in by_day_and_github:
                continue
            entry = {
                "timestamp": _now_iso_utc(),
                "day": day_id,
                "github": gh,
                "wallet": wallet,
                "amount": 0.1,
                "memo": "auto-contribution",
            }
            ledger.append(entry)
            by_day_and_github.add((day_id, gh))
            counts_by_github[gh] = counts_by_github.get(gh, 0) + 1
            appended += 1

    if appended:
        save_ledger(ledger)

    return {"day": day_key, "active_githubs": len(active_githubs), "appended": appended}


def ensure_daily_settlement(day_key: str | None = None) -> dict[str, Any]:
    global _LAST_SETTLED_DAY
    dk = day_key or utc_day_key()
    with _LOCK:
        if _LAST_SETTLED_DAY == dk:
            return {"day": dk, "ran": False}
        run_daily_settlement(dk)
        _LAST_SETTLED_DAY = dk
        return {"day": dk, "ran": True}


def treasury_summary_for_day(day_key: str) -> dict[str, Any]:
    ledger = load_ledger()
    total_all = 0.0
    total_today = 0.0
    events_today = 0
    for e in ledger:
        amt = e.get("amount")
        if isinstance(amt, (int, float)):
            total_all += float(amt)
            if e.get("day") == day_key:
                total_today += float(amt)
                events_today += 1
    links = load_links_wallet_to_github()
    return {
        "date_utc": day_key,
        "active_events_today": events_today,
        "total_today_usdc": round(total_today, 4),
        "total_treasury_usdc": round(total_all, 4),
        "linked_participants": len(links),
    }
