from __future__ import annotations
import datetime, hashlib, html, json, os, re, socket, subprocess, sys, unicodedata
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Union
from dotenv import load_dotenv
from loguru import logger
from pymongo import MongoClient
from pymongo.collection import Collection
from pymongo.errors import DuplicateKeyError

__all__ = ["insert_to_db", "get_local_ip", "mount_path"]

REQUIRED = {"FEED", "MONGO_URI", "MONGO_DB"}

# ── Type-declared but not yet assigned ──────────────────
MONGO_URI: str
FEED:      str
MONGO_DB:  str
client:    MongoClient
db:        Any
_config_loaded: bool = False

def load_config() -> dict:
    path = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "config.py")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"config.py not found at: {path}")
    _cfg: dict = {}
    exec(open(path).read(), _cfg)
    missing = REQUIRED - _cfg.keys()
    if missing:
        raise ValueError(f"config.py missing: {', '.join(missing)}")
    return _cfg

def _ensure_config() -> None:
    global MONGO_URI, FEED, MONGO_DB, client, db, _config_loaded
    if _config_loaded:
        return
    cfg      = load_config()
    MONGO_URI = cfg["MONGO_URI"]
    MONGO_URI = cfg["MONGO_URI"]
    FEED      = cfg["FEED"]
    MONGO_DB  = cfg["MONGO_DB"]
    client    = MongoClient(MONGO_URI)
    db        = client[MONGO_DB]
    _config_loaded = True

LOG_FMT = "<level>[{level:^7}]{file} {message}</level>"
logger.remove()
logger.level("DEBUG", color="<cyan>")
logger.level("INFO", color="<white>")
logger.level("SUCCESS", color="<green>")
logger.level("WARNING", color="<yellow>")
logger.level("ERROR", color="<red>")
logger.add(sys.stderr, format=LOG_FMT, colorize=True, level="DEBUG")
logger.add(
    f"process.log",
    format=LOG_FMT,
    colorize=False,
    rotation="200 MB",
    retention="2 days",
    level="DEBUG",
    enqueue=True,
)

# ─────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────
# Load .env file from project root
env_path = Path(__file__).parent / ".env"
load_dotenv(dotenv_path=env_path, override=False)
class ConfigError(Exception):
    pass
def get_env(key: str, required: bool = True, default=None):
    value = os.getenv(key, default)
    if required and value is None:
        raise ConfigError(f"Missing required environment variable: {key}")
    return value


SPARSITY_THRESHOLD = 0.55
# ─────────────────────────────────────────────
# MODULE-LEVEL COMPILED REGEX (once, not per call)
# ─────────────────────────────────────────────
_CLEANR = re.compile(r"<.*?>|&([a-z0-9]+|#x[0-9]{1,6}|#x[0-9a-f]{1,6});|[\t\n\r]")
_WHITESPACE = re.compile(r"\s+")
_SAFE_KEY = re.compile(r"[^a-z0-9_]")


# ─────────────────────────────────────────────
# NETWORK UTILS
# ─────────────────────────────────────────────
def mount_path(path: str, user: str = "admin", pwd: str = "MyPassword123") -> None:
    """Mount a UNC network share using net use."""
    p = PureWindowsPath(path)
    # \\host\share is always parts[0] + parts[1] for UNC paths
    if not path.startswith("\\\\"):
        raise ValueError(f"Expected UNC path, got: {path}")
    share = "\\\\" + p.parts[1] + "\\" + p.parts[2]
    subprocess.run(["net", "use", share, f"/user:{user}", pwd], check=True)


@lru_cache(maxsize=1)
def get_local_ip() -> str:
    hostname = socket.gethostname()
    addresses = socket.gethostbyname_ex(hostname)[2]
    private_prefixes = ("192.168.", "10.", "172.")
    for ip in addresses:
        if any(ip.startswith(prefix) for prefix in private_prefixes):
            return ip
    return "127.0.0.1"  # fallback instead of silent None


# ─────────────────────────────────────────────
# VALIDATION
# ─────────────────────────────────────────────
def is_valid_page_save(data: Dict[str, Any], input_field: str, page_save: str) -> str:
    if not input_field:
        return "missing input_field"

    if not isinstance(page_save, str) or not page_save.strip():
        return "empty"

    if (
        page_save.startswith("\\\\")
        or re.match(r"^[A-Za-z]:\\", page_save)
        or "\\" in page_save
    ):
        return "invalid_path"

    check = page_save.replace(".html", "").replace(".json", "")
    input_str = str(input_field)

    if input_str in check or input_str.replace(".", "_") in check:
        return "valid"
    return "page_save does not match input_field"


# ─────────────────────────────────────────────
# TEXT CLEANING
# ─────────────────────────────────────────────
_HTML_ENTITIES = {
    r"&gt;": ">",
    r"&lt;": "<",
    r"&amp;": "&",
    r"&nbsp;": " ",
    r"": "",
    r"[\r\n\t]+": " ",
}


def _text_cleaner(text: str) -> str:
    decoded = html.unescape(text.encode("utf-8", "ignore").decode("utf-8"))
    no_tags = _CLEANR.sub("", decoded)
    collapsed = _WHITESPACE.sub(" ", no_tags)
    return (
        unicodedata.normalize("NFKD", collapsed.strip())
        .encode("utf_8_sig", "ignore")
        .decode("utf_8_sig")
    )


def _clean_string(text: str) -> str:
    if not text:
        return ""
    if not isinstance(text, str):
        text = str(text)

    for pat, repl in _HTML_ENTITIES.items():
        text = re.sub(pat, repl, text, flags=re.IGNORECASE)

    text = re.sub(r"<script[^>]*>[\w\W]*?</script>", " ", text, flags=re.IGNORECASE)
    text = re.sub(
        r"\* style specs start[^>]*>[\w\W]*?style specs end *",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<style[^>]*>[\w\W]*?</style>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<!--[\w\W]*?-->", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = _WHITESPACE.sub(" ", text)
    return _text_cleaner(text).strip()


def _clean_key(key: Any) -> str:
    if not isinstance(key, str):
        key = str(key)
    key = key.encode("utf-8", "ignore").decode("utf-8")
    key = key.lower().replace(" ", "_")
    return _SAFE_KEY.sub("", key)


def _clean_value(value: Any) -> Any:
    if isinstance(value, str):
        return _clean_string(value)
    if isinstance(value, dict):
        return clean_dict(value)
    if isinstance(value, list):
        return [
            _clean_value(item)
            for item in value
            if not (isinstance(item, str) and not item.strip())
        ]
    return value


def clean_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """Clean all keys and values in a dictionary recursively."""
    if not isinstance(data, dict):
        raise ValueError("Input must be dict")
    return {_clean_key(k): _clean_value(v) for k, v in data.items()}


# ─────────────────────────────────────────────
# DB INSERT
# ─────────────────────────────────────────────
def insert_to_db(
    data: Union[Dict[str, Any], List[Dict[str, Any]]],
    output_col: Union[Collection, str],
    input_field: str,
    page_save: str,
    feed: str | None = None,   # ← static-analysis-safe
    **kwargs: Any,
) -> bool:
    _ensure_config()
    if feed is None:
        feed = FEED
    """
    
    Insert one or more records into MongoDB.
    feed is now an explicit param — no globals dependency.
    """
    # Resolve collection
    if isinstance(output_col, str):
        col_name = f"{feed}_{output_col}"
        col = db[col_name]
    else:
        col = output_col
    table_name = col.name
    records = data if isinstance(data, list) else [data]
    success = False



    for idx, raw_record in enumerate(records, start=1):
        if not isinstance(raw_record, dict) or not raw_record:
            continue
        try:
            # --- Sparsity check ---
            total_keys = len(raw_record)
            if total_keys > 0:
                empty_vals = sum(
                    1 for v in raw_record.values() if v in (None, "", [], {})
                )
                sparsity = empty_vals / total_keys
                if 0.9 > sparsity > SPARSITY_THRESHOLD:
                    logger.warning(
                        f"Sparse data [{table_name}][{input_field}]: {sparsity:.0%} empty"
                    )
                elif sparsity > 0.9:
                    logger.error(
                        f"{sparsity:.0%} Sparse data found. skipping [{table_name}][{input_field}]"
                    )
                    continue

            # --- Split flat vs nested ---
            main_doc, nested_payloads = {}, []
            for k, v in raw_record.items():
                if isinstance(v, (list, dict)) and any(
                    isinstance(i, dict) for i in (v if isinstance(v, list) else [v])
                ):
                    nested_payloads.append((k, v))
                else:
                    main_doc[k] = v

            # --- Build document ---
            reason = is_valid_page_save(main_doc, input_field, page_save)
            if  reason != "valid":
                logger.error(f"Skipping insert — invalid page_save [{reason}]: input_field='{input_field}' page_save='{page_save}'")
                return False
            doc = clean_dict(main_doc)
            doc.update(kwargs)
            doc["input_field"] = input_field
            doc["page_save"] = page_save
            doc = {k: str(v) for k, v in doc.items()}

            # Deterministic ID
            doc["_id"] = hashlib.md5(
                json.dumps(doc, sort_keys=True, default=str).encode()
            ).hexdigest()
            # Consistent field ordering
            ordered_doc = {"input_field": doc["input_field"]}
            for k, v in doc.items():
                if k not in ("input_field", "page_save", "_id", "_datetime", "_ip"):
                    ordered_doc[k] = v
            ordered_doc["_id"] = doc["_id"]
            ordered_doc["page_save"] = doc["page_save"]
            ordered_doc["_datetime"] = datetime.datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            ordered_doc["_ip"] = get_local_ip()  # cached — no socket call per insert
            try:
                col.insert_one(ordered_doc)
                logger.success(f"Inserted <{table_name}>[{input_field}]")
                success = True
            except DuplicateKeyError:
                logger.warning(f"Duplicate <{table_name}>[{input_field}]")
                success = True
            # Recurse into nested
            for sub_table, sub_data in nested_payloads:
                insert_to_db(
                    sub_data, sub_table, input_field, page_save, feed=feed, **kwargs
                )
        except Exception:
            logger.exception(f"Failure in {table_name} at row {idx}")
    return success
