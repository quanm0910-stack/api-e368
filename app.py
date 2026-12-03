import json
import os
import threading
import time
from flask import Flask, Response, jsonify, request
import requests

from thuat_toan_v3 import Tables, analyze, dice_to_total, token_to_result

app = Flask(__name__)
app.json.ensure_ascii = False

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
PREDICTIONS = {}


def load_predictions():
    global PREDICTIONS
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
                loaded = {}
                for k, v in raw.items():
                    sid = int(k)
                    # Loại bỏ các bản ghi đánh số thứ tự giả cũ nếu có
                    if sid >= 100000:
                        loaded[sid] = v
                PREDICTIONS = loaded
        except Exception:
            PREDICTIONS = {}


def save_predictions():
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(PREDICTIONS, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


load_predictions()


def get_upstream_headers():
    clean_token = BEARER_TOKEN.strip()
    auth_header = (
        clean_token
        if clean_token.lower().startswith("bearer ")
        else f"Bearer {clean_token}"
    )
    return {
        "Accept": "application/json, text/javascript, text/plain, */*",
        "Authorization": auth_header,
        "Referer": "https://play.e368.info/",
        "Origin": "https://play.e368.info",
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
        ),
    }


def sum_to_side(dice_sum: int) -> str:
    return "T" if int(dice_sum) >= 11 else "X"


def side_to_accented(side: str) -> str:
    return "TÀI" if side == "T" else ("XỈU" if side == "X" else None)


def side_to_plain(side: str) -> str:
    return "TAI" if side == "T" else ("XIU" if side == "X" else None)


def parse_upstream_sessions(raw_data):
    """Chuẩn hóa danh sách phiên theo GameSessionID tăng dần (cũ -> mới)."""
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
            item.get("GameSessionID")
            or item.get("GameSession")
            or item.get("SessionId")
            or item.get("session_id")
            or item.get("id")
        )
        if sid_raw is None:
            continue

        try:
            sid = int(str(sid_raw).lstrip("#"))
        except ValueError:
            continue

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
            dice_str = f"{d1}-{d2}-{d3}" if None not in (d1, d2, d3) else ""
            parsed.append({
                "session": sid,
                "side": side,
                "label_accented": side_to_accented(side),
                "label_plain": side_to_plain(side),
                "sum": int(dice_sum) if dice_sum is not None else None,
                "dice": dice_str,
            })

    parsed.sort(key=lambda r: r["session"])
    dedup = {}
    for r in parsed:
        dedup[r["session"]] = r
    return [dedup[k] for k in sorted(dedup.keys())]


def fetch_sessions():
    resp = requests.get(UPSTREAM_URL, headers=get_upstream_headers(), timeout=15)
    resp.raise_for_status()
    return parse_upstream_sessions(resp.json())


def reconcile_predictions(sessions):
    """Đối chiếu các phiên đã dự đoán với kết quả thực tế."""
    actual_by_session = {s["session"]: s for s in sessions}
    changed = False

    with LOCK:
        for sid, rec in PREDICTIONS.items():
            if sid in actual_by_session:
                act = actual_by_session[sid]
                is_hit = (rec["du_doan_ky_hieu"] == act["side"])
                status = "Đúng" if is_hit else "Sai"
                if (
                    rec.get("trang_thai") != status
                    or rec.get("ket_qua_thuc_te") != act["label_plain"]
                ):
                    rec["ket_qua_thuc_te"] = act["label_plain"]
                    rec["trang_thai"] = status
                    changed = True

        if changed:
            save_predictions()


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "endpoints": {
            "/api/history": "Lấy dữ liệu JSON gốc từ game",
            "/api/md5": "Dự đoán phiên tiếp theo bằng thuật toán v3",
            "/api/thongke": "Thống kê đúng/sai từng phiên đã dự đoán",
        }
    })


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


@app.route("/api/history", methods=["GET"])
def endpoint_history():
    """Trả nguyên văn JSON gốc từ API kết quả của game."""
    try:
        resp = requests.get(UPSTREAM_URL, headers=get_upstream_headers(), timeout=15)
        return Response(
            resp.content,
            status=resp.status_code,
            content_type="application/json; charset=utf-8",
        )
    except requests.RequestException as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/md5", methods=["GET"])
def endpoint_md5():
    try:
        sessions = fetch_sessions()
        reconcile_predictions(sessions)

        seq = [s["side"] for s in sessions]
        totals = [s["sum"] for s in sessions]

        tb = Tables()
        res = analyze(seq, totals=totals, model=tb)

        latest = sessions[-1]
        next_session = latest["session"] + 1

        pred_side = res.get("du_doan") or ("T" if res.get("p_tai", 0.5) >= 0.5 else "X")
        pred_plain = side_to_plain(pred_side)
        raw_prob = res.get("xac_suat") or 0.5
        ti_le = round(float(raw_prob) * 100, 1)
        cau_str = "".join(seq[-15:])

        with LOCK:
            if next_session not in PREDICTIONS:
                PREDICTIONS[next_session] = {
                    "phien_du_doan": next_session,
                    "du_doan_ky_hieu": pred_side,
                    "du_doan": pred_plain,
                    "ti_le": ti_le,
                    "ket_qua_thuc_te": None,
                    "trang_thai": "Đang chờ",
                    "created_at": int(time.time()),
                }
                save_predictions()
            else:
                saved = PREDICTIONS[next_session]
                pred_plain = saved["du_doan"]
                ti_le = saved["ti_le"]

        return jsonify({
            "phien": latest["session"],
            "ket_qua": latest["label_accented"],
            "chi_tiet": latest["dice"],
            "tong": latest["sum"],
            "phien du doan": next_session,
            "du_doan": pred_plain,
            "ti_le": ti_le,
            "cau": cau_str,
        })

    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/thongke", methods=["GET"])
def endpoint_thongke():
    try:
        sessions = fetch_sessions()
        reconcile_predictions(sessions)
    except Exception:
        pass

    limit = request.args.get("limit", default=100, type=int)
    limit = max(1, min(limit, 1000))

    with LOCK:
        items = sorted(
            PREDICTIONS.values(),
            key=lambda r: int(r["phien_du_doan"]),
            reverse=True,
        )

    so_dung = sum(1 for r in items if r.get("trang_thai") == "Đúng")
    so_sai = sum(1 for r in items if r.get("trang_thai") == "Sai")
    da_xet = so_dung + so_sai
    ty_le_dung = round((so_dung / da_xet) * 100, 1) if da_xet > 0 else 0.0

    danh_sach = []
    for r in items[:limit]:
        actual = r.get("ket_qua_thuc_te")
        status = r.get("trang_thai")
        if actual and status == "Đúng":
            kq_hien_thi = f"{actual} ✅️"
        elif actual and status == "Sai":
            kq_hien_thi = f"{actual} ❌"
        else:
            kq_hien_thi = "Đang chờ ⏳"

        danh_sach.append({
            "phien du doan": r["phien_du_doan"],
            "du_doan": r["du_doan"],
            "ti_le": r["ti_le"],
            "kết quả": kq_hien_thi,
        })

    return jsonify({
        "tong_phien": len(items),
        "dung": so_dung,
        "sai": so_sai,
        "ty_le_dung": ty_le_dung,
        "danh_sach": danh_sach,
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
