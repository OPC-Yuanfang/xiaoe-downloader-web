"""Public course dates, separate from playback credentials."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def normalize_datetime(value):
    """Official naive dates use Beijing time; store all dates as UTC ISO 8601."""
    if isinstance(value, bool) or value is None:
        return ""
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            stamp = float(value)
            if stamp > 1e12:
                stamp /= 1000
            date = datetime.fromtimestamp(stamp, timezone.utc)
        elif isinstance(value, str):
            date = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if date.tzinfo is None:
                date = date.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        else:
            return ""
        if not 2000 <= date.year <= 2100:
            return ""
        return date.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return ""


def live_metadata(payload):
    """Read the current live room's base_info, never unrelated product dates."""
    data = payload.get("data") if isinstance(payload, dict) else None
    info = data.get("alive_info") if isinstance(data, dict) else None
    if not isinstance(info, dict):
        return {}
    started = normalize_datetime(info.get("zb_start_at")) or normalize_datetime(info.get("pushzb_start_at"))
    return {"live_started_at": started} if started else {}
