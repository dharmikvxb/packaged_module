import inspect
import json
import sys
from http import HTTPStatus
from os import PathLike
from pathlib import Path

from requests import Response

SUPPORTED_EXT = {
    ".html",
    ".json",
    ".txt",
    ".xml",
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".csv",
    ".bin",
}


def _resolve(filepath, mode):
    if not isinstance(filepath, (str, PathLike)):
        raise TypeError("filepath must be str or Path()")

    path = Path(filepath).expanduser().resolve()

    if path.exists() and path.is_dir():
        raise ValueError(f"filepath must point to a file, not a directory: {path}")

    if not path.suffix:
        raise ValueError("filepath must include a file extension")

    if path.suffix.lower() not in SUPPORTED_EXT:
        raise ValueError(
            f"Unsupported extension {path.suffix!r}. Allowed: {SUPPORTED_EXT}"
        )

    VALID_MODES_INFO = [
            ("smart", "smartb", "Cache-first", "Use cached response first; if missing, request and save"),
            ("fresh", "freshb", "Always live", "Always request fresh and overwrite cache"),
            ("offline", "offlineb", "Read-only", "Use cache only; raise if missing"),
            ]

    VALID_MODES = {
            m
            for row in VALID_MODES_INFO
            for m in row[:2]
            }

    if mode not in VALID_MODES:
        details = "\n".join(
                f"  {text!r:<4} / {binary!r:<5} - {title}: {desc}"
                for text, binary, title, desc in VALID_MODES_INFO
                )

        raise ValueError(
                f"Invalid mode {mode!r}.\n"
                f"Valid modes are:\n{details}"
                )

    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _parse_mode(mode):
    is_binary = mode.endswith("b")
    action = mode[:-1] if is_binary else mode
    return action, is_binary


_src_cache = {}


def _get_src(fn):
    if fn not in _src_cache:
        try:
            _src_cache[fn] = inspect.getsource(fn).strip()
        except (OSError, TypeError):
            _src_cache[fn] = getattr(fn, "__name__", repr(fn))
    return _src_cache[fn]


def _check_conditions(resp, conditions):
    if not conditions:
        return
    for idx, fn in enumerate(conditions):
        src = _get_src(fn)
        try:
            result = fn(resp)
        except Exception as exc:
            raise ValueError(
                f"Condition[ {src} ] raised an exception\n"
                f"  expected : {src}\n"
                f"  error     : {exc}"
            ) from exc

        if not result:
            raise ValueError(
                f"Condition[ {src} ] failed\n"
                f"  expected   : {src}\n"
                f"  status_code : {resp.status_code}\n"
                f"  url         : {resp.url}"
            )


def _is_valid_cache(path):
    return path.exists() and path.stat().st_size > 0


def _write(path, resp, is_binary):
    if is_binary:
        path.write_bytes(resp.content)
    else:
        path.write_text(resp.text, encoding="utf-8")


def _build_cached_response(url, path, is_binary):
    response = Response()
    response.status_code = 200
    response.reason = "OK"
    response.url = url

    if is_binary:
        response._content = path.read_bytes()
    else:
        raw = path.read_text(encoding="utf-8")
        response._content = raw.encode("utf-8")
        response.encoding = "utf-8"

        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = None
        else:
            response.json = lambda **_: parsed

    return response


def _status_text(resp):
    status_code = getattr(resp, "status_code", None)
    reason = getattr(resp, "reason", None) or getattr(resp, "reason_phrase", None)

    if not reason and isinstance(status_code, int):
        try:
            reason = HTTPStatus(status_code).phrase
        except ValueError:
            reason = ""

    if status_code is None:
        return "unknown"
    return f"{status_code} {reason}".strip()


def _mode_label(mode):
    is_binary = mode.endswith("b")
    base = mode[:-1] if is_binary else mode
    label = base.capitalize()
    return f"{label} Binary" if is_binary else label

def _debug_summary(debug, method, mode, url, action, path, resp):
    if not debug:
        return

    method_label = str(method).upper()
    mode_label = _mode_label(mode)
    status_label = _status_text(resp)
    size = path.stat().st_size if path.exists() else len(getattr(resp, "content", b""))

    line = f"[{status_label}] {method_label} ({mode_label}) {path.name} ({size} B)"
    if action == "saved":
        line += f" - {url}"
    print(line, file=sys.stderr, flush=True)


def handle_request(orig, debug, method, url, kwargs):
    mode = kwargs.pop("mode", None)
    filepath = kwargs.pop("filepath", None)
    conditions = kwargs.pop("conditions", None) or []

    if not mode and filepath:
        mode = "fresh"

    if not mode:
        return orig(method, url, **kwargs)

    mode = mode.lower()

    if not filepath:
        raise ValueError("'filepath' is required when 'mode' is set")

    path = _resolve(filepath, mode)
    action, is_binary = _parse_mode(mode)

    if action == "offline":
        if not _is_valid_cache(path):
            raise FileNotFoundError(f"[mode=offline] No cache: {path}")
        resp = _build_cached_response(url, path, is_binary)
        _debug_summary(debug, method, mode, url, "loaded", path, resp)
        return resp

    if action == "fresh":
        resp = orig(method, url, **kwargs)
        _check_conditions(resp, conditions)
        _write(path, resp, is_binary)
        _debug_summary(debug, method, mode, url, "saved", path, resp)
        return resp

    if action == "smart":
        if _is_valid_cache(path):
            resp = _build_cached_response(url, path, is_binary)
            _debug_summary(debug, method, mode, url, "loaded", path, resp)
            return resp
        resp = orig(method, url, **kwargs)
        _check_conditions(resp, conditions)
        _write(path, resp, is_binary)
        _debug_summary(debug, method, mode, url, "saved", path, resp)
        return resp

    return orig(method, url, **kwargs)
