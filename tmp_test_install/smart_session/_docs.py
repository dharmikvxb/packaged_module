# _docs.py — Documentation renderer for the smart_session package.
# No external dependencies. Pure stdlib + colour via ANSI escape codes.
# Two public entry points:
#   module_info()          → called as smart_session.info()
#   session_docs(instance) → called as sess.docs (property on SmartSession)

from __future__ import annotations
import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .session import SmartSession

# ---------------------------------------------------------------------------
# ANSI helpers — auto-disabled when stdout is not a terminal (file, pipe, IDE)
# ---------------------------------------------------------------------------

_RESET  = "\033[0m"
_BOLD   = "\033[1m"
_DIM    = "\033[2m"
_CYAN   = "\033[96m"
_GREEN  = "\033[92m"
_YELLOW = "\033[93m"
_BLUE   = "\033[94m"
_MAGENTA= "\033[95m"
_RED    = "\033[91m"
_WHITE  = "\033[97m"


def _c(text: str, *codes: str) -> str:
    """Wrap *text* in ANSI codes only when stdout supports colour."""
    if not _colour_supported():
        return text
    return "".join(codes) + text + _RESET


def _colour_supported() -> bool:
    """Return True if the current stdout likely renders ANSI escapes."""
    if os.environ.get("NO_COLOR") or os.environ.get("SMART_SESSION_NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


# ---------------------------------------------------------------------------
# Box-drawing helpers
# ---------------------------------------------------------------------------

_BOX_WIDTH = 90  # total inner width of the printed box


def _hline(char: str = "─") -> str:
    return char * _BOX_WIDTH


def _box_top() -> str:
    return _c("╭" + _hline() + "╮", _CYAN)


def _box_bottom() -> str:
    return _c("╰" + _hline() + "╯", _CYAN)


def _box_sep() -> str:
    return _c("├" + _hline() + "┤", _CYAN)


def _box_row(text: str, pad: int = 1) -> str:
    inner = " " * pad + text
    # Strip ANSI before measuring visible length
    visible = _strip_ansi(inner)
    # math fix: visible string length already includes the pad variable
    spaces = max(0, _BOX_WIDTH - len(visible))
    return _c("│", _CYAN) + inner + " " * spaces + _c("│", _CYAN)


def _strip_ansi(s: str) -> str:
    import re
    return re.sub(r"\033\[[0-9;]*m", "", s)


def _row(label: str, value: str) -> str:
    """A key:value row inside the box."""
    lbl = _c(f"{label:<14}", _BOLD, _YELLOW)
    return _box_row(f"{lbl}  {value}")


def _blank() -> str:
    return _box_row("")


def _section(title: str) -> str:
    t = _c(f"  {title.upper()}", _BOLD, _CYAN)
    return _box_row(t)


def _print(*lines: str) -> None:
    print("\n".join(lines))


# ---------------------------------------------------------------------------
# Shared mode table data
# ---------------------------------------------------------------------------

_MODES =[
    # (mode,  binary_variant, summary, use_when)
    ("r",   "rb",  "Cache-first", "Fetch once, reuse on disk forever"),
    ("w",   "wb",  "Always live", "Fetch fresh, overwrite stale cache"),
    ("rr",  "rrb", "Read-only",   "Offline replay (fails if no cache)"),
]

_EXTENSIONS = ".html  .json  .txt  .xml  .pdf  .png  .jpg  .jpeg  .csv  .bin"


# ---------------------------------------------------------------------------
# Module-level info  (smart_session.info())
# ---------------------------------------------------------------------------

def module_info() -> None:
    """Print a formatted overview of the smart_session package."""
    from . import __version__, __author__, __description__

    _print(
        "",
        _box_top(),
        _box_row(_c(f"  smart_session  v{__version__}", _BOLD, _WHITE)),
        _box_row(_c(f"  {__description__}", _DIM)),
        # _box_row(_c(f"  Author: {__author__}", _DIM)),
        _box_sep(),

        # ── What it is ──────────────────────────────────────────────────────
        _section("What it does"),
        _blank(),
        _box_row("  Wraps any sync HTTP session (curl_cffi, requests, cloudscraper,"),
        _box_row("  tls_client, httpx) with transparent disk caching, response"),
        _box_row("  validation, and per-request mode control — zero code changes"),
        _box_row("  to your existing session setup."),
        _blank(),
        _box_sep(),

        # ── Quick usage ─────────────────────────────────────────────────────
        _section("Quick start"),
        _blank(),
        _box_row(_c("  # pip install smart_session", _GREEN)),
        _blank(),
        _box_row(_c("  from curl_cffi import Session", _GREEN)),
        _box_row(_c("  from smart_session import session_wrapper", _GREEN)),
        _blank(),
        _box_row(_c("  # Wrap a class (SmartSession instantiates it)", _DIM)),
        _box_row(_c("  sess = session_wrapper(Session, impersonate='chrome124')", _GREEN)),
        _blank(),
        _box_row(_c("  # Or wrap an already-built object", _DIM)),
        _box_row(_c("  sess = session_wrapper(existing_session_object)", _GREEN)),
        _blank(),
        _box_row(_c("  # Make a cached request", _DIM)),
        _box_row(_c("  resp = sess.get(url, mode='r', filepath='cache/page.html')", _GREEN)),
        _blank(),
        _box_row(_c("  # No caching — plain pass-through", _DIM)),
        _box_row(_c("  resp = sess.get(url)", _GREEN)),
        _blank(),
        _box_sep(),

        # ── Mode table ──────────────────────────────────────────────────────
        _section("Modes at a glance"),
        _blank(),
        _box_row(
            _c("  Mode ", _BOLD, _YELLOW) +
            _c("  BinMode", _BOLD, _YELLOW) +
            _c("  Behaviour", _BOLD, _YELLOW)
        ),
        _box_row(_c("  " + "─" * 62, _DIM)),
    )

    for mode, bmode, label, desc in _MODES:
        m_col  = _c(f"  {mode:<5}", _BOLD, _GREEN)
        bm_col = _c(f"  {bmode:<7}", _BOLD, _MAGENTA)
        summary = f"  {_c(f'{label:<12}', _BOLD)}  {_c('—', _DIM)}  {desc}"
        _print(_box_row(m_col + bm_col + summary))

    _print(
        _blank(),
        _box_row(_c("  Append 'b' to any mode for binary responses (PDFs, images, etc.)", _DIM)),
        _blank(),
        _box_sep(),

        # ── Extra kwargs ────────────────────────────────────────────────────
        _section("Extra kwargs"),
        _blank(),
        _row("mode",       "str   — Caching mode. See table above."),
        _row("filepath",   "str|Path — Cache path (implies mode='w' if omitted)"),
        _row("conditions", "list[callable] — Live response validators"),
        _blank(),
        _box_sep(),

        # ── Instance docs pointer ───────────────────────────────────────────
        _section("More detail"),
        _blank(),
        _box_row("  After creating a SmartSession instance, call:"),
        _blank(),
        _box_row(_c("      sess.docs              ", _GREEN) +
                 _c("# full per-instance documentation", _DIM)),
        _box_row(_c("      sess.supported          ", _GREEN) +
                 _c("# verbs / methods of the wrapped session", _DIM)),
        _blank(),
        _box_bottom(),
        "",
    )


# ---------------------------------------------------------------------------
# Instance-level docs  (sess.docs)
# ---------------------------------------------------------------------------

def session_docs(instance: "SmartSession") -> None:
    """Print full documentation scoped to this SmartSession instance."""

    # Pull internals from SmartSession __slots__
    session  = object.__getattribute__(instance, "_session")
    req_attr = object.__getattribute__(instance, "_req_attr")
    debug    = object.__getattribute__(instance, "_debug")

    session_type = type(session).__name__
    session_mod  = type(session).__module__ or "unknown"

    _print(
        "",
        _box_top(),
        _box_row(_c("  SmartSession — Instance Documentation", _BOLD, _WHITE)),
        _box_sep(),

        # ── Wrapped session ──────────────────────────────────────────────────
        _section("Wrapped session"),
        _blank(),
        _row("Type",       f"{session_type}  ({session_mod})"),
        _row("Dispatch",   f".{req_attr}()"),
        _row("Debug mode", str(debug)),
        _blank(),
        _box_sep(),

        # ── Mode reference ───────────────────────────────────────────────────
        _section("Mode reference"),
        _blank(),
        _box_row(_c("  All modes are case-insensitive.  'R' == 'r'.", _DIM)),
        _blank(),
    )

    for mode, bmode, label, desc in _MODES:
        m    = _c(f"{mode:<4}", _BOLD, _GREEN)
        bm   = _c(f"{bmode:<5}", _BOLD, _MAGENTA)
        lbl  = _c(f"{label:<12}", _BOLD)
        _print(_box_row(f"  {m}  {bm}  {lbl}  —  {desc}"))

    _print(
        _blank(),
        _box_row("  Decision guide:"),
        _blank(),
        _box_row(_c("    Need fresh data every run?   →  'w'  / 'wb'", _GREEN)),
        _box_row(_c("    Fetch once, reuse forever?   →  'r'  / 'rb'", _GREEN)),
        _box_row(_c("    Offline / no network?        →  'rr' / 'rrb'", _GREEN)),
        _blank(),
        _box_sep(),

        # ── filepath rules ───────────────────────────────────────────────────
        _section("filepath rules"),
        _blank(),
        _box_row("  • Required when mode is set."),
        _box_row("  • Must include a file extension — bare paths fail."),
        _box_row("  • Cannot point to a directory."),
        _box_row("  • Parent directories are created automatically."),
        _box_row("  • Tilde (~) is expanded to the home directory."),
        _blank(),
        _box_row(_c("  Supported extensions:", _BOLD)),
        _box_row(f"  {_EXTENSIONS}"),
        _blank(),
        _box_row(_c("  Examples:", _BOLD)),
        _box_row(_c("    mode='r',  filepath='cache/page.html'", _GREEN)),
        _box_row(_c("    mode='rb', filepath='D:/docs/deed.pdf'", _GREEN)),
        _box_row(_c("    mode='w',  filepath=Path('~/data.json')", _GREEN)),
        _blank(),
        _box_sep(),

        # ── conditions ───────────────────────────────────────────────────────
        _section("conditions"),
        _blank(),
        _box_row("  A list of callables, each receiving the live Response object."),
        _box_row("  All must return truthy — otherwise ValueError is raised,"),
        _box_row("  and nothing is written to disk."),
        _blank(),
        _box_row("  Conditions run ONLY on live responses — never on cache hits."),
        _blank(),
        _box_row(_c("  Examples:", _BOLD)),
        _blank(),
        _box_row(_c("    # Basic status guard (always include this)", _DIM)),
        _box_row(_c("    conditions=[lambda r: r.status_code == 200]", _GREEN)),
        _blank(),
        _box_row(_c("    # Multiple guards", _DIM)),
        _box_row(_c("    conditions=[", _GREEN)),
        _box_row(_c("        lambda r: r.status_code == 200,", _GREEN)),
        _box_row(_c("        lambda r: 'error' not in r.text.lower(),", _GREEN)),
        _box_row(_c("        lambda r: len(r.content) > 512,", _GREEN)),
        _box_row(_c("    ]", _GREEN)),
        _blank(),
        _box_row(_c("    # Named function (error message shows source code)", _DIM)),
        _box_row(_c("    def has_records(resp):", _GREEN)),
        _box_row(_c("        return resp.json().get('total_count', 0) > 0", _GREEN)),
        _box_row(_c("    conditions=[has_records]", _GREEN)),
        _blank(),
        _box_sep(),

        # ── Full example ─────────────────────────────────────────────────────
        _section("Full example"),
        _blank(),
        _box_row(_c("    resp = sess.get(", _GREEN)),
        _box_row(_c("        'https://county.gov/property/12345',", _GREEN)),
        _box_row(_c("        mode='r',", _GREEN)),
        _box_row(_c("        filepath='cache/property_12345.html',", _GREEN)),
        _box_row(_c("        conditions=[lambda r: r.status_code == 200],", _GREEN)),
        _box_row(_c("    )", _GREEN)),
        _blank(),
        _box_row(_c("    # First run  → hits network, writes cache file", _DIM)),
        _box_row(_c("    # Second run → reads from disk, zero HTTP calls", _DIM)),
        _blank(),
        _box_bottom(),
        "",
    )
