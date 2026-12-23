"""
algo.py — Thuật toán thống kê & phân tích chuỗi cầu Tài/Xỉu (chỉ mang tính tham khảo).
Hoạt động trên lịch sử raw (mới nhất ở index 0).
"""
from collections import Counter

CAU_LEN = 15


def to_tx(ket_qua):
    if not ket_qua:
        return None
    k = str(ket_qua).strip().lower()
    if "tà" in k or "tai" in k:
        return "T"
    if "xỉ" in k or "xiu" in k or "bão" in k or "bao" in k:
        return "X"
    return None


def extract_seq(history, max_len=100):
    """Trả về chuỗi T/X theo thứ tự cũ -> mới."""
    items = []
    for e in (history or [])[:max_len]:
        if not isinstance(e, dict):
            continue
        c = to_tx(e.get("ket_qua"))
        if c:
            items.append(c)
    items.reverse()
    return "".join(items)


def _format_xuc_xac(e):
    xuc = e.get("xuc_xac")
    if isinstance(xuc, list) and len(xuc) >= 3 and all(x is not None for x in xuc[:3]):
        d1, d2, d3 = xuc[0], xuc[1], xuc[2]
        tong = e.get("tong")
        if tong is None:
            try:
                tong = int(d1) + int(d2) + int(d3)
            except Exception:
                tong = "?"
        return f"{d1} + {d2} + {d3} = {tong}"
    return None


def format_simple_history(history, limit=10):
    """Chuyển raw history sang định dạng gọn:
    [{"phien": ..., "xuc_xac": "2 + 4 + 1 = 7", "ket_qua": "Xỉu"}, ...]
    """
    out = []
    for e in (history or [])[:limit]:
        if not isinstance(e, dict):
            continue
        row = {
            "phien": e.get("phien"),
            "xuc_xac": _format_xuc_xac(e),
            "ket_qua": e.get("ket_qua"),
        }
        out.append(row)
    return out


def _detect_pattern(seq):
    """Nhận diện cầu cơ bản từ cuối chuỗi (mới nhất)."""
    if len(seq) < 4:
        return None, None, 0.0

    # Đếm bệt ở cuối
    last = seq[-1]
    streak = 1
    for ch in reversed(seq[:-1]):
        if ch == last:
            streak += 1
        else:
            break

    if streak >= 4:
        # Bệt dài: nhẹ nghiêng theo cầu bệt (có giảm trọng số khi quá dài)
        conf = 0.56 if streak <= 6 else 0.52
        return last, f"Cầu bệt {last} ({streak} phiên)", conf

    tail4 = seq[-4:]
    if tail4 in ("TXTX", "XTXT"):
        nxt = "T" if tail4[-1] == "X" else "X"
        return nxt, "Cầu đảo 1-1", 0.58

    if len(seq) >= 6:
        tail6 = seq[-6:]
        if tail6 in ("TTXXTT", "XXTTXX"):
            nxt = "X" if tail6[-1] == "T" else "T"
            return nxt, "Cầu 2-2", 0.56

    return None, None, 0.0


def _markov_score(seq, order=2):
    """Tính xác suất chuyển trạng thái bậc `order` (có smoothing Laplace)."""
    if len(seq) <= order:
        return 0.5
    key = seq[-order:]
    counts = Counter()
    for i in range(len(seq) - order):
        if seq[i:i + order] == key:
            counts[seq[i + order]] += 1
    t = counts["T"] + 1
    x = counts["X"] + 1
    return t / (t + x)


def predict(history, game_name=None, table_name=None):
    """Dự đoán phiên tiếp theo dựa trên thống kê chuỗi T/X (tham khảo)."""
    seq = extract_seq(history, max_len=100)
    cau = seq[-CAU_LEN:]
    last_phien = history[0].get("phien") if history else None
    try:
        next_phien = int(last_phien) + 1 if last_phien is not None else None
    except (TypeError, ValueError):
        next_phien = None

    if len(seq) < 5:
        return {
            "game": game_name,
            "ban": table_name,
            "phien_hien_tai": last_phien,
            "phien_du_doan": next_phien,
            "cau": cau,
            "du_doan": "Chưa đủ dữ liệu",
            "ty_le_tai": 50.0,
            "ty_le_xiu": 50.0,
            "do_tin_cay": 0.0,
            "mau_cau": "Cần tối thiểu 5 phiên",
            "so_phien_phan_tich": len(seq),
            "note": "Chỉ mang tính thống kê tham khảo"
        }

    # 1. Tần suất ngắn hạn (15 phiên gần nhất)
    short = seq[-15:]
    freq_tai = short.count("T") / len(short)

    # 2. Markov bậc 2 & bậc 3
    p_m2 = _markov_score(seq, order=2)
    p_m3 = _markov_score(seq, order=3)

    # 3. Nhận diện mẫu cầu
    pat_pick, pat_name, pat_conf = _detect_pattern(seq)
    if pat_pick == "T":
        p_pat = pat_conf
    elif pat_pick == "X":
        p_pat = 1.0 - pat_conf
    else:
        p_pat = 0.5
        pat_name = "Cầu hỗn hợp (Markov + Tần suất)"

    # Trọng số tổng hợp
    # Nếu ngắn hạn lệch mạnh về 1 bên, hơi cân bằng hồi quy về 50%
    p_tai = 0.35 * p_m2 + 0.25 * p_m3 + 0.25 * p_pat + 0.15 * (1.0 - freq_tai)
    p_tai = max(0.35, min(0.65, p_tai))
    p_xiu = 1.0 - p_tai

    pick = "Tài" if p_tai >= 0.5 else "Xỉu"
    confidence = round(max(p_tai, p_xiu) * 100, 1)

    return {
        "game": game_name,
        "ban": table_name,
        "phien_hien_tai": last_phien,
        "phien_du_doan": next_phien,
        "cau": cau,
        "du_doan": pick,
        "ty_le_tai": round(p_tai * 100, 1),
        "ty_le_xiu": round(p_xiu * 100, 1),
        "do_tin_cay": confidence,
        "mau_cau": pat_name,
        "so_phien_phan_tich": len(seq),
        "note": "Chỉ mang tính thống kê tham khảo"
    }
