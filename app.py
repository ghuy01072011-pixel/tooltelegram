"""
app.py — Chạy toàn bộ API + Giao diện HTML (index.html) trong cùng 1 thư mục.
Chạy: python3 app.py
Mở trình duyệt: http://127.0.0.1:5000
"""
import os
import logging
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

import storage
import algo
import lc79
import betvip
import xocdia88
import son789
import max789
import rikvip
import sao789
import hitclub
import b52
import sumclub
import luck8

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=BASE_DIR)
CORS(app)

GAME_MODULES = {
    "lc79": lc79,
    "betvip": betvip,
    "xocdia88": xocdia88,
    "son789": son789,
    "max789": max789,
    "rikvip": rikvip,
    "sao789": sao789,
    "hitclub": hitclub,
    "b52": b52,
    "sumclub": sumclub,
    "luck8": luck8,
}

# Ánh xạ alias tên trên giao diện -> key file trong data/
KEY_ALIAS = {
    "lc79bet-tx": "lc79-tx",
    "lc79bet-txmd5": "lc79-md5",
    "lc79bet-md5": "lc79-md5",
    "lc79-txmd5": "lc79-md5",
    "betvip-txmd5": "betvip-md5",
    "xocdia88-txmd5": "xocdia88-md5",
    "son789-txmd5": "son789-tx",
    "max789-txmd5": "max789-md5",
    "rikvip-txmd5": "rikvip-md5",
    "sao789-txmd5": "sao789-md5",
    "hitclub-txmd5": "hitclub-md5",
    "b52club-tx": "b52-tx",
    "b52club-md5": "b52-md5",
    "b52club-txmd5": "b52-md5",
    "b52club-sicbo": "b52-sicbo",
    "sumclub-txmd5": "sumclub-md5",
    "luck8-tx": "luck8-taixiu",
    "luck8-txmd5": "luck8-taixiumd5",
    "luck8-md5": "luck8-taixiumd5",
}

for name, mod in GAME_MODULES.items():
    app.register_blueprint(mod.bp)


def _resolve_key(game, table):
    raw_key = f"{game.lower()}-{table.lower()}"
    return KEY_ALIAS.get(raw_key, raw_key)


def _split_key(key):
    if "-" in key:
        g, t = key.split("-", 1)
        return g, t
    return key, "tx"


@app.route("/", methods=["GET"])
def home_ui():
    """Mở trực tiếp giao diện HTML gộp."""
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/api/info", methods=["GET"])
def api_info():
    return jsonify({
        "service": "API Hub — Raw + Lịch sử + Dự đoán (algo.py)",
        "games": list(GAME_MODULES.keys()),
        "data_keys": storage.list_all_keys(),
        "endpoints": {
            "raw_all": "/api/all/raw",
            "raw_one": "/api/raw/<game>/<table>",
            "history_all": "/api/all/history?limit=10",
            "history_one": "/api/<game>/<table>?limit=10",
            "predict_all": "/api/all/predict",
            "predict_one": "/api/predict/<game>/<table>"
        }
    })


@app.route("/api/all/raw", methods=["GET"])
def api_all_raw():
    return jsonify(storage.load_all_raw())


@app.route("/api/raw/<game>/<table>", methods=["GET"])
def api_raw_one(game, table):
    key = _resolve_key(game, table)
    data = storage.load(key)
    return jsonify({"key": key, "total": len(data), "raw": data})


@app.route("/api/all/history", methods=["GET"])
def api_all_history():
    limit = max(1, min(request.args.get("limit", 10, type=int), 100))
    all_raw = storage.load_all_raw()
    return jsonify({k: algo.format_simple_history(h, limit=limit) for k, h in all_raw.items()})


@app.route("/api/history/<game>/<table>", methods=["GET"])
@app.route("/api/<game>/<table>", methods=["GET"])
def api_history_one(game, table):
    limit = max(1, min(request.args.get("limit", 10, type=int), 100))
    key = _resolve_key(game, table)
    hist = storage.load(key)
    return jsonify(algo.format_simple_history(hist, limit=limit))


@app.route("/api/all/predict", methods=["GET"])
def api_all_predict():
    all_raw = storage.load_all_raw()
    out = {}
    for key, hist in all_raw.items():
        g, t = _split_key(key)
        out[key] = algo.predict(hist, game_name=g, table_name=t)
    return jsonify(out)


@app.route("/api/predict/<game>/<table>", methods=["GET"])
def api_predict_one(game, table):
    key = _resolve_key(game, table)
    g, t = _split_key(key)
    hist = storage.load(key)
    return jsonify(algo.predict(hist, game_name=g, table_name=t))


def start_all_workers():
    for name, mod in GAME_MODULES.items():
        if hasattr(mod, "start_background"):
            try:
                mod.start_background()
                logger.info(f"✅ Đã khởi động worker: {name}")
            except Exception as e:
                logger.error(f"❌ Lỗi khởi động {name}: {e}")


if __name__ == "__main__":
    start_all_workers()
    port = int(os.getenv("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
