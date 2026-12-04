#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
THUAT TOAN TAI / XIU - v3.2 (Toi uu loc nhieu, bat doi cau & giam chuoi gay)
"""

import argparse
import json
import re
import sys
from collections import defaultdict, deque

VERSION = "3.2"

MAX_ORDER = 4
MAX_PERIOD = 12
SUFFIX_LENS = (6, 5, 4, 3)
STREAK_CAP = 10
DECAY = 0.994
ACC_ALPHA = 0.08
RECENT_WIN = 24
WARMUP = 35
PRIOR_N = 5.0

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

SHORT_TERM_BOOST = {"freq_w20", "ewma", "markov1", "markov2", "streak"}
LONG_TERM_SET = {"freq_all", "freq_w50", "cycle"}


def _idx(x):
    return 0 if x == "T" else 1


def norm_history(history):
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
            for tok in re.split(r"[\s,;|/\-]+", s):
                if tok in ("t", "tai", "tài", "big", "1", "true"):
                    out_seq.append("T")
                elif tok in ("x", "xiu", "xỉu", "small", "0", "false"):
                    out_seq.append("X")
    return out_seq


class Tables(object):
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

    def add(self, x, total=None):
        x = "T" if x == "T" else "X"
        n = len(self.seq)
        xi = _idx(x)

        if n > 0:
            last = self.seq[-1]
            r = min(max(1, self.run), STREAK_CAP)
            self.streak[f"{last}|{r}"][xi] += 1

            for k in range(1, MAX_ORDER + 1):
                if n >= k:
                    key = "".join(self.seq[n - k:])
                    self.markov[k][key][xi] += 1

            for L in SUFFIX_LENS:
                if n >= L:
                    self.sfx["".join(self.seq[n - L:])][xi] += 1

            for p in range(1, MAX_PERIOD + 1):
                if n - p >= 0:
                    self.cycle[p][0] += 1 if x == self.seq[n - p] else 0
                    self.cycle[p][1] += 1

            if total is not None and self.tot[-1] is not None:
                prev = int(self.tot[-1])
                bucket = "lo" if prev <= 10 else "hi"
                self.tside[f"b:{bucket}"][xi] += 1
                self.tside[f"e:{prev}"][xi] += 1
                self.tside["all"][xi] += 1

        self.glob[xi] += 1
        for w in (20, 50):
            self.buf[w].append(xi)
            t = sum(self.buf[w])
            self.win[w] = [t, len(self.buf[w]) - t]

        val_t = 1.0 if x == "T" else 0.0
        for hl in (6, 20):
            if hl not in self.ewma:
                self.ewma[hl] = 0.5
        for hl in (8, 25):
            a = 1.0 - 0.5 ** (1.0 / hl)
            self.ewma[hl] = self.ewma[hl] * (1.0 - a) + val_t * a
        for hl in (6, 20):
            a = 1.0 - 0.5 ** (1.0 / hl)
            self.ewma[hl] = self.ewma[hl] * (1.0 - a) + val_t * a

        if total is not None:
            try:
                self.last_total = int(total)
            except Exception:
                self.last_total = None
        else:
            self.last_total = None
        self.tot.append(self.last_total)

        if self.seq and self.seq[-1] == x:
            self.run += 1
        else:
            self.run = 1
        self.seq.append(x)

    def total(self):
        return self.glob[0] + self.glob[1]

    def tail(self, n=120):
        return list(self.seq[-n:])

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
            "tot_tail": [t for t in self.tot[-120:]] if self.tot else [],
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
            t.seq.append(x)
            t.tot.append(tot)
            if len(t.seq) >= 2 and t.seq[-2] == x:
                t.run += 1
            else:
                t.run = 1
            xi = _idx(x)
            for w in (20, 50):
                t.buf[w].append(xi)
                cnt_t = sum(t.buf[w])
                t.win[w] = [cnt_t, len(t.buf[w]) - cnt_t]

        if t.seq:
            t.last_total = t.tot[-1] if t.tot else None
        t.stats = d.get("stats")
        return t


def _lap(x, n, prior=0.5, k=2.0):
    return (x + k * prior) / (n + k)


def _from_counts(cnt, prior, prior_n=1.5):
    T, X = cnt[0], cnt[1]
    n = T + X
    return (T + prior_n * prior) / (n + prior_n), n


def _chop_score(seq):
    if len(seq) < 6:
        return 0.0
    sub = seq[-10:]
    flips = sum(1 for i in range(1, len(sub)) if sub[i] != sub[i - 1])
    return min(1.0, max(0.0, (flips / float(len(sub) - 1) - 0.4) / 0.6))


def predict_one(name, tb, totals_prev=None):
    gT, gX = tb.glob
    gn = gT + gX
    gp = _lap(gT, gn, 0.5, 2.0)

    if name == "freq_all":
        if gn < 6:
            return None
        pull = 0.5 + 0.75 * (gp - 0.5)
        return pull, gn

    if name == "freq_w20":
        if len(tb.buf[20]) < 6:
            return None
        T, X = tb.win[20]
        return (T + 1.0) / (T + X + 2.0), T + X

    if name == "freq_w50":
        if len(tb.buf[50]) < 12:
            return None
        T, X = tb.win[50]
        return (T + 1.0) / (T + X + 2.0), T + X

    if name == "ewma":
        if gn < 10:
            return None
        e6 = tb.ewma.get(6, tb.ewma.get(8, 0.5))
        e20 = tb.ewma.get(20, tb.ewma.get(25, 0.5))
        p = 0.6 * e6 + 0.4 * e20
        return min(max(p, 0.03), 0.97), gn

    if name == "streak":
        if len(tb.seq) < 5:
            return None
        cur_run = min(max(1, tb.run), STREAK_CAP)
        key = f"{tb.seq[-1]}|{cur_run}"
        row = tb.streak.get(key)
        if not row or (row[0] + row[1]) < 3:
            for r_try in range(cur_run - 1, 0, -1):
                alt = tb.streak.get(f"{tb.seq[-1]}|{r_try}")
                if alt and (alt[0] + alt[1]) >= 4:
                    row = alt
                    break
        if not row:
            return None
        n = row[0] + row[1]
        if n < 3:
            return None
        p, _ = _from_counts(row, gp, 2.0)
        return p, n

    if name.startswith("markov"):
        k = int(name[-1])
        if len(tb.seq) < k + 2:
            return None
        p = gp
        for kk in range(1, k + 1):
            key = "".join(tb.seq[-kk:])
            row = tb.markov[kk].get(key)
            if not row:
                continue
            n = row[0] + row[1]
            if n <= 0:
                continue
            alpha = 1.4
            p = (row[0] + alpha * p) / (n + alpha)
        row_k = tb.markov[k].get("".join(tb.seq[-k:]))
        n_k = (row_k[0] + row_k[1]) if row_k else 0
        if n_k < 2:
            return None
        return p, n_k

    if name == "suffix":
        if len(tb.seq) < 6:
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
        if len(tb.seq) < 16:
            return None
        best_p, best_score, best_n = None, 0.5, 0
        for p in range(1, MAX_PERIOD + 1):
            row = tb.cycle[p]
            n = row[1]
            if n < 16:
                continue
            score = (row[0] + 2.0) / (n + 4.0)
            if score > best_score:
                best_p, best_score, best_n = p, score, n
        if best_p is None or best_score < 0.54 or len(tb.seq) < best_p:
            return None
        nxt = tb.seq[-best_p]
        p_t = best_score if nxt == "T" else 1.0 - best_score
        return p_t, best_n

    if name == "total_side":
        if totals_prev is None:
            return None
        try:
            prev = int(totals_prev)
        except Exception:
            return None
        row = tb.tside.get(f"e:{prev}")
        if row and (row[0] + row[1]) >= 5:
            p, _ = _from_counts(row, gp, 1.5)
            return p, row[0] + row[1]
        bucket = "lo" if prev <= 10 else "hi"
        row = tb.tside.get(f"b:{bucket}")
        if row and (row[0] + row[1]) >= 12:
            p, _ = _from_counts(row, gp, 1.5)
            return p, row[0] + row[1]
        return None

    return None


def _new_stat_entry():
    return [0.0, 0.0, 0.0, 0.0, 0.5, []]


def _init_stats():
    return {
        "per": {n: _new_stat_entry() for n in PREDICTORS},
        "ens": _new_stat_entry(),
    }


def _ensure_entry(entry):
    if not isinstance(entry, list):
        return _new_stat_entry()
    while len(entry) < 5:
        entry.append(0.5 if len(entry) == 4 else 0.0)
    if len(entry) < 6 or not isinstance(entry[5], list):
        entry.append([])
    return entry


def _update_stat_entry(entry, hit):
    entry = _ensure_entry(entry)
    h = 1.0 if hit else 0.0
    entry[0] += h
    entry[1] += 1.0
    entry[2] = entry[2] * DECAY + h
    entry[3] = entry[3] * DECAY + 1.0
    entry[4] = entry[4] * (1.0 - ACC_ALPHA) + h * ACC_ALPHA
    rec = entry[5]
    rec.append(h)
    if len(rec) > RECENT_WIN:
        del rec[0:len(rec) - RECENT_WIN]


def _recent_acc(entry):
    entry = _ensure_entry(entry)
    rec = entry[5]
    if not rec:
        return entry[4]
    base = sum(rec) / float(len(rec))
    if len(rec) >= 2 and rec[-1] == 0.0 and rec[-2] == 0.0:
        base -= 0.06
    return max(0.0, min(1.0, base))


def _eff_acc(entry):
    entry = _ensure_entry(entry)
    if entry[1] <= 0:
        return 0.5
    cum_acc = (entry[0] + 0.5 * PRIOR_N) / (entry[1] + PRIOR_N)
    ema_acc = entry[4]
    rec_acc = _recent_acc(entry)
    return 0.50 * rec_acc + 0.30 * ema_acc + 0.20 * cum_acc


def _weights_from_stats(per_stats, chop=0.0):
    w = {}
    for name in PREDICTORS:
        s = _ensure_entry((per_stats or {}).get(name))
        if s[1] < 6:
            w[name] = 0.0
            continue
        acc = _eff_acc(s)
        edge = acc - 0.5
        if edge <= 0.0:
            w[name] = 0.0
            continue
        base_w = (edge ** 1.1) * min(1.0, s[1] / 30.0)
        if chop >= 0.65:
            if name in SHORT_TERM_BOOST:
                base_w *= 1.25
            elif name in LONG_TERM_SET:
                base_w *= 0.72
        w[name] = base_w

    if sum(w.values()) <= 0.0:
        return {k: 0.0 for k in w}
    return w


def _ensemble(preds, weights, tb):
    num = 0.0
    den = 0.0
    used = []
    for name, (p, _n) in preds.items():
        w = weights.get(name, 0.0)
        if w > 0.0:
            conf_boost = 0.75 + 0.5 * min(1.0, abs(p - 0.5) * 4.0)
            eff_w = w * conf_boost
            num += eff_w * p
            den += eff_w
            used.append(name)

    if den <= 0.0:
        if preds:
            s_num = 0.0
            s_den = 0.0
            for name, (p, _n) in preds.items():
                mw = 0.2 + abs(p - 0.5) * 2.0
                if name in SHORT_TERM_BOOST:
                    mw *= 1.15
                s_num += mw * p
                s_den += mw
            return (s_num / s_den if s_den > 0 else 0.5), list(preds.keys())
        gT, gX = tb.glob
        return _lap(gT, gT + gX, 0.5, 2.0), []

    raw_p = num / den
    return 0.5 + 0.92 * (raw_p - 0.5), used


def learn(seq, totals=None):
    tb = Tables()
    n_len = len(seq)
    warm = WARMUP if n_len >= 100 else max(6, n_len // 4)
    totals = totals or [None] * n_len
    stats = _init_stats()

    for i, x in enumerate(seq):
        tot_prev = totals[i - 1] if i > 0 else None
        if i >= warm:
            chop = _chop_score(tb.seq)
            preds = {}
            for name in PREDICTORS:
                got = predict_one(name, tb, tot_prev)
                if got is not None:
                    preds[name] = got

            weights = _weights_from_stats(stats["per"], chop=chop)
            p_t, _used = _ensemble(preds, weights, tb)
            pred_side = "T" if p_t >= 0.5 else "X"
            _update_stat_entry(stats["ens"], pred_side == x)

            for name, (p, _cnt) in preds.items():
                p_side = "T" if p >= 0.5 else "X"
                _update_stat_entry(stats["per"][name], p_side == x)

        tb.add(x, totals[i])

    return tb, stats


def describe_cau(tb):
    notes = []
    seq = tb.seq
    if len(seq) < 5:
        return ["Chua du du lieu."]

    run = tb.run
    side = "TAI" if seq[-1] == "T" else "XIU"
    if run >= 2:
        notes.append(f"Bet {side} dai {run} phien")
    else:
        notes.append(f"Vua gay bet, phien truoc ra {side}")

    chop = _chop_score(seq)
    if chop >= 0.65:
        notes.append("Cau cat / doi nhip lien tuc -> uu tien bo doan ngan han")
    elif len(seq) >= 8:
        alt = sum(1 for i in range(len(seq) - 8, len(seq)) if seq[i] != seq[i - 1])
        if alt >= 6:
            notes.append("Nhip dao 1-1 (doi lien tuc)")

    best_p, best_score = None, 0.0
    for p in range(1, MAX_PERIOD + 1):
        row = tb.cycle[p]
        n = row[1]
        if n < 20:
            continue
        score = (row[0] + 2.0) / (n + 4.0)
        if score > best_score:
            best_p, best_score = p, score
    if best_p and best_score >= 0.56:
        names = {2: "1-1", 4: "2-2", 6: "3-3", 8: "4-4", 1: "bet"}
        label = names.get(best_p, f"chu ky {best_p}")
        notes.append(f"Cau {label} ({best_p} phien lap lai, khop {best_score * 100:.0f}%)")

    if len(seq) >= 30:
        r30 = sum(1 for x in seq[-30:] if x == "T") / 30.0
        rall = sum(1 for x in seq if x == "T") / float(len(seq))
        if abs(r30 - rall) >= 0.10:
            notes.append(f"30 phien gan day lech ro: TAI {r30 * 100:.0f}% (toan bo {rall * 100:.0f}%)")

    if tb.tot and any(t is not None for t in tb.tot[-20:]):
        notes.append("Co du lieu tong xuc xac -> dung duoc bo doan theo tong")

    return notes


def analyze(seq, totals=None, model=None, verbose=False, return_tables=False):
    seq = list(seq)
    if totals is None:
        totals = [None] * len(seq)
    totals = list(totals)[:len(seq)]
    while len(totals) < len(seq):
        totals.append(None)

    if model is not None:
        tb = model
        if not isinstance(getattr(tb, "stats", None), dict) or "per" not in tb.stats:
            tb.stats = _init_stats()
        stats = tb.stats

        if seq:
            tail = tb.tail(120)
            skip = 0
            for k in range(min(len(tail), len(seq)), 0, -1):
                if tail[-k:] == seq[:k]:
                    skip = k
                    break

            for i in range(skip, len(seq)):
                x = seq[i]
                tot_cur = totals[i]
                tot_prev = totals[i - 1] if i > 0 else (tb.tot[-1] if tb.tot else None)

                if tb.total() >= 10:
                    chop = _chop_score(tb.seq)
                    preds = {}
                    for name in PREDICTORS:
                        got = predict_one(name, tb, tot_prev)
                        if got is not None:
                            preds[name] = got
                    weights = _weights_from_stats(stats["per"], chop=chop)
                    p_t, _used = _ensemble(preds, weights, tb)
                    pred_side = "T" if p_t >= 0.5 else "X"
                    _update_stat_entry(stats["ens"], pred_side == x)

                    for name, (p, _cnt) in preds.items():
                        p_side = "T" if p >= 0.5 else "X"
                        _update_stat_entry(stats["per"][name], p_side == x)

                tb.add(x, tot_cur)
    else:
        tb, stats = learn(seq, totals)
        tb.stats = stats

    if len(tb.seq) < 6:
        r = {
            "du_doan": None,
            "nhan": "CHUA DU DU LIEU",
            "xac_suat": 0.0,
            "do_tin_cay": "THAP",
            "go_y": "SKIP",
            "so_phien": tb.total(),
            "chi_tiet": {},
            "ngoai_mau": None,
            "cau": describe_cau(tb),
        }
        return (r, tb) if return_tables else r

    chop = _chop_score(tb.seq)
    weights = _weights_from_stats(stats["per"], chop=chop)
    ens = _ensure_entry(stats.get("ens"))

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

    if ens[1] > 0:
        oos = _eff_acc(ens)
        edge = max(0.0, oos - 0.5)
    else:
        oos = None
        edge = 0.0

    agree = abs(p_t - 0.5) * 2.0
    wsum = sum(weights.get(n, 0.0) for n in used)
    mass = min(1.0, wsum / 0.35) if wsum > 0 else 0.45

    if oos is None:
        conf = 0.5 + 0.07 * agree
        level = "THAP"
    else:
        conf = 0.5 + min(edge, 0.20) * (0.45 + 0.55 * agree) * (0.5 + 0.5 * mass)
        conf = max(0.505, min(0.86, conf))
        if edge < 0.012 or agree < 0.06:
            level = "KHONG CO LOI THE"
        elif conf >= 0.61:
            level = "CAO"
        elif conf >= 0.545:
            level = "TRUNG BINH"
        else:
            level = "THAP"

    if level == "CAO" and agree >= 0.14:
        go_y = "STRONG"
    elif level in ("CAO", "TRUNG BINH") and agree >= 0.07:
        go_y = "NORMAL"
    elif level == "KHONG CO LOI THE" and agree < 0.05:
        go_y = "SKIP"
    else:
        go_y = "WEAK"

    detail = {}
    for name, (p, n) in preds.items():
        s = _ensure_entry(stats["per"].get(name))
        acc = _eff_acc(s) if s[1] > 0 else 0.5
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
        "go_y": go_y,
        "so_phien": tb.total(),
        "ngoai_mau": round(oos, 4) if oos is not None else None,
        "so_bo_dong_y": len(used),
        "chi_tiet": detail,
        "cau": describe_cau(tb),
        "used": used,
    }
    return (r, tb) if return_tables else r


def predict(history, prev_total=None, totals=None):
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
        "go_y": r["go_y"],
        "ngoai_mau": r["ngoai_mau"],
        "cau": r["cau"],
    }


def token_to_result(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "T" if v else "X"
    if isinstance(v, (int, float)):
        iv = int(v)
        return "T" if iv == 1 else ("X" if iv == 0 else None)
    if isinstance(v, dict):
        for k in ("result", "ketqua", "ket_qua", "kq", "tx", "taixiu", "side", "res"):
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
        for k in ("dice", "dices", "xucxac", "xuc_xac", "xx", "total", "tong", "sum", "diem"):
            if k in v:
                t = dice_to_total(v[k])
                if t is not None:
                    return t
        return None
    if isinstance(v, str):
        parts = re.findall(r"\d+", v)
        if len(parts) >= 3:
            vals = [int(p) for p in parts[:3]]
            if all(1 <= x <= 6 for x in vals):
                return sum(vals)
        return None
    if isinstance(v, (list, tuple)):
        try:
            vals = [int(x) for x in v]
        except Exception:
            return None
        if len(vals) >= 3 and all(1 <= x <= 6 for x in vals[:3]):
            return sum(vals[:3])
        if len(vals) == 1 and 3 <= vals[0] <= 18:
            return vals[0]
    if isinstance(v, (int, float)) and 3 <= int(v) <= 18:
        return int(v)
    return None


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Thuat toan Tai/Xiu v3.2")
    ap.add_argument("--history", help='vd: "T X T T X X T"')
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if args.history:
        res = analyze(norm_history([args.history]))
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else res)
    else:
        ap.print_help()
