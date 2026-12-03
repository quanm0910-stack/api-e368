import json
import os
import threading
import time
from flask import Flask, jsonify, request
import requests

from thuat_toan_v3 import Tables, analyze, dice_to_total, token_to_result

app = Flask(__name__)

UPSTREAM_URL = os.getenv(
    "UPSTREAM_URL",
    "https://md5.changdelamgica.xyz/api/GetListSoiCau",
)
BEARER_TOKEN = os.getenv(
    "BEARER_TOKEN",
    "uxRAen5AK0aN8FnH9cA9khtYjz8Pvmvoc1ZWwX7LywxyTlpS/4ny8CMs+QUuMGCwQxfTLnLXclNnpxUvVrlx2AvoZVbWUhJYmquWd4/JFAQRiX5NTEoYb6x04U6WdSfhgI5lzy+VN3z1MSP7XbkW6SUx6hBj+4mo",
)

HISTORY_FILE = "predictions_log.json"
LOCK = threading.Lock()

# Lưu các phiên đã dự đoán: { session_id: { ... } }
PREDICTIONS = {}


def load_predictions():
    global PREDICTIONS
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
                PREDICTIONS = {int(k): v for k, v in raw.items()}
        except Exception:
            PREDICTIONS = {}


def save_predictions():
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(PREDICTIONS, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


load_predictions()


def sum_to_side(dice_sum: int) -> str:
    return "T" if int(dice_sum) >= 11 else "X"


def side_to_label(side: str) -> str:
    return "Tài" if side == "T" else ("Xỉu" if side == "X" else None)


def parse_upstream_sessions(raw_data):
    """
    Chuẩn hóa danh sách phiên từ GetListSoiCau theo thứ tự thời gian tăng dần (cũ -> mới)
    để đưa vào thuật toán v3 học tuần tự.
    """
    if isinstance(raw_data, dict) and raw_data.get("Code") == -99:
        raise PermissionError(raw_data.get("Data", "Authorization has been denied"))

    records = raw_data if isinstance(raw_data, list) else raw_data.get("data", [])
    if not isinstance(records, list) or not records:
        raise ValueError("Dữ liệu trả về từ API gốc rỗng hoặc không hợp lệ")

    parsed = []
    for idx, item in enumerate(records):
        if not isinstance(item, dict):
            continue
        sid_raw = (
            item.get("GameSession")
            or item.get("SessionId")
            or item.get("session_id")
            or item.get("id")
            or (idx + 1)
        )
        try:
            sid = int(str(sid_raw).lstrip("#"))
        except ValueError:
            sid = idx + 1

        d1 = item.get("Dice1")
        d2 = item.get("Dice2")
        d3 = item.get("Dice3")
        dice_sum = item.get("DiceSum")

        if dice_sum is None and None not in (d1, d2, d3):
            try:
                dice_sum = int(d1) + int(d2) + int(d3)
            except (TypeError, ValueError):
                dice_sum = None

        if dice_sum is None:
            dice_sum = dice_to_total(item)

        side = None
        if dice_sum is not None:
            side = sum_to_side(int(dice_sum))
        else:
            for k in ("Result", "KetQua", "result", "kq", "tx"):
                if k in item:
                    side = token_to_result(item[k])
                    if side:
                        break

        if side in ("T", "X"):
            dice_str = (
                f"{d1}-{d2}-{d3}"
                if None not in (d1, d2, d3)
                else None
            )
            parsed.append({
                "session": sid,
                "side": side,
                "label": side_to_label(side),
                "sum": int(dice_sum) if dice_sum is not None else None,
                "dice": dice_str,
            })

    # Sắp xếp tăng dần theo mã phiên (cũ -> mới)
    parsed.sort(key=lambda r: r["session"])
    dedup = {}
    for r in parsed:
        dedup[r["session"]] = r
    return [dedup[k] for k in sorted(dedup.keys())]


def fetch_sessions():
    clean_token = BEARER_TOKEN.strip()
    auth_header = (
        clean_token
        if clean_token.lower().startswith("bearer ")
        else f"Bearer {clean_token}"
    )

    headers = {
        "Accept": "application/json, text/javascript, text/plain, */*",
        "Authorization": auth_header,
        "Referer": "https://play.e368.info/",
        "Origin": "https://play.e368.info",
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
        ),
    }

    resp = requests.get(UPSTREAM_URL, headers=headers, timeout=15)
    resp.raise_for_status()
    payload = resp.json()
    return parse_upstream_sessions(payload)


def reconcile_predictions(sessions):
    """Đối chiếu các phiên đã dự đoán với kết quả thật trong lịch sử."""
    actual_by_session = {s["session"]: s for s in sessions}
    changed = False

    with LOCK:
        for sid, rec in PREDICTIONS.items():
            if sid in actual_by_session:
                act = actual_by_session[sid]
                is_hit = (rec["du_doan"] == act["side"])
                new_status = "Đúng" if is_hit else "Sai"
                if (
                    rec.get("trang_thai") != new_status
                    or rec.get("ket_qua_thuc_te") != act["label"]
                ):
                    rec["ket_qua_thuc_te"] = act["label"]
                    rec["du_doan_thuc_te_ky_hieu"] = act["side"]
                    rec["tong_xuc_xac"] = act["sum"]
                    rec["xuc_xac"] = act["dice"]
                    rec["trang_thai"] = new_status
                    changed = True

        if changed:
            save_predictions()


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "service": "MD5 Tai/Xiu v3 API",
        "endpoints": {
            "/api/md5": "Chạy thuật toán v3 dự đoán phiên tiếp theo và ghi nhận phiên dự đoán",
            "/api/thongke": "Thống kê đúng/sai từng phiên đã dự đoán và tỷ lệ chính xác",
            "/health": "Kiểm tra trạng thái server",
        },
    })


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


@app.route("/api/md5", methods=["GET"])
def endpoint_md5():
    try:
        sessions = fetch_sessions()
        reconcile_predictions(sessions)

        seq = [s["side"] for s in sessions]
        totals = [s["sum"] for s in sessions]

        # Học và phân tích bằng thuật toán v3
        tb = Tables()
        res = analyze(seq, totals=totals, model=tb)

        latest = sessions[-1]
        next_session = latest["session"] + 1
        pred_side = res.get("du_doan") or ("T" if res.get("p_tai", 0.5) >= 0.5 else "X")
        pred_label = side_to_label(pred_side)

        with LOCK:
            if next_session not in PREDICTIONS:
                PREDICTIONS[next_session] = {
                    "phien": next_session,
                    "phien_truoc": latest["session"],
                    "du_doan": pred_side,
                    "du_doan_chu": pred_label,
                    "xac_suat": res.get("xac_suat"),
                    "do_tin_cay": res.get("do_tin_cay"),
                    "ket_qua_thuc_te": None,
                    "tong_xuc_xac": None,
                    "xuc_xac": None,
                    "trang_thai": "Đang chờ",
                    "thoi_gian_du_doan": int(time.time()),
                }
                save_predictions()
            else:
                saved = PREDICTIONS[next_session]
                pred_side = saved["du_doan"]
                pred_label = saved["du_doan_chu"]

        return jsonify({
            "ok": True,
            "phien_hien_tai": latest["session"],
            "ket_qua_hien_tai": {
                "ket_qua": latest["label"],
                "ky_hieu": latest["side"],
                "tong": latest["sum"],
                "xuc_xac": latest["dice"],
            },
            "phien_du_doan": next_session,
            "du_doan": pred_label,
            "ky_hieu": pred_side,
            "xac_suat": res.get("xac_suat"),
            "do_tin_cay": res.get("do_tin_cay"),
            "ngoai_mau": res.get("ngoai_mau"),
            "so_phien_da_hoc": len(sessions),
            "cau_nhan_dien": res.get("cau", []),
            "chi_tiet_bo_doan": res.get("chi_tiet", {}),
        })

    except Exception as exc:
        return jsonify({
            "ok": False,
            "error": str(exc),
        }), 502


@app.route("/api/thongke", methods=["GET"])
def endpoint_thongke():
    sync_warning = None
    try:
        sessions = fetch_sessions()
        reconcile_predictions(sessions)
    except Exception as exc:
        sync_warning = str(exc)

    limit = request.args.get("limit", default=100, type=int)
    limit = max(1, min(limit, 1000))

    with LOCK:
        items = sorted(
            PREDICTIONS.values(),
            key=lambda r: int(r["phien"]),
            reverse=True,
        )

    so_dung = sum(1 for r in items if r.get("trang_thai") == "Đúng")
    so_sai = sum(1 for r in items if r.get("trang_thai") == "Sai")
    dang_cho = sum(1 for r in items if r.get("trang_thai") == "Đang chờ")
    da_xet = so_dung + so_sai
    ty_le_dung = round((so_dung / da_xet) * 100, 2) if da_xet > 0 else 0.0

    payload = {
        "ok": True,
        "tong_phien_du_doan": len(items),
        "da_co_ket_qua": da_xet,
        "dang_cho": dang_cho,
        "so_phien_dung": so_dung,
        "so_phien_sai": so_sai,
        "ty_le_dung": f"{ty_le_dung}%",
        "danh_sach_phien": items[:limit],
    }
    if sync_warning:
        payload["sync_warning"] = sync_warning

    return jsonify(payload)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
