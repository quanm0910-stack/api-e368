import json
import os
import threading
import time
from flask import Flask, Response, jsonify, request
import requests

from thuat_toan_v3 import Tables, analyze, dice_to_total, token_to_result

app = Flask(__name__)
app.json.ensure_ascii = False
app.json.sort_keys = False

UPSTREAM_URL = os.getenv(
    "UPSTREAM_URL",
    "https://md5.changdelamgica.xyz/api/GetListSoiCau",
)
BEARER_TOKEN = os.getenv(
    "BEARER_TOKEN",
    "uxRAen5AK0aN8FnH9cA9khtYjz8Pvmvoc1ZWwX7LywxyTlpS/4ny8CMs+QUuMGCwQxfTLnLXclNnpxUvVrlx2AvoZVbWUhJYmquWd4/JFAQRiX5NTEoYb6x04U6WdSfhgI5lzy+VN3z1MSP7XbkW6SUx6hBj+4mo",
)

POLL_INTERVAL = float(os.getenv("POLL_INTERVAL", "1.0"))
WINDOW_SIZE = int(os.getenv("WINDOW_SIZE", "250"))
MAX_BACKFILL = int(os.getenv("MAX_BACKFILL", "15"))

HISTORY_FILE = os.getenv("HISTORY_FILE", "predictions_log.json")
LOCK = threading.Lock()
PREDICTIONS = {}
MODEL_TABLES = Tables()
LAST_SEEN_SESSION = None
LATEST_CACHE = {
    "sessions": [],
    "updated_at": 0.0,
    "last_error": None,
}
WORKER_STARTED = False


@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    return response


def load_predictions():
    global PREDICTIONS
    if not os.path.exists(HISTORY_FILE):
        PREDICTIONS = {}
        return
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            PREDICTIONS = {}
            return
        loaded = {}
        for k, v in raw.items():
            try:
                sid = int(str(k).lstrip("#"))
            except (TypeError, ValueError):
                continue
            if sid >= 100000 and isinstance(v, dict):
                loaded[sid] = v
        PREDICTIONS = loaded
    except Exception as exc:
        print(f"[WARN] Không đọc được {HISTORY_FILE}: {exc}")
        PREDICTIONS = {}


def save_predictions():
    parent_dir = os.path.dirname(os.path.abspath(HISTORY_FILE))
    if parent_dir and not os.path.exists(parent_dir):
        try:
            os.makedirs(parent_dir, exist_ok=True)
        except Exception:
            pass

    tmp_file = f"{HISTORY_FILE}.{os.getpid()}.tmp"
    try:
        payload = json.dumps(PREDICTIONS, ensure_ascii=False, indent=2)
        with open(tmp_file, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_file, HISTORY_FILE)
    except Exception as exc:
        print(f"[WARN] Không ghi được {HISTORY_FILE}: {exc}")
        try:
            if os.path.exists(tmp_file):
                os.remove(tmp_file)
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


def side_to_accented(side: str):
    return "TÀI" if side == "T" else ("XỈU" if side == "X" else None)


def side_to_plain(side: str):
    return "TAI" if side == "T" else ("XIU" if side == "X" else None)


def parse_upstream_sessions(raw_data):
    if isinstance(raw_data, dict) and raw_data.get("Code") == -99:
        raise PermissionError(raw_data.get("Data", "Authorization has been denied"))

    records = raw_data if isinstance(raw_data, list) else raw_data.get("data", [])
    if not isinstance(records, list) or not records:
        raise ValueError("Dữ liệu trả về từ API gốc rỗng hoặc không hợp lệ")

    parsed = []
    for item in records:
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


def calc_ti_le(res: dict, pred_side: str) -> float:
    xac_suat = float(res.get("xac_suat") or 0.5)
    p_tai = float(res.get("p_tai") or 0.5)
    side_prob = p_tai if pred_side == "T" else (1.0 - p_tai)
    blended = 0.65 * (xac_suat * 100.0) + 0.35 * (side_prob * 100.0)
    return round(min(89.5, max(50.5, blended)), 1)


def build_prediction_from_res(res: dict, target_session: int) -> dict:
    pred_side = res.get("du_doan") or ("T" if float(res.get("p_tai", 0.5)) >= 0.5 else "X")
    return {
        "phien_du_doan": target_session,
        "du_doan_ky_hieu": pred_side,
        "du_doan": side_to_plain(pred_side),
        "ti_le": calc_ti_le(res, pred_side),
        "do_tin_cay": res.get("do_tin_cay", "THAP"),
        "go_y": res.get("go_y", "WEAK"),
        "ket_qua_thuc_te": None,
        "trang_thai": "Đang chờ",
        "created_at": int(time.time()),
    }


def process_sessions(sessions):
    global MODEL_TABLES, LAST_SEEN_SESSION
    if not sessions:
        return

    actual_by_session = {s["session"]: s for s in sessions}
    latest = sessions[-1]
    cur_latest_sid = latest["session"]
    next_session = cur_latest_sid + 1
    changed = False

    with LOCK:
        if LAST_SEEN_SESSION is not None and (cur_latest_sid - LAST_SEEN_SESSION) > 10:
            MODEL_TABLES = Tables()
        LAST_SEEN_SESSION = cur_latest_sid

        win_slice = sessions[-WINDOW_SIZE:]
        res = analyze(
            [s["side"] for s in win_slice],
            totals=[s["sum"] for s in win_slice],
            model=MODEL_TABLES,
        )

        # Bù các phiên bị thiếu trong dải lịch sử gần nhất (tối đa MAX_BACKFILL phiên)
        recent_sids = [s["session"] for s in sessions[-(MAX_BACKFILL + 1):]]
        for idx in range(1, len(recent_sids)):
            prev_sid = recent_sids[idx - 1]
            cur_sid = recent_sids[idx]
            if 1 < (cur_sid - prev_sid) <= MAX_BACKFILL:
                for missing_sid in range(prev_sid + 1, cur_sid):
                    if missing_sid not in PREDICTIONS:
                        PREDICTIONS[missing_sid] = build_prediction_from_res(res, missing_sid)
                        changed = True

        if next_session not in PREDICTIONS:
            PREDICTIONS[next_session] = build_prediction_from_res(res, next_session)
            changed = True

        for sid, rec in PREDICTIONS.items():
            if sid in actual_by_session:
                act = actual_by_session[sid]
                is_hit = rec["du_doan_ky_hieu"] == act["side"]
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


def sync_once(force: bool = False):
    now = time.time()
    with LOCK:
        has_data = len(LATEST_CACHE["sessions"]) > 0
        age = now - LATEST_CACHE["updated_at"]
        if not force and has_data and age < 0.8:
            return LATEST_CACHE["sessions"]

    try:
        sessions = fetch_sessions()
        with LOCK:
            LATEST_CACHE["sessions"] = sessions
            LATEST_CACHE["updated_at"] = time.time()
            LATEST_CACHE["last_error"] = None
        process_sessions(sessions)
        return sessions
    except Exception as exc:
        with LOCK:
            LATEST_CACHE["last_error"] = str(exc)
            if LATEST_CACHE["sessions"]:
                return LATEST_CACHE["sessions"]
        raise


def background_poller():
    while True:
        try:
            sync_once(force=True)
        except Exception:
            pass
        time.sleep(POLL_INTERVAL)


def ensure_background_worker():
    global WORKER_STARTED
    with LOCK:
        if not WORKER_STARTED:
            WORKER_STARTED = True
            t = threading.Thread(target=background_poller, daemon=True)
            t.start()


ensure_background_worker()


@app.before_request
def _before_req():
    if request.method == "OPTIONS":
        return Response("", status=204)
    ensure_background_worker()


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "endpoints": {
            "/api/history": "Lấy dữ liệu JSON gốc từ game",
            "/api/md5": "Dự đoán phiên tiếp theo bằng thuật toán v3.2",
            "/api/thongke": "Thống kê đúng/sai từng phiên đã dự đoán",
        }
    })


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


@app.route("/api/history", methods=["GET"])
def endpoint_history():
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
        sessions = sync_once(force=False)
        win_slice = sessions[-WINDOW_SIZE:]
        seq = [s["side"] for s in win_slice]
        totals = [s["sum"] for s in win_slice]

        latest = sessions[-1]
        next_session = latest["session"] + 1
        cau_str = "".join(seq[-15:])

        with LOCK:
            res = analyze(seq, totals=totals, model=MODEL_TABLES)
            rec = PREDICTIONS.get(next_session)
            if not rec:
                rec = build_prediction_from_res(res, next_session)
                PREDICTIONS[next_session] = rec
                save_predictions()

        return jsonify({
            "phien": latest["session"],
            "ket_qua": latest["label_accented"],
            "chi_tiet": latest["dice"],
            "tong": latest["sum"],
            "phien du doan": next_session,
            "du_doan": rec["du_doan"],
            "ti_le": rec["ti_le"],
            "do_tin_cay": rec.get("do_tin_cay", res.get("do_tin_cay")),
            "go_y": rec.get("go_y", res.get("go_y")),
            "cau": cau_str,
        })

    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/thongke", methods=["GET"])
def endpoint_thongke():
    try:
        sync_once(force=False)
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
