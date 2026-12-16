"""时间工具（契约 9.2）：所有对外时间必须是 ISO8601 带时区 +08:00。

    now_iso()            -> "2026-11-10T08:30:00+08:00"
    iso(dt)              -> 同上
    parse_dt("2026-11-10") -> 当天 00:00:00+08:00
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

TZ = timezone(timedelta(hours=8))


def now() -> datetime:
    return datetime.now(TZ)


def today() -> date:
    return now().date()


def now_iso() -> str:
    return iso(now())


def today_str() -> str:
    return now().strftime("%Y-%m-%d")


def iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ).isoformat(timespec="seconds")


def parse_dt(value) -> Optional[datetime]:  # noqa: ANN001
    """宽松解析：支持 datetime / "YYYY-MM-DD" / ISO8601 带或不带时区。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=TZ)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=TZ)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=TZ)


def years_between(start, end=None) -> float:  # noqa: ANN001
    a = parse_dt(start)
    b = parse_dt(end) or now()
    if a is None:
        return 0.0
    return max(0.0, (b - a).total_seconds() / (365.25 * 24 * 3600))


def days_between(start, end=None) -> Optional[int]:  # noqa: ANN001
    a = parse_dt(start)
    b = parse_dt(end) or now()
    if a is None:
        return None
    return int((b - a).total_seconds() // 86400)


def end_of_insurance(start, years: int = 1) -> datetime:  # noqa: ANN001
    """起保日 + N 年 - 1 秒（保单止期惯例：2026-11-10 00:00 -> 2027-11-09 23:59:59）。"""
    s = parse_dt(start) or now()
    try:
        end = s.replace(year=s.year + years)
    except ValueError:  # 2/29
        end = s.replace(year=s.year + years, day=28)
    return end - timedelta(seconds=1)
