from __future__ import annotations

import re
import threading
import time


_LOCK = threading.Lock()
_REQUESTS: dict[tuple[str, str, int], int] = {}
_DURATION_SUM: dict[tuple[str, str], float] = {}
_DURATION_COUNT: dict[tuple[str, str], int] = {}

_ID_PATTERN = re.compile(r"/(?:\d+|[0-9a-fA-F]{8,})(?=/|$)")


def normalize_path(path: str) -> str:
    return _ID_PATTERN.sub("/{id}", path or "/")


def observe_request(method: str, path: str, status_code: int, duration_seconds: float) -> None:
    path = normalize_path(path)
    key = (method.upper(), path, int(status_code))
    duration_key = (method.upper(), path)
    with _LOCK:
        _REQUESTS[key] = _REQUESTS.get(key, 0) + 1
        _DURATION_SUM[duration_key] = _DURATION_SUM.get(duration_key, 0.0) + max(0.0, duration_seconds)
        _DURATION_COUNT[duration_key] = _DURATION_COUNT.get(duration_key, 0) + 1


def render_prometheus() -> str:
    lines = [
        "# HELP mindbridge_http_requests_total Total HTTP requests.",
        "# TYPE mindbridge_http_requests_total counter",
    ]
    with _LOCK:
        for (method, path, status), count in sorted(_REQUESTS.items()):
            lines.append(
                f'mindbridge_http_requests_total{{method="{method}",path="{path}",status="{status}"}} {count}'
            )
        lines.extend(
            [
                "# HELP mindbridge_http_request_duration_seconds_sum Total request duration.",
                "# TYPE mindbridge_http_request_duration_seconds_sum counter",
            ]
        )
        for (method, path), total in sorted(_DURATION_SUM.items()):
            lines.append(
                f'mindbridge_http_request_duration_seconds_sum{{method="{method}",path="{path}"}} {total:.6f}'
            )
        lines.extend(
            [
                "# HELP mindbridge_http_request_duration_seconds_count Request count.",
                "# TYPE mindbridge_http_request_duration_seconds_count counter",
            ]
        )
        for (method, path), count in sorted(_DURATION_COUNT.items()):
            lines.append(
                f'mindbridge_http_request_duration_seconds_count{{method="{method}",path="{path}"}} {count}'
            )
    return "\n".join(lines) + "\n"


def reset_metrics() -> None:
    with _LOCK:
        _REQUESTS.clear()
        _DURATION_SUM.clear()
        _DURATION_COUNT.clear()


def timer() -> float:
    return time.monotonic()
