import json
import os
import threading

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)

_locks = {}
_locks_guard = threading.Lock()


def _get_lock(key):
    with _locks_guard:
        if key not in _locks:
            _locks[key] = threading.Lock()
        return _locks[key]


def _path(key):
    safe = "".join(c for c in str(key) if c.isalnum() or c in ("-", "_"))
    return os.path.join(DATA_DIR, f"{safe}.json")


def load(key, default=None):
    """Đọc lịch sử raw JSON theo tên game (mặc định trả về list rỗng)."""
    p = _path(key)
    lock = _get_lock(key)
    with lock:
        if not os.path.exists(p):
            return [] if default is None else default
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else ([] if default is None else default)
        except Exception:
            return [] if default is None else default


def save(key, data):
    """Ghi lịch sử raw JSON vào thư mục data/ một cách an toàn (atomic replace)."""
    p = _path(key)
    tmp = f"{p}.tmp"
    lock = _get_lock(key)
    with lock:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)


def list_all_keys():
    """Liệt kê tất cả file JSON đã lưu trong data/."""
    if not os.path.exists(DATA_DIR):
        return []
    return sorted(
        f[:-5] for f in os.listdir(DATA_DIR)
        if f.endswith(".json") and not f.endswith(".tmp")
    )


def load_all_raw():
    """Gộp toàn bộ dữ liệu raw của tất cả game theo tên key riêng biệt."""
    return {k: load(k) for k in list_all_keys()}
