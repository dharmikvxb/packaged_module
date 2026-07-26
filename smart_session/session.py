from functools import wraps
import inspect
import types
from typing import Generic, Type, TypeVar, Union
from ._core import handle_request

# Known "request dispatcher" method names across different libraries
_REQUEST_ALIASES = ("request", "execute_request")

# HTTP verb names to intercept - lowercased for matching
_HTTP_VERBS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})

_PAGESAVE_CONFIG = {"debug_mode": False}


def _find_request_fn(session):
    """Return the (attr_name, callable) for the session's core dispatch method."""
    for name in _REQUEST_ALIASES:
        fn = getattr(session, name, None)
        if callable(fn):
            return name, fn
    return None, None


def _signature_with_cache_kwargs(fn):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return None

    existing = set(sig.parameters)
    extras = []
    if "mode" not in existing:
        extras.append(
            inspect.Parameter(
                "mode",
                inspect.Parameter.KEYWORD_ONLY,
                default=None,
            )
        )
    if "filepath" not in existing:
        extras.append(
            inspect.Parameter(
                "filepath",
                inspect.Parameter.KEYWORD_ONLY,
                default=None,
            )
        )
    if "conditions" not in existing:
        extras.append(
            inspect.Parameter(
                "conditions",
                inspect.Parameter.KEYWORD_ONLY,
                default=None,
            )
        )

    if not extras:
        return sig

    params = list(sig.parameters.values())
    insert_at = len(params)
    for idx, param in enumerate(params):
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            insert_at = idx
            break

    return sig.replace(parameters=params[:insert_at] + extras + params[insert_at:])


def _apply_cache_signature(fn):
    sig = _signature_with_cache_kwargs(fn)
    if sig is not None:
        fn.__signature__ = sig


def _patch_library_request(cls, req_attr, lib_name):
    original = getattr(cls, req_attr, None)
    if not callable(original):
        return False

    if getattr(original, "_smart_pagesave_wrapped", False):
        return False

    if inspect.iscoroutinefunction(original):
        return False

    @wraps(original)
    def _smart_pagesave_request(self, method, url, *args, **kwargs):
        def _orig(call_method, call_url, **call_kwargs):
            return original(self, call_method, call_url, *args, **call_kwargs)

        try:
            return handle_request(
                _orig,
                _PAGESAVE_CONFIG["debug_mode"],
                method,
                url,
                kwargs,
            )
        except (ValueError, FileNotFoundError) as exc:
            raise type(exc)(str(exc)) from None

    _smart_pagesave_request._smart_pagesave_wrapped = True
    _smart_pagesave_request._smart_pagesave_original = original
    _smart_pagesave_request._smart_pagesave_library = lib_name
    _apply_cache_signature(_smart_pagesave_request)
    setattr(cls, req_attr, _smart_pagesave_request)
    return True


def _patch_available_dispatchers(cls, lib_name, aliases=_REQUEST_ALIASES):
    patched_any = False
    for req_attr in aliases:
        patched_any = _patch_library_request(cls, req_attr, lib_name) or patched_any
        current = getattr(cls, req_attr, None)
        if getattr(current, "_smart_pagesave_wrapped", False):
            patched_any = True
    return patched_any


def _patch_runtime_signatures(obj, names):
    for name in names:
        fn = getattr(obj, name, None)
        if callable(fn):
            _apply_cache_signature(fn)


def smart_pagesave(debug_mode=False):
    """
    Globally patch supported sync HTTP libraries for SmartSession cache kwargs.

    After calling this once, supported libraries accept the same request kwargs
    handled by SmartSession: mode, filepath, and conditions.
    """
    _PAGESAVE_CONFIG["debug_mode"] = bool(debug_mode)
    patched = []

    try:
        import requests

        if _patch_available_dispatchers(requests.sessions.Session, "requests"):
            _patch_runtime_signatures(
                requests.sessions.Session,
                ("request", "get", "post", "put", "patch", "delete", "head", "options"),
            )
            _patch_runtime_signatures(
                requests,
                ("request", "get", "post", "put", "patch", "delete", "head", "options"),
            )
            patched.append("requests")
    except ImportError:
        pass

    try:
        import cloudscraper

        if _patch_available_dispatchers(cloudscraper.CloudScraper, "cloudscraper"):
            _patch_runtime_signatures(
                cloudscraper.CloudScraper,
                ("request", "get", "post", "put", "patch", "delete", "head", "options"),
            )
            patched.append("cloudscraper")
    except ImportError:
        pass

    try:
        from curl_cffi import requests as curl_requests

        if _patch_available_dispatchers(curl_requests.Session, "curl_cffi"):
            _patch_runtime_signatures(
                curl_requests.Session,
                ("request", "get", "post", "put", "patch", "delete", "head", "options"),
            )
            _patch_runtime_signatures(
                curl_requests,
                ("request", "get", "post", "put", "patch", "delete", "head", "options"),
            )
            patched.append("curl_cffi")
    except ImportError:
        pass

    try:
        import httpx

        if _patch_available_dispatchers(httpx.Client, "httpx"):
            _patch_runtime_signatures(
                httpx.Client,
                ("request", "get", "post", "put", "patch", "delete", "head", "options"),
            )
            patched.append("httpx")
    except ImportError:
        pass

    try:
        import tls_client

        if _patch_available_dispatchers(tls_client.Session, "tls_client"):
            _patch_runtime_signatures(
                tls_client.Session,
                ("execute_request", "request", "get", "post", "put", "patch", "delete", "head", "options"),
            )
            patched.append("tls_client")
    except ImportError:
        pass

    return tuple(patched)


T = TypeVar("T")


class SmartSession(Generic[T]):
    """
    Caching/intercepting wrapper for sync HTTP sessions.

    Supports session classes or pre-built objects that expose either
    .request() or .execute_request(), including requests, curl_cffi,
    cloudscraper, tls_client, httpx.Client, and compatible custom clients.

    All public attributes, methods, and properties of the wrapped session are
    proxied through SmartSession.

    Extra kwargs accepted by wrapped request calls:
        mode        "smart" | "fresh" | "offline" | "smartb" | "freshb" | "offlineb"
        filepath    str | Path cache file path
        conditions  list[callable] validators for live responses only

    Notes:
        - If filepath is supplied without mode, mode defaults to "fresh".
        - Live requests return the wrapped client's native response type.
        - Cache hits replay as requests.Response objects.
        - debug_mode=True prints compact summaries for saves and cache loads.
        - .docs and .supported provide runtime documentation helpers.
    """

    __slots__ = ("_session", "_debug", "_req_attr", "_session_dir")

    def __new__(cls, base: Type[T], *args, **kwargs) -> "Union[SmartSession[T], T]":
        return super().__new__(cls)

    def __init__(self, base: Type[T], *args, debug_mode: bool = False, **kwargs):
        object.__setattr__(self, "_debug", debug_mode)

        session: T = base(*args, **kwargs) if isinstance(base, type) else base
        object.__setattr__(self, "_session", session)

        req_attr, orig_fn = _find_request_fn(session)
        if orig_fn is None:
            raise TypeError(
                f"{type(session).__name__!r} has no recognised dispatch method. "
                f"Tried: {_REQUEST_ALIASES}. "
                "Add a .request() shim to your session, or open a PR."
            )
        object.__setattr__(self, "_req_attr", req_attr)

        # Patch the dispatch method.
        if inspect.iscoroutinefunction(orig_fn):
            raise NotImplementedError(
                "Async sessions are not supported yet. "
                "Use a sync session or open a feature request."
            )

        debug = debug_mode

        def _patched_request(_, method, url, **kw):
            try:
                return handle_request(orig_fn, debug, method, url, kw)
            except (ValueError, FileNotFoundError) as exc:
                raise type(exc)(str(exc)) from None

        patched = types.MethodType(_patched_request, session)
        setattr(session, req_attr, patched)

        # Always expose a .request() alias even if the library calls it something else.
        if req_attr != "request":
            setattr(session, "request", patched)

        # Patch HTTP verb shortcuts.
        for verb in dir(session):
            if verb.lower() not in _HTTP_VERBS:
                continue
            if not callable(getattr(session, verb, None)):
                continue

            def _make_verb(v):
                def _verb_method(url, **kw):
                    return session.request(v.upper(), url, **kw)

                _verb_method.__name__ = v
                _verb_method.__qualname__ = f"SmartSession.{v}"
                _verb_method.__doc__ = (
                    f"Send a {v.upper()} request.\n\n"
                    "Supports extra kwargs: mode, filepath, conditions.\n"
                    f"Delegates to {type(session).__name__}.request()."
                )
                return _verb_method

            setattr(session, verb, _make_verb(verb))

        # Cache dir snapshot for __dir__.
        object.__setattr__(self, "_session_dir", frozenset(dir(session)))

    # ------------------------------------------------------------------
    # Properties & Introspection
    # ------------------------------------------------------------------

    @property
    def docs(self):
        """Print full documentation scoped to this SmartSession instance."""
        from ._docs import session_docs

        session_docs(self)

    @property
    def supported(self):
        """
        Print a summary of what the wrapped session exposes.
        Useful for quickly checking what's available when using an unfamiliar library.
        """
        session = object.__getattribute__(self, "_session")
        req_attr = object.__getattribute__(self, "_req_attr")
        session_dir = object.__getattribute__(self, "_session_dir")

        verbs = sorted(
            v
            for v in session_dir
            if v.lower() in _HTTP_VERBS and callable(getattr(session, v, None))
        )
        attrs = sorted(
            a
            for a in session_dir
            if not a.startswith("_") and not callable(getattr(session, a, None))
        )
        methods = sorted(
            m
            for m in session_dir
            if not m.startswith("_")
            and callable(getattr(session, m, None))
            and m.lower() not in _HTTP_VERBS
        )

        lines = [
            f"SmartSession wrapping: {type(session).__name__}",
            f"  Dispatch method : .{req_attr}()",
            f"  HTTP verbs      : {', '.join(f'.{v}()' for v in verbs) or '(none detected)'}",
            f"  Other methods   : {', '.join(f'.{m}()' for m in methods) or '(none)'}",
            f"  Attributes      : {', '.join(attrs) or '(none)'}",
        ]
        print("\n".join(lines))

    # ------------------------------------------------------------------
    # Transparent attribute proxy
    # ------------------------------------------------------------------

    def __getattr__(self, name: str) -> T:
        session = object.__getattribute__(self, "_session")
        try:
            return getattr(session, name)
        except AttributeError:
            raise AttributeError(
                f"{type(session).__name__!r} has no attribute {name!r}"
            ) from None

    def __setattr__(self, name, value):
        if name in SmartSession.__slots__:
            object.__setattr__(self, name, value)
        else:
            setattr(object.__getattribute__(self, "_session"), name, value)

    def __dir__(self):
        own = set(object.__dir__(self))
        session_attrs = object.__getattribute__(self, "_session_dir")
        return sorted(own | session_attrs)

    # ------------------------------------------------------------------
    # Context manager & Repr
    # ------------------------------------------------------------------

    def __enter__(self):
        session = object.__getattribute__(self, "_session")
        if hasattr(session, "__enter__"):
            session.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        session = object.__getattribute__(self, "_session")
        if hasattr(session, "__exit__"):
            return session.__exit__(exc_type, exc_val, exc_tb)
        return False

    def __repr__(self):
        session = object.__getattribute__(self, "_session")
        debug = object.__getattribute__(self, "_debug")
        req_attr = object.__getattribute__(self, "_req_attr")
        return (
            f"SmartSession("
            f"session={type(session).__name__}, "
            f"dispatch={req_attr!r}, "
            f"debug={debug})"
        )
