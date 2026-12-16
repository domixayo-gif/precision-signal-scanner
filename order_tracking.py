"""Helpers for orders whose broker acceptance was not confirmed in time.

Pure logic: no broker, network or order access.
"""


def _ids(option):
    raw = option.get("id")
    values = raw if isinstance(raw, (list, tuple)) else [raw]
    return {str(v) for v in values if v is not None}


def _seconds(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if number > 1e11:  # milliseconds
        number /= 1000.0
    return number if number > 0 else None


def parse_order_response(response):
    """Return (accepted, order_id_or_detail) for a broker buy() response."""
    if not isinstance(response, (tuple, list)) or len(response) < 2:
        return False, str(response)
    success, order_id = bool(response[0]), response[1]
    if not success or order_id is None or str(order_id) == "":
        return False, str(order_id)
    return True, order_id


def match_unrecorded_order(closed_options, stake, direction, requested_at,
                           known_ids=(), window_seconds=300):
    """Find the ONE closed broker option that can be the timed-out order.

    Requires the same stake and direction (when the row reports one), an order
    ID not already tracked, and an open timestamp within the window of the
    request. A row without a usable timestamp is never matched, and an
    ambiguous result (more than one candidate) returns None: we never guess.
    """
    if not isinstance(closed_options, list):
        return None
    known = {str(i) for i in known_ids}
    wanted_direction = str(direction).lower()
    matches = []
    for option in closed_options:
        if not isinstance(option, dict) or (_ids(option) & known):
            continue
        try:
            if abs(float(option.get("amount")) - float(stake)) > 0.005:
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        reported = str(option.get("direction", "")).lower()
        if reported and reported != wanted_direction:
            continue
        opened = None
        for key in ("created", "open_time", "open_time_ms", "created_at"):
            opened = _seconds(option.get(key))
            if opened is not None:
                break
        if opened is None or abs(opened - float(requested_at)) > window_seconds:
            continue
        matches.append(option)
    return matches[0] if len(matches) == 1 else None
