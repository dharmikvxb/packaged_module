from importlib.metadata import PackageNotFoundError, version as _package_version
from pathlib import Path

from .session import SmartSession
from ._docs import module_info as info

def _fallback_version():
    version_file = Path(__file__).resolve().parent.parent / "version.txt"
    if version_file.exists():
        return version_file.read_text(encoding="utf-8").strip()
    return "0.0.0"


try:
    __version__ = _package_version("smart_session")
except PackageNotFoundError:
    __version__ = _fallback_version()

session_wrapper = SmartSession
smart_session = SmartSession

__description__ = "Universal caching wrapper for any sync HTTP session"
__author__      = "dharmik.vadher@xbyte.io"
__author_email__      = "dharmik.vadher@xbyte.io"
__maintainer__        = "dharmik.vadher@xbyte.io"
__maintainer_email__  = "dharmik.vadher@xbyte.io"

__doc__ = f"""
smart_session v{__version__}
{__description__}

Wrap any sync HTTP session (curl_cffi, requests, cloudscraper, tls_client,
httpx) with transparent disk caching, response validation, and per-request
mode control.

Quick start:
    from smart_session import session_wrapper
    sess = session_wrapper(Session, impersonate="chrome124")
    resp = sess.get(url, mode="r", filepath="cache/page.html")

Full documentation:
    import smart_session; smart_session.info()   # module overview
    sess.docs                                     # instance documentation
"""

__all__ = ["SmartSession", "session_wrapper", "smart_session", "info"]
