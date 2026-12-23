from storage import load, save
from flask import Blueprint, jsonify
import requests
import threading
import time
import logging
from datetime import datetime

CAU_LEN = 15


def to_tx(ket_qua):
    if not ket_qua:
        return "?"
    k = str(ket_qua).strip().lower()
    if "tà" in k or "tai" in k:
        return "T"
    if "xỉ" in k or "xiu" in k or "bão" in k or "bao" in k:
        return "X"
    return "?"


def build_cau(history):
    seq = "".join(to_tx(e.get("ket_qua")) for e in (history or [])[:CAU_LEN])
    return seq[::-1]


def _st(v):
    return None if v is None else str(v)


def latest_payload(latest, cau):
    xuc = latest.get("xuc_xac") or []
    d1 = xuc[0] if len(xuc) > 0 else None
    d2 = xuc[1] if len(xuc) > 1 else None
    d3 = xuc[2] if len(xuc) > 2 else None
    dice = None if (d1 is None or d2 is None or d3 is None) else f"{d1}-{d2}-{d3}"
    return {
        "phien": latest.get("phien"),
        "dice1": _st(d1),
        "dice2": _st(d2),
        "dice3": _st(d3),
        "dice": dice,
        "tong": _st(latest.get("tong")),
        "ket_qua": latest.get("ket_qua"),
        "cau": cau,
        "last_update": latest.get("last_update"),
    }


def decorate_history(history, limit=None):
    target = (history or [])[:limit] if limit else (history or [])
    result = []
    for i, e in enumerate(target):
        window = "".join(to_tx(x.get("ket_qua")) for x in (history or [])[i:i + CAU_LEN])
        xuc = e.get("xuc_xac") or []
        d1 = xuc[0] if len(xuc) > 0 else None
        d2 = xuc[1] if len(xuc) > 1 else None
        d3 = xuc[2] if len(xuc) > 2 else None
        dice = None if (d1 is None or d2 is None or d3 is None) else f"{d1}-{d2}-{d3}"
        row = {
            "phien": e.get("phien"),
            "dice1": _st(d1),
            "dice2": _st(d2),
            "dice3": _st(d3),
            "dice": dice,
            "tong": _st(e.get("tong")),
            "ket_qua": e.get("ket_qua"),
            "cau": window[::-1],
        }
        if e.get("last_update") is not None:
            row["last_update"] = e.get("last_update")
        result.append(row)
    return result


bp = Blueprint('gamebetvip', __name__)
logger = logging.getLogger(__name__)

POLL_INTERVAL = 5
MAX_HISTORY = 100

API_URLS = {
    'tx': 'https://wtx.macminim6.online/v1/tx/sessions',
    'md5': 'https://wtxmd52.macminim6.online/v1/txmd5/sessions'
}

latest_result = {"ket_qua": None, "last_update": None, "phien": None, "tong": None, "xuc_xac": [None, None, None]}
latest_result_md5 = {"ket_qua": None, "last_update": None, "phien": None, "tong": None, "xuc_xac": [None, None, None]}
tx_history = []
md5_history = []
last_session = {'tx': None, 'md5': None}


def parse_lines(data):
    items = data.get("list") or []
    items = sorted(items, key=lambda x: x.get("id") or 0)
    return [{
        "session": item.get("id"),
        "dice": item.get("dices", []),
        "total": item.get("point"),
        "result": item.get("resultTruyenThong")
    } for item in items if item.get("dices")]


def to_entry(record):
    dice = record["dice"]
    total = record["total"] or sum(dice)
    return {
        "phien": record["session"],
        "xuc_xac": list(dice[:3]) + [None] * (3 - len(dice[:3])),
        "tong": total,
        "ket_qua": 'Tài' if record["result"] == 'TAI' else 'Xỉu'
    }


def update_store(store, entry, tag, history=None):
    store.clear()
    store.update({
        "ket_qua": entry["ket_qua"],
        "last_update": datetime.now().isoformat(),
        "phien": entry["phien"],
        "tong": entry["tong"],
        "xuc_xac": entry["xuc_xac"]
    })
    logger.info(f"[BETVIP {tag}] phiên {store['phien']} -> {store['ket_qua']} | cau={build_cau(history or [])}")


def fetch_and_process(gid, store, history, file_key):
    global last_session
    try:
        response = requests.get(API_URLS[gid], timeout=10)
        response.raise_for_status()
        records = parse_lines(response.json())
        if not records:
            return
        latest = records[-1]
        current = last_session[gid]
        tag = 'MD5' if gid == 'md5' else 'TX'
        if current is None:
            history.clear()
            for r in records[-MAX_HISTORY:]:
                entry = to_entry(r)
                entry["timestamp"] = datetime.now().isoformat()
                history.append(entry)
            history.reverse()
            last_session[gid] = latest["session"]
            update_store(store, to_entry(latest), tag, history)
        elif latest["session"] > current:
            for r in [r for r in records if r["session"] > current]:
                entry = to_entry(r)
                entry["timestamp"] = datetime.now().isoformat()
                history.insert(0, entry)
            if len(history) > MAX_HISTORY:
                del history[MAX_HISTORY:]
            last_session[gid] = latest["session"]
            update_store(store, to_entry(latest), tag, history)
        save(file_key, history)
    except Exception as e:
        logger.error(f"[BETVIP {gid}] lỗi: {e}")


def start_background():
    global tx_history, md5_history
    tx_history = load('betvip-tx')
    md5_history = load('betvip-md5')

    def poll_loop(gid, store, history, file_key):
        while True:
            fetch_and_process(gid, store, history, file_key)
            time.sleep(POLL_INTERVAL)

    threading.Thread(target=poll_loop, args=('tx', latest_result, tx_history, 'betvip-tx'), daemon=True).start()
    threading.Thread(target=poll_loop, args=('md5', latest_result_md5, md5_history, 'betvip-md5'), daemon=True).start()


@bp.route("/betvip/api/tx", methods=['GET'])
def get_tx():
    return jsonify(latest_payload(latest_result, build_cau(tx_history)))


@bp.route("/betvip/api/md5", methods=['GET'])
def get_md5():
    return jsonify(latest_payload(latest_result_md5, build_cau(md5_history)))


@bp.route("/betvip/api/tx/history", methods=['GET'])
def get_tx_history():
    return jsonify({"history": decorate_history(tx_history), "total": len(tx_history)})


@bp.route("/betvip/api/tx/history/<int:n>", methods=['GET'])
def get_tx_history_n(n):
    return jsonify({"history": decorate_history(tx_history, max(1, n)), "total": len(tx_history)})


@bp.route("/betvip/api/md5/history", methods=['GET'])
def get_md5_history():
    return jsonify({"history": decorate_history(md5_history), "total": len(md5_history)})


@bp.route("/betvip/api/md5/history/<int:n>", methods=['GET'])
def get_md5_history_n(n):
    return jsonify({"history": decorate_history(md5_history, max(1, n)), "total": len(md5_history)})
