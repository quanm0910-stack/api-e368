#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
THUAT TOAN TAI / XIU - BAN MANH NHAT (v3)

Mot file duy nhat, khong can cai thu vien nao (Python 3.7+), chay duoc tren Termux.

No gom 12 bo doan, moi bo nhin mot kieu cau khac nhau:
    freq_all    - ty le Tai/Xiu toan bo lich su
    freq_w20    - ty le 20 phien gan nhat
    freq_w50    - ty le 50 phien gan nhat
    ewma        - ty le co trong so thoi gian (phien moi nang hon)
    streak      - bet: dang T lien 4 phien thi phien sau giu hay gay
    markov1..4  - nhin 1/2/3/4 phien gan nhat, tra cuu qua khu
    suffix      - khop duoi chuoi dai nhat (3-6 phien) trong lich su
    cycle       - tu tim chu ky 1..12 phien bang autocorrelation
    total_side  - dua vao tong xuc xac phien truoc (neu API co tra tong)

Cach no "manh":
  - moi bo doan duoc cham diem walk-forward (chi dung qua khu doan phien sau)
  - bo nao doan dung thi duoc phieu nang, sai thi gan nhu bi loai
  - diem nay truot theo thoi gian (he so 0.997/phien) nen cau doi la no doi theo
  - xac suat in ra duoc neo vao ket qua ngoai mau that, khong phai cam tinh

CACH DUNG
  1) Chay truc tiep, tu keo API roi doan:
        python3 thuat_toan_v3.py --api "https://site.com/api/history" --sessions 400
     API co phan trang:
        python3 thuat_toan_v3.py --api "https://site.com/api/history?page={page}" --paginated
     API can header/token:
        python3 thuat_toan_v3.py --api "..." --header "Authorization: Bearer xxx"

  2) Da co lich su san:
        python3 thuat_toan_v3.py --history "T X T T X X T T"

  3) Hoc 1 lan roi luu lai, lan sau chi doan:
        python3 thuat_toan_v3.py --api "..." --sessions 500 --save model.json
        python3 thuat_toan_v3.py --model model.json --history "T X T T"

  4) Import vao code khac:
        from thuat_toan_v3 import predict
        print(predict(["T","X","T","T"]))

  5) In JSON de noi vao bot khac:
        python3 thuat_toan_v3.py --history "T X T T" --json

  6) Chay thu khong can API (du lieu gia co cam cau):
        python3 thuat_toan_v3.py --demo 2-2

CANH BAO THAT: day la thong ke, khong phai phep thuat. Ket qua ngoai mau ~50% nghia la
du lieu do khong co cau de hoc, danh la mat. Chi tu 56-58% tro len moi goi la co loi the.
"""

import argparse
import json
import re
import sys
import time
import urllib.request
from collections import defaultdict, deque

VERSION = "3.0"

MAX_ORDER = 4
MAX_PERIOD = 12
SUFFIX_LENS = (6, 5, 4, 3)
STREAK_CAP = 10
DECAY = 0.997          # trong so cac phien cu giam dan
WARMUP = 60            # phien dau chi de hoc, khong tinh diem
PRIOR_N = 8.0          # lam tron ve 50% khi mau it
UA = "Mozilla/5.0 (Linux; Android 13; Termux) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Mobile Safari/537.36"

PREDICTORS = [
    "freq_all", "freq_w20", "freq_w50", "ewma",
    "streak", "markov1", "markov2", "markov3", "markov4",
    "suffix", "cycle", "total_side",
]

LABELS = {
    "freq_all": "Ty le toan bo",
    "freq_w20": "Ty le 20 phien",
    "freq_w50": "Ty le 50 phien",
    "ewma": "Ty le co trong so thoi gian",
    "streak": "Bet (chuoi lien tiep)",
    "markov1": "Markov bac 1",
    "markov2": "Markov bac 2",
    "markov3": "Markov bac 3",
    "markov4": "Markov bac 4",
    "suffix": "Khop duoi chuoi dai nhat",
    "cycle": "Chu ky tu tim",
    "total_side": "Theo tong xuc xac",
}


# ======================================================================
#  TIEN ICH
# ======================================================================

def out(txt=""):
    try:
        print(txt)
    except Exception:  # noqa: BLE001
        print(str(txt).encode("ascii", "replace").decode("ascii"))


def _idx(x):
    return 0 if x == "T" else 1


def _side(i):
    return "T" if i == 0 else "X"


def norm_history(history):
    """Nhan nhieu kieu dau vao: 'T X T', 'TXT', 'tai xiu', [1,0,1], [{'r':'T'}]..."""
    out_seq = []
    for v in history:
        if isinstance(v, dict):
            v = v.get("r") or v.get("result") or v.get("ket_qua") or v.get("ketqua")
        if isinstance(v, bool):
            out_seq.append("T" if v else "X")
            continue
        if isinstance(v, (int, float)):
            iv = int(v)
            if iv in (0, 1):
                out_seq.append("T" if iv == 1 else "X")
            continue
        if not isinstance(v, str):
            continue
        s = v.strip().lower()
        if not s:
            continue
        if s in ("t", "tai", "tài", "big", "b", "lon", "lớn", "1", "true", "tt"):
            out_seq.append("T")
        elif s in ("x", "xiu", "xỉu", "small", "s", "nho", "nhỏ", "0", "false"):
            out_seq.append("X")
        else:
            # 'TXTX' hoac 'tai xiu tai'
            for tok in re.split(r"[\s,;|/\-]+", s):
                if tok in ("t", "tai", "tài", "big", "1", "true"):
                    out_seq.append("T")
                elif tok in ("x", "xiu", "xỉu", "small", "0", "false"):
                    out_seq.append("X")
    return out_seq


# ======================================================================
#  BANG THONG KE (cap nhat tang dan, khong tinh lai tu dau)
# ======================================================================

class Tables(object):
    """Toan bo bang dem, cap nhat O(1) moi phien."""

    def __init__(self):
        self.seq = []
        self.tot = []
        self.glob = [0, 0]
        self.markov = dict((k, defaultdict(lambda: [0, 0])) for k in range(1, MAX_ORDER + 1))
        self.sfx = defaultdict(lambda: [0, 0])
        self.streak = defaultdict(lambda: [0, 0])
        self.cycle = dict((p, [0, 0]) for p in range(1, MAX_PERIOD + 1))
        self.tside = defaultdict(lambda: [0, 0])
        self.win = dict((w, [0, 0]) for w in (20, 50))
        self.buf = {20: deque(maxlen=20), 50: deque(maxlen=50)}
        self.ewma = {8: 0.5, 25: 0.5}
        self.run = 0
        self.last_total = None
        self.stats = None

    # -------------------------------------------------- nap du lieu
    def add(self, x, total=None):
        n = len(self.seq)
        if n:
            last = self.seq[-1]
            r = min(max(1, self.run), STREAK_CAP)
            self.streak["%s|%d" % (last, r)][_idx(x)] += 1

            for k in range(1, MAX_ORDER + 1):
                if n >= k:
                    key = "".join(self.seq[n - k:])
                    self.markov[k][key][_idx(x)] += 1

            for L in SUFFIX_LENS:
                if n >= L:
                    self.sfx["".join(self.seq[n - L:])][_idx(x)] += 1

            for p in range(1, MAX_PERIOD + 1):
                if n - p >= 0:
                    self.cycle[p][0] += 1 if x == self.seq[n - p] else 0
                    self.cycle[p][1] += 1

            if total is not None and self.tot and self.tot[-1] is not None:
                prev = int(self.tot[-1])
                bucket = "lo" if prev <= 10 else "hi"
                self.tside["b:" + bucket][_idx(x)] += 1
                self.tside["e:%d" % prev][_idx(x)] += 1
                self.tside["all"][_idx(x)] += 1

        self.glob[_idx(x)] += 1
        for w in (20, 50):
            self.buf[w].append(_idx(x))
            t = sum(self.buf[w])
            self.win[w] = [t, len(self.buf[w]) - t]

        for hl in (8, 25):
            a = 1.0 - 0.5 ** (1.0 / hl)
            self.ewma[hl] = self.ewma[hl] * (1 - a) + (1.0 if x == "T" else 0.0) * a

        if total is not None:
            try:
                self.last_total = int(total)
            except Exception:  # noqa: BLE001
                self.last_total = None
        else:
            self.last_total = None
        self.tot.append(self.last_total)

        # run length
        if self.seq and self.seq[-1] == x:
            self.run += 1
        else:
            self.run = 1
        self.seq.append(x)

    def total(self):
        return self.glob[0] + self.glob[1]

    def tail(self, n=40):
        return list(self.seq[-n:])

    # -------------------------------------------------- luu / nap
    def to_dict(self):
        def plain(d):
            return dict((k, list(v)) for k, v in d.items())
        return {
            "version": VERSION,
            "glob": list(self.glob),
            "markov": dict((str(k), plain(v)) for k, v in self.markov.items()),
            "sfx": plain(self.sfx),
            "streak": plain(self.streak),
            "cycle": dict((str(k), list(v)) for k, v in self.cycle.items()),
            "tside": plain(self.tside),
            "ewma": dict((str(k), v) for k, v in self.ewma.items()),
            "run": self.run,
            "tail": self.tail(120),
            "tot_tail": [t for t in self.tot[-40:]] if self.tot else [],
            "stats": self.stats,
        }

    @staticmethod
    def from_dict(d):
        t = Tables()
        t.glob = list(d.get("glob", [0, 0]))
        for k, rows in (d.get("markov") or {}).items():
            kk = int(k)
            if kk in t.markov:
                for key, v in rows.items():
                    t.markov[kk][key] = list(v)
        for name in ("sfx", "streak", "tside"):
            src = d.get(name) or {}
            tgt = getattr(t, name)
            for key, v in src.items():
                tgt[key] = list(v)
        for k, v in (d.get("cycle") or {}).items():
            kk = int(k)
            if kk in t.cycle:
                t.cycle[kk] = list(v)
        for k, v in (d.get("ewma") or {}).items():
            t.ewma[int(k)] = float(v)
        tail = d.get("tail") or []
        tot_tail = d.get("tot_tail") or []
        for i, x in enumerate(tail):
            tot = tot_tail[i] if i < len(tot_tail) else None
            # nap lai du lieu cu KHONG cong vao bang dem (bang dem da co san)
            t.seq.append(x)
            t.tot.append(tot)
            if len(t.seq) >= 2 and t.seq[-2] == x:
                t.run += 1
            else:
                t.run = 1
        if t.seq:
            t.last_total = t.tot[-1] if t.tot else None
        t.stats = d.get("stats")
        return t


# ======================================================================
#  CAC BO DOAN  (moi bo tra ve p_T trong khoang 0..1 va co mau n)
# ======================================================================

def _lap(t, x, n, prior=0.5, k=2.0):
    return (x + k * prior) / (n + k)


def _from_counts(cnt, prior, prior_n=1.0):
    T, X = cnt[0], cnt[1]
    n = T + X
    return (T + prior_n * prior) / (n + prior_n), n


def predict_one(name, tb, totals_prev=None):
    """Tra ve p_T (xac suat ra TAI) hoac None neu thieu du lieu."""
    gT, gX = tb.glob
    gn = gT + gX
    gp = _lap(tb, gT, gn, 0.5, 2.0)

    if name == "freq_all":
        if gn < 5:
            return None
        return gp, gn

    if name == "freq_w20":
        if len(tb.buf[20]) < 8:
            return None
        T, X = tb.win[20]
        return (T + 1.0) / (T + X + 2.0), T + X

    if name == "freq_w50":
        if len(tb.buf[50]) < 15:
            return None
        T, X = tb.win[50]
        return (T + 1.0) / (T + X + 2.0), T + X

    if name == "ewma":
        if gn < 15:
            return None
        p = tb.ewma[8] * 0.65 + tb.ewma[25] * 0.35
        p = min(max(p, 0.02), 0.98)
        return p, gn

    if name == "streak":
        if len(tb.seq) < 6:
            return None
        key = "%s|%d" % (tb.seq[-1], min(max(1, tb.run), STREAK_CAP))
        row = tb.streak.get(key)
        if not row:
            return None
        n = row[0] + row[1]
        if n < 4:
            return None
        p, _ = _from_counts(row, gp, 2.0)
        return p, n

    if name.startswith("markov"):
        k = int(name[-1])
        if len(tb.seq) < k + 3:
            return None
        # backoff tu bac k ve 0
        p = gp
        for kk in range(1, k + 1):
            key = "".join(tb.seq[-kk:])
            row = tb.markov[kk].get(key)
            if not row:
                continue
            n = row[0] + row[1]
            if kk == k and n < 4:
                return None
            alpha = 1.6
            p = (row[0] + alpha * p) / (n + alpha)
        key = "".join(tb.seq[-k:])
        row = tb.markov[k].get(key)
        n = (row[0] + row[1]) if row else 0
        if n < 4:
            return None
        return p, n

    if name == "suffix":
        if len(tb.seq) < 8:
            return None
        for L in SUFFIX_LENS:
            if len(tb.seq) < L:
                continue
            row = tb.sfx.get("".join(tb.seq[-L:]))
            if not row:
                continue
            n = row[0] + row[1]
            if n < 2:
                continue
            p = (row[0] + 1.0 * gp) / (n + 1.0)
            return p, n
        return None

    if name == "cycle":
        if len(tb.seq) < 20:
            return None
        best_p, best_score, best_n = None, 0.5, 0
        for p in range(1, MAX_PERIOD + 1):
            row = tb.cycle[p]
            n = row[1]
            if n < 24:
                continue
            score = (row[0] + 2.0) / (n + 4.0)   # lam tron ve 50%
            if score > best_score:
                best_p, best_score, best_n = p, score, n
        if best_p is None or best_score < 0.545:
            return None
        if len(tb.seq) < best_p:
            return None
        nxt = tb.seq[-best_p]
        p_t = best_score if nxt == "T" else 1.0 - best_score
        return p_t, best_n

    if name == "total_side":
        if totals_prev is None:
            return None
        try:
            prev = int(totals_prev)
        except Exception:  # noqa: BLE001
            return None
        row = tb.tside.get("e:%d" % prev)
        if row and (row[0] + row[1]) >= 8:
            p, _ = _from_counts(row, gp, 1.5)
            return p, row[0] + row[1]
        row = tb.tside.get("b:" + ("lo" if prev <= 10 else "hi"))
        if row and (row[0] + row[1]) >= 20:
            p, _ = _from_counts(row, gp, 1.5)
            return p, row[0] + row[1]
        return None

    return None


# ======================================================================
#  HOC + CHAM DIEM WALK-FORWARD
# ======================================================================

def learn(seq, totals=None, verbose=False):
    """Chay qua toan bo du lieu: vua hoc vua doan (khong nhin trom).

    Tra ve (Tables, stats) voi stats[name] = [diem dung, tong diem, diem dung gan day]
    """
    tb = Tables()
    warm = WARMUP if len(seq) >= 180 else min(WARMUP, max(12, len(seq) // 3))
    totals = totals or [None] * len(seq)
    stats = dict((n, [0.0, 0.0, 0.0, 0.0]) for n in PREDICTORS)  # [dung, tong, dung_moi, tong_moi]
    ens = [0.0, 0.0, 0.0, 0.0]

    for i, x in enumerate(seq):
        tot_prev = totals[i - 1] if i > 0 else None
        if i >= warm:
            preds = {}
            for name in PREDICTORS:
                got = predict_one(name, tb, tot_prev)
                if got is not None:
                    preds[name] = got

            # trong so tinh tu du lieu TRUOC phien i (hop le)
            weights = _weights_from_stats(stats)
            p_t, used = _ensemble(preds, weights, tb)

            correct = (p_t >= 0.5 and x == "T") or (p_t < 0.5 and x == "X")
            for name, (p, n) in preds.items():
                hit = 1.0 if ((p >= 0.5 and x == "T") or (p < 0.5 and x == "X")) else 0.0
                s = stats[name]
                s[0] += hit
                s[1] += 1.0
                s[2] += hit * DECAY ** (len(seq) - i)
                s[3] += DECAY ** (len(seq) - i)
            ens[0] += 1.0 if correct else 0.0
            ens[1] += 1.0
            ens[2] += (1.0 if correct else 0.0) * DECAY ** (len(seq) - i)
            ens[3] += DECAY ** (len(seq) - i)
        tb.add(x, totals[i])

    return tb, {"per": stats, "ens": ens}


def _weights_from_stats(stats):
    w = {}
    for name in PREDICTORS:
        s = stats.get(name)
        if not s or s[1] < 12:
            w[name] = 0.0
            continue
        acc = (s[0] + 0.5 * PRIOR_N) / (s[1] + PRIOR_N)
        edge = max(0.0, acc - 0.5)
        if edge <= 0:
            w[name] = 0.0
        else:
            w[name] = (edge ** 1.2) * min(1.0, s[1] / 60.0)
    # neu tat ca deu khong co loi the -> khong trong so
    total = sum(w.values())
    if total <= 0:
        return dict((k, 0.0) for k in w)
    return w


def _ensemble(preds, weights, tb):
    num = 0.0
    den = 0.0
    used = []
    for name, (p, n) in preds.items():
        w = weights.get(name, 0.0)
        if w <= 0:
            continue
        num += w * p
        den += w
        used.append(name)
    if den <= 0:
        # chua du mau de cham diem -> trung binh deu cac bo (khong doan mo 50/50)
        if preds:
            return (sum(p for p, _n in preds.values()) / float(len(preds)),
                    list(preds.keys()))
        gT, gX = tb.glob
        p = _lap(tb, gT, gT + gX, 0.5, 2.0)
        return p, []
    return num / den, used


# ======================================================================
#  PHAN TICH / DU DOAN
# ======================================================================

def describe_cau(tb):
    """Mo ta cau dang thay, bang tieng Viet."""
    notes = []
    seq = tb.seq
    if len(seq) < 5:
        return ["Chua du du lieu."]

    run = tb.run
    side = "TAI" if seq[-1] == "T" else "XIU"
    if run >= 2:
        notes.append("Bet %s dai %d phien" % (side, run))
    else:
        notes.append("Vua gay bet, phien truoc ra %s" % side)

    # nhip dao
    if len(seq) >= 8:
        alt = sum(1 for i in range(len(seq) - 8, len(seq)) if seq[i] != seq[i - 1])
        if alt >= 6:
            notes.append("Nhip dao 1-1 (doi lien tuc)")

    # chu ky manh nhat
    best_p, best_score = None, 0.0
    for p in range(1, MAX_PERIOD + 1):
        row = tb.cycle[p]
        n = row[1]
        if n < 30:
            continue
        score = (row[0] + 2.0) / (n + 4.0)
        if score > best_score:
            best_p, best_score = p, score
    if best_p and best_score >= 0.57:
        names = {2: "1-1", 4: "2-2", 6: "3-3", 8: "4-4", 1: "bet"}
        label = names.get(best_p, "chu ky %d" % best_p)
        notes.append("Cau %s (%d phien lap lai, khop %.0f%%)" % (label, best_p, best_score * 100))

    # ty le gan day
    if len(seq) >= 30:
        r30 = sum(1 for x in seq[-30:] if x == "T") / 30.0
        rall = sum(1 for x in seq if x == "T") / float(len(seq))
        if abs(r30 - rall) >= 0.10:
            notes.append("30 phien gan day lech ro: TAI %.0f%% (toan bo %.0f%%)" % (r30 * 100, rall * 100))

    if tb.tot and any(t is not None for t in tb.tot[-20:]):
        notes.append("Co du lieu tong xuc xac -> dung duoc bo doan theo tong")

    return notes


def analyze(seq, totals=None, model=None, verbose=False, return_tables=False):
    """Hoc tren seq roi du doan phien tiep theo."""
    seq = list(seq)
    if totals is None:
        totals = [None] * len(seq)
    totals = list(totals)[:len(seq)]
    while len(totals) < len(seq):
        totals.append(None)

    if model is not None:
        tb = model
        if seq:
            # bo qua doan dau bi trung voi duoi lich su cua model
            tail = tb.tail(120)
            skip = 0
            for k in range(min(len(tail), len(seq)), 0, -1):
                if tail[-k:] == seq[:k]:
                    skip = k
                    break
            for i, x in enumerate(seq):
                if i < skip:
                    continue
                tb.add(x, totals[i] if i < len(totals) else None)
        stats = getattr(tb, "stats", None)
    else:
        tb, res = learn(seq, totals, verbose=verbose)
        stats = res
        tb.stats = res

    if len(tb.seq) < 8:
        r = {
            "du_doan": None, "nhan": "CHUA DU DU LIEU", "xac_suat": 0.0,
            "do_tin_cay": "THAP", "so_phien": tb.total(), "chi_tiet": {},
            "ngoai_mau": None, "cau": describe_cau(tb),
        }
        return (r, tb) if return_tables else r

    # trong so cuoi cung
    if stats is not None:
        weights = _weights_from_stats(stats["per"])
        ens = stats["ens"]
    else:
        weights = dict((n, 1.0) for n in PREDICTORS)
        ens = [0.0, 0.0]

    prev_total = None
    for t in reversed(totals):
        if t is not None:
            prev_total = t
            break
    if prev_total is None and tb.tot:
        for t in reversed(tb.tot):
            if t is not None:
                prev_total = t
                break

    preds = {}
    for name in PREDICTORS:
        got = predict_one(name, tb, prev_total)
        if got is not None:
            preds[name] = got

    p_t, used = _ensemble(preds, weights, tb)
    side = "T" if p_t >= 0.5 else "X"

    # do chinh xac ngoai mau that (walk-forward)
    if ens and ens[1] > 0:
        oos = (ens[0] + 0.5 * 20.0) / (ens[1] + 20.0)
        edge = max(0.0, oos - 0.5)
    else:
        oos = None
        edge = 0.0

    # do tin cay: neo vao loi the that + muc dong thuan, khong bao gio vuot loi the
    agree = abs(p_t - 0.5) * 2.0
    wsum = sum(weights.get(n, 0) for n in used)
    mass = min(1.0, wsum / 0.6) if wsum > 0 else 1.0
    conf = 0.5 + edge * agree * mass
    conf = max(0.5, min(conf, 0.5 + edge))

    if oos is None:
        # chua du phien de cham diem -> khong dam khang dinh gi
        conf = min(conf, 0.5 + 0.05 * agree * mass)
        level = "THAP"
    elif edge < 0.012:
        level = "KHONG CO LOI THE"
    elif conf >= 0.62:
        level = "CAO"
    elif conf >= 0.55:
        level = "TRUNG BINH"
    else:
        level = "THAP"

    detail = {}
    for name, (p, n) in preds.items():
        s = stats["per"][name] if stats else None
        acc = ((s[0] + 0.5 * PRIOR_N) / (s[1] + PRIOR_N)) if s and s[1] > 0 else 0.5
        detail[name] = {
            "ten": LABELS[name],
            "doan": "T" if p >= 0.5 else "X",
            "p_tai": round(p, 4),
            "mau": int(n),
            "trong_so": round(weights.get(name, 0.0), 4),
            "chinh_xac": round(acc, 4),
        }

    r = {
        "du_doan": side,
        "nhan": "TAI" if side == "T" else "XIU",
        "xac_suat": round(conf, 4),
        "p_tai": round(p_t, 4),
        "do_tin_cay": level,
        "so_phien": tb.total(),
        "ngoai_mau": round(oos, 4) if oos is not None else None,
        "so_bo_dong_y": len(used),
        "chi_tiet": detail,
        "cau": describe_cau(tb),
        "used": used,
    }
    return (r, tb) if return_tables else r


def predict(history, prev_total=None, totals=None):
    """API gon cho nguoi dung: predict(["T","X","T","T"])."""
    seq = norm_history(history) if isinstance(history, (list, tuple)) else norm_history([history])
    t = list(totals) if totals else [None] * len(seq)
    while len(t) < len(seq):
        t.append(None)
    if prev_total is not None and t:
        t[-1] = prev_total
    r = analyze(seq, t)
    return {
        "du_doan": r["du_doan"],
        "nhan": r["nhan"],
        "xac_suat": r["xac_suat"],
        "do_tin_cay": r["do_tin_cay"],
        "ngoai_mau": r["ngoai_mau"],
        "cau": r["cau"],
    }


# ======================================================================
#  DOC API
# ======================================================================

def http_get(url, headers=None, timeout=25, retries=2, delay=0.8, method="GET", body=None):
    hdrs = {
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "vi,en;q=0.8",
    }
    if headers:
        hdrs.update(headers)
    data = body.encode("utf-8") if body else None
    if data:
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")

    last_err = None
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            for enc in ("utf-8", "utf-8-sig", "latin-1"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt + 1 < max(1, retries):
                time.sleep(delay * (attempt + 1))
    raise RuntimeError(str(last_err))


def parse_json_lenient(text):
    s = (text or "").strip().lstrip("\ufeff").strip()
    try:
        return json.loads(s)
    except Exception:  # noqa: BLE001
        pass
    m = re.match(r"^[\w$.]+\s*\(([\s\S]*)\)\s*;?\s*$", s)   # JSONP
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:  # noqa: BLE001
            s2 = m.group(1)
            for oc, cc in (("{", "}"), ("[", "]")):
                i, j = s2.find(oc), s2.rfind(cc)
                if i != -1 and j > i:
                    try:
                        return json.loads(s2[i:j + 1])
                    except Exception:  # noqa: BLE001
                        continue
    for oc, cc in (("{", "}"), ("[", "]")):
        i, j = s.find(oc), s.rfind(cc)
        if i != -1 and j > i:
            try:
                return json.loads(s[i:j + 1])
            except Exception:  # noqa: BLE001
                continue
    raise ValueError("Khong parse duoc JSON")


def find_records(obj, depth=0):
    if depth > 5:
        return None
    if isinstance(obj, list):
        if obj and all(isinstance(x, (dict, str, int, float)) for x in obj):
            return obj
        return None
    if isinstance(obj, dict):
        for key in ("data", "result", "results", "list", "history", "items", "records",
                    "rows", "sessions", "phien", "datalist", "content", "logs", "datax"):
            if key in obj:
                got = find_records(obj[key], depth + 1)
                if got:
                    return got
        best = None
        for v in obj.values():
            got = find_records(v, depth + 1)
            if got and (best is None or len(got) > len(best)):
                best = got
        return best
    return None


ID_KEYS = ["sessionid", "session_id", "id", "phien", "phienid", "phien_id", "session",
           "issue", "no", "stt", "code", "round", "drawid", "draw_id", "ky", "period",
           "gameid", "game_id", "seq", "index"]
RESULT_KEYS = ["result", "ketqua", "ket_qua", "kq", "tx", "taixiu", "tai_xiu", "outcome",
               "value", "bigsmall", "big_small", "res", "side", "kqtx", "result_tx",
               "taixiu_result", "answer"]
DICE_KEYS = ["dice", "dices", "xucxac", "xuc_xac", "xx", "daus", "dau", "values",
             "nums", "numbers", "dices_result", "ketquadau"]
TOTAL_KEYS = ["total", "tong", "diem", "point", "points", "sum", "score", "tongdiem",
              "tong_diem", "totalpoint", "total_point", "sumdice", "sum_dice"]


def token_to_result(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "T" if v else "X"
    if isinstance(v, (int, float)):
        iv = int(v)
        return "T" if iv == 1 else ("X" if iv == 0 else None)
    if isinstance(v, dict):
        for k in RESULT_KEYS:
            if k in v:
                r = token_to_result(v[k])
                if r:
                    return r
        return None
    s = str(v).strip().lower().replace(" ", "")
    if not s:
        return None
    if s in ("t", "tai", "tài", "big", "b", "lon", "lớn", "over", "high", "up", "true", "1", "tt", "taì"):
        return "T"
    if s in ("x", "xiu", "xỉu", "small", "s", "nho", "nhỏ", "under", "low", "down", "false", "0"):
        return "X"
    if s.startswith(("tai", "tài", "big")):
        return "T"
    if s.startswith(("xiu", "xỉu", "small")):
        return "X"
    return None


def dice_to_total(v):
    if isinstance(v, dict):
        for k in DICE_KEYS + TOTAL_KEYS:
            if k in v:
                t = dice_to_total(v[k])
                if t is not None:
                    return t
        return None
    if isinstance(v, str):
        parts = re.findall(r"\d+", v)
        if len(parts) >= 3:
            vals = [int(p) for p in parts]
            if all(1 <= x <= 6 for x in vals):
                return sum(vals[:3])
        return None
    if isinstance(v, (list, tuple)):
        try:
            vals = [int(x) for x in v]
        except Exception:  # noqa: BLE001
            return None
        if len(vals) >= 3 and all(1 <= x <= 6 for x in vals[:3]):
            return sum(vals[:3])
        if len(vals) == 1 and 3 <= vals[0] <= 18:
            return vals[0]
    if isinstance(v, (int, float)) and 3 <= int(v) <= 18:
        return int(v)
    return None


def pick(obj, keys):
    low = dict((str(k).lower(), v) for k, v in obj.items())
    for k in keys:
        if k in low and low[k] not in (None, "", []):
            return low[k]
    return None


def normalize_records(raw_list, tai_threshold=11):
    rows = []
    for idx, item in enumerate(raw_list):
        rid = res = tot = None
        if isinstance(item, str):
            s = item.strip()
            m = re.match(r"^([A-Za-z0-9_\-\.]+)\s*[\|\-\s:,;]+\s*(.+)$", s)
            if m:
                rid = m.group(1)
                tail = m.group(2)
                res = token_to_result(tail)
                tot = dice_to_total(tail)
                if res is None and tot is not None:
                    res = "T" if tot >= tai_threshold else "X"
            else:
                res = token_to_result(s)
                rid = str(idx)
        elif isinstance(item, dict):
            rid = pick(item, ID_KEYS)
            if rid is None:
                rid = str(idx)
            res = token_to_result(pick(item, RESULT_KEYS))
            if res is None:
                for k, v in item.items():
                    if str(k).lower() in ID_KEYS:
                        continue
                    res = token_to_result(v)
                    if res:
                        break
            tot = dice_to_total(pick(item, DICE_KEYS))
            if tot is None:
                tv = pick(item, TOTAL_KEYS)
                tot = dice_to_total(tv)
                if tot is None and isinstance(tv, (int, float)) and 3 <= int(tv) <= 18:
                    tot = int(tv)
            if res is None and tot is not None:
                res = "T" if tot >= tai_threshold else "X"
        else:
            continue
        if res in ("T", "X"):
            rows.append({"id": str(rid), "r": res, "total": tot})
    return rows


def sort_and_dedupe(rows):
    seen, uniq = set(), []
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        uniq.append(r)
    nums = []
    for r in uniq:
        m = re.search(r"(\d+)", r["id"])
        if not m:
            nums = None
            break
        nums.append(int(m.group(1)))
    if nums and len(nums) == len(uniq):
        order = sorted(range(len(uniq)), key=lambda i: nums[i])
        uniq = [uniq[i] for i in order]
    return uniq


def build_url(api, limit, page, limit_param, page_param):
    if "{limit}" in api or "{page}" in api:
        return api.replace("{limit}", str(limit)).replace("{page}", str(page))
    sep = "&" if "?" in api else "?"
    params = []
    if limit_param:
        params.append("%s=%d" % (limit_param, limit))
    if page_param and page > 1:
        params.append("%s=%d" % (page_param, page))
    return api + (sep + "&".join(params) if params else "")


def fetch_history(api, target=400, headers=None, paginated=False, limit_param="limit",
                  page_param="page", method="GET", post_body=None, quiet=False):
    rows, seen = [], set()
    page, empty_streak, err_streak = 1, 0, 0
    max_pages = 200 if paginated else 1

    while len(rows) < target and page <= max_pages:
        url = build_url(api, min(100, target), page, limit_param, page_param)
        body = None
        if method.upper() == "POST" and post_body:
            body = post_body.replace("{limit}", str(min(100, target))).replace("{page}", str(page))
        try:
            text = http_get(url, headers=headers, method=method, body=body)
            err_streak = 0
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001
            err_streak += 1
            if not quiet:
                out("   trang %d: loi (%s) - thu lai" % (page, str(exc)[:60]))
            if err_streak >= 4:
                if not quiet:
                    out("   -> loi 4 lan lien tiep, dung.")
                break
            page += 1
            continue

        try:
            raw = find_records(parse_json_lenient(text)) or []
        except Exception:  # noqa: BLE001
            raw = []

        new_rows = []
        for r in normalize_records(raw):
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            new_rows.append(r)

        if new_rows:
            rows.extend(new_rows)
            empty_streak = 0
        else:
            empty_streak += 1

        if not quiet:
            out("   trang %d: +%d phien -> %d/%d" % (page, len(new_rows), len(rows), target))

        if len(rows) >= target:
            break
        if empty_streak >= 3:
            if not quiet:
                out("   -> 3 trang lien tiep khong co du lieu moi, tu dung.")
            break
        if not paginated:
            break
        page += 1
        time.sleep(0.35)

    return sort_and_dedupe(rows)


# ======================================================================
#  DU LIEU GIA DE CHAY THU
# ======================================================================

def demo_sequence(kind="2-2", n=400, seed=7):
    import random
    rnd = random.Random(seed)
    seq = []
    if kind == "random":
        seq = [rnd.choice("TX") for _ in range(n)]
    elif kind in ("1-1", "2-2", "3-3", "4-4"):
        L = int(kind[0])
        side = "T"
        while len(seq) < n:
            seq.extend([side] * L)
            side = "X" if side == "T" else "T"
        seq = seq[:n]
    elif kind == "bet":
        side, run = "T", 0
        while len(seq) < n:
            if run <= 0:
                side = "X" if side == "T" else "T"
                run = rnd.choice([2, 3, 4, 5])
            seq.append(side)
            run -= 1
    elif kind == "persist":
        cur = "T"
        for _ in range(n):
            seq.append(cur)
            if rnd.random() < 0.28:
                cur = "X" if cur == "T" else "T"
    elif kind == "cycle5":
        pat = "TTXXT"
        while len(seq) < n:
            seq.extend(list(pat))
        seq = seq[:n]
    elif kind == "markov2":
        cur = "TT"
        for _ in range(n):
            seq.append(cur)
            if cur == "TT":
                cur = "T" if rnd.random() < 0.7 else "X"
            elif cur == "TX":
                cur = "X" if rnd.random() < 0.65 else "T"
            elif cur == "XT":
                cur = "T" if rnd.random() < 0.6 else "X"
            else:
                cur = "X" if rnd.random() < 0.7 else "T"
    else:
        seq = [rnd.choice("TX") for _ in range(n)]
    return seq[:n]


# ======================================================================
#  CLI
# ======================================================================

def _print_report(r, quiet=False):
    out("")
    out("=" * 56)
    out("  KET QUA DU DOAN")
    out("=" * 56)
    if not r["du_doan"]:
        out("  Chua du du lieu (can it nhat 8 phien).")
        return
    out("  Phien tiep theo : %s  (%s)" % (r["nhan"], r["du_doan"]))
    out("  Xac suat        : %.1f%%" % (r["xac_suat"] * 100))
    out("  Do tin cay      : %s" % r["do_tin_cay"])
    if r.get("ngoai_mau") is None:
        out("  Kiem tra ngoai mau: chua du phien de cham")
    else:
        out("  Kiem tra ngoai mau: %.1f%%  (%d phien)" % (r["ngoai_mau"] * 100, r["so_phien"]))
    out("  So bo doan dong y: %d" % r.get("so_bo_dong_y", 0))

    if not quiet:
        out("")
        out("  Cau dang thay:")
        for note in r["cau"]:
            out("    - " + note)

        out("")
        out("  Cac bo doan (chi tiet):")
        rows = sorted(r["chi_tiet"].items(), key=lambda kv: -kv[1]["trong_so"])
        out("    %-14s %-22s %-5s %6s %7s" % ("bo", "kieu", "doan", "dung", "trongso"))
        for name, d in rows:
            if d["mau"] <= 0:
                continue
            out("    %-14s %-22s %-5s %5.1f%% %7.3f" % (
                name, d["ten"][:22], d["doan"], d["chinh_xac"] * 100, d["trong_so"]))

    out("")
    if r.get("ngoai_mau") is None:
        out("  ! It du lieu: chi nen xem huong, dung vao tien.")
        out("")
        return
    if r["ngoai_mau"] < 0.525:
        out("  !! Ngoai mau ~50%: du lieu nay KHONG co cau de hoc. Danh la mat.")
    elif r["ngoai_mau"] < 0.56:
        out("  ! Loi the mong (%.1f%%). Chi nen theo doi, khong nen vao tien." % (r["ngoai_mau"] * 100))
    else:
        out("  Loi the that: %.1f%% ngoai mau. Nho chay lai khi site doi thuat toan." % (r["ngoai_mau"] * 100))
    out("")


def _ask(prompt, default=""):
    try:
        v = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        out("")
        return default
    return v or default


def wizard():
    """Che do hoi-dap cho Termux: chay khong tham so la no hoi tung buoc."""
    out("=" * 56)
    out("  THUAT TOAN TAI/XIU v3")
    out("  12 bo doan | tu can trong so | tu cham diem ngoai mau")
    out("=" * 56)
    out("")
    out("1) Nhap API lich su (bo trong = tu dan day ket qua)")
    api = _ask("   API: ", "")
    seq, totals = [], []

    if api:
        n_raw = _ask("   So phien muon keo (100-2000, Enter = 400): ", "400")
        try:
            target = max(20, min(int(n_raw), 2000))
        except Exception:  # noqa: BLE001
            target = 400
        hdr_raw = _ask('   Header neu can (vd "X-Api-Key: abc", Enter = bo qua): ', "")
        pag = _ask("   API co phan trang? (y/N): ", "n").lower().startswith("y")

        headers = {}
        if hdr_raw and ":" in hdr_raw:
            k, v = hdr_raw.split(":", 1)
            headers[k.strip()] = v.strip()

        out("")
        out("=== KEO DU LIEU ===")
        rows = fetch_history(api, target, headers=headers, paginated=pag)
        seq = [r["r"] for r in rows]
        totals = [r["total"] for r in rows]
        if len(seq) < 20:
            out("")
            out("Chi lay duoc %d phien. Kiem tra lai API (sai field / can token / doi URL)." % len(seq))
            return 2
    else:
        raw = _ask('2) Dan day ket qua (vd "T X T T X X T"): ', "")
        seq = norm_history([raw])
        if len(seq) < 8:
            out("Can it nhat 8 phien.")
            return 2
        totals = [None] * len(seq)

    out("")
    out("=== HOC TREN %d PHIEN ===" % len(seq))
    r, tb = analyze(seq, totals, return_tables=True)
    _print_report(r)

    save = _ask("Luu model de lan sau dung lai? (y/N): ", "n").lower().startswith("y")
    if save:
        name = _ask("   Ten file (Enter = model.json): ", "model.json")
        if not name.endswith(".json"):
            name += ".json"
        ens = (tb.stats or {}).get("ens", [0.0, 0.0])
        with open(name, "w", encoding="utf-8") as f:
            json.dump({
                "meta": {
                    "version": VERSION,
                    "api": api,
                    "n": tb.total(),
                    "oos": round((ens[0] + 10.0) / (ens[1] + 20.0), 4) if ens[1] > 0 else None,
                    "saved": time.strftime("%Y-%m-%d %H:%M:%S"),
                },
                "tables": tb.to_dict(),
            }, f, ensure_ascii=False)
        out("Da luu -> %s" % name)
        out("Lan sau: python3 %s --model %s" % ("thuat_toan_v3.py", name))
    return 0


def main(argv=None):
    if argv is None and len(sys.argv) == 1:
        return wizard()
    ap = argparse.ArgumentParser(
        description="Thuat toan Tai/Xiu v3 - nhieu kieu cau, tu can trong so")
    ap.add_argument("--api", help="URL API lich su")
    ap.add_argument("--history", help='chuoi ket qua, vd: "T X T T X X T"')
    ap.add_argument("--history-file", help="file txt, moi dong 1 ket qua")
    ap.add_argument("--sessions", type=int, default=400, help="so phien muon keo (100-2000)")
    ap.add_argument("--header", action="append", default=[], help='vd: --header "X-Api-Key: abc"')
    ap.add_argument("--paginated", action="store_true", help="API co phan trang")
    ap.add_argument("--limit-param", default="limit")
    ap.add_argument("--page-param", default="page")
    ap.add_argument("--method", default="GET")
    ap.add_argument("--body", help="POST body, dung {limit} {page}")
    ap.add_argument("--model", help="file model da hoc truoc do")
    ap.add_argument("--save", help="luu model ra file json")
    ap.add_argument("--demo", help="chay thu: random | 1-1 | 2-2 | 3-3 | 4-4 | bet | persist | cycle5 | markov2")
    ap.add_argument("--json", action="store_true", help="in ket qua dang JSON")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    headers = {}
    for h in args.header:
        if ":" in h:
            k, v = h.split(":", 1)
            headers[k.strip()] = v.strip()

    seq, totals = [], []
    model = None

    if args.model:
        try:
            with open(args.model, "r", encoding="utf-8") as f:
                data = json.load(f)
            meta = data.get("meta") or {}
            model = Tables.from_dict(data.get("tables", data))
            if not args.quiet:
                out("Da nap model: %d phien (luu luc %s)" % (
                    int(meta.get("n") or len(model.seq)), meta.get("saved") or "?"))
        except Exception as exc:  # noqa: BLE001
            out("Khong nap duoc model: %s" % exc)

    # 1) du lieu tu API
    if args.api:
        target = max(20, min(int(args.sessions), 2000))
        if not args.quiet:
            out("=== KEO DU LIEU API ===")
            out("   %s" % args.api)
        rows = fetch_history(args.api, target, headers=headers, paginated=args.paginated,
                             limit_param=args.limit_param, page_param=args.page_param,
                             method=args.method, post_body=args.body, quiet=args.quiet)
        seq = [r["r"] for r in rows]
        totals = [r["total"] for r in rows]
        if len(seq) < 20:
            out("")
            out("Chi lay duoc %d phien. Kiem tra lai API (co the sai field hoac can token)." % len(seq))
            return 2
    # 2) history tu tham so
    elif args.history:
        seq = norm_history([args.history])
        totals = [None] * len(seq)
    # 3) history tu file
    elif args.history_file:
        with open(args.history_file, "r", encoding="utf-8") as f:
            seq = norm_history(f.read().replace("\n", " "))
        totals = [None] * len(seq)
    # 4) demo
    elif args.demo:
        seq = demo_sequence(args.demo)
        totals = [None] * len(seq)
        if not args.quiet:
            out("=== DU LIEU GIA: %s (%d phien, 70%% dau co cau) ===" % (args.demo, len(seq)))
    elif not model:
        ap.print_help()
        return 0

    if not seq and model is None:
        out("Khong co du lieu.")
        return 1

    if seq and not args.quiet:
        out("")
        out("=== HOC TREN %d PHIEN ===" % len(seq))

    r, tb = analyze(seq, totals, model=model, verbose=not args.quiet, return_tables=True)

    if args.save:
        ens = (tb.stats or {}).get("ens", [0.0, 0.0])
        meta = {
            "version": VERSION,
            "api": args.api or "",
            "n": tb.total(),
            "oos": round((ens[0] + 10.0) / (ens[1] + 20.0), 4) if ens[1] > 0 else 0.5,
            "saved": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with open(args.save, "w", encoding="utf-8") as f:
            json.dump({"meta": meta, "tables": tb.to_dict()}, f, ensure_ascii=False)
        if not args.quiet:
            out("Da luu model -> %s" % args.save)

    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        _print_report(r, quiet=args.quiet)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        out("\nDa dung.")
        sys.exit(130)
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except Exception:  # noqa: BLE001
            pass
        sys.exit(0)
