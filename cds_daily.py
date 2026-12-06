#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI関連企業 CDS（5年）日次レポート
====================================
DTCC の公開取引データ（Public Price Dissemination）を毎日ダウンロードし、
指定した銘柄の 5年物 CDS スプレッドを日次で集計して、
「ハイイールド（150bp以上）／投資適格（150bp未満）」の2段折れ線グラフを作ります。

使い方:
    python cds_daily.py                 # 未処理の日だけ取得してレポート作成（初回は約3か月分）
    python cds_daily.py --no-download   # 手元のzipだけでレポート作成
    python cds_daily.py --inspect       # 最新ファイルの列名と銘柄名を表示（調整用）

出力（docs フォルダ。GitHub Pages でそのままWebページになります）:
    docs/index.html     スマホ向けページ（グラフ＋前日比・前週比の表）
    docs/latest.png     グラフ
    docs/cds_daily.csv  日次スプレッド表（銘柄×日付）
    data/history.csv    集計済みの履歴（毎日ここに追記）
"""

import argparse
import datetime as dt
import io
import math
import re
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import pandas as pd

# =====================================================================
# 設定（ここを編集すれば銘柄の追加・削除ができます）
# =====================================================================

# 表示名: (検索パターン（正規表現・大文字小文字無視）, 想定クーポンbp, データ源)
#   データ源: "sec" = 個別企業CDS（SEC管轄） / "cftc" = CDS指数（CFTC管轄）
#   想定クーポン: ファイルに固定クーポンが無い場合に使う値（投資適格=100, ハイイールド=500）
ENTITIES = {
    "CoreWeave":        (r"core\s*weave",                         500, "sec"),
    "Paramount":        (r"paramount",                            100, "sec"),
    "SoftBank G":       (r"softbank\s*group",                     100, "sec"),
    "Oracle":           (r"oracle\s*corp(?!.*japan)",             100, "sec"),
    "SpaceX":           (r"space\s*exploration|spacex",           100, "sec"),
    "Broadcom":         (r"broadcom",                             100, "sec"),
    "NVIDIA":           (r"nvidia",                               100, "sec"),
    "Equinix":          (r"equinix",                              100, "sec"),
    "Meta":             (r"meta\s*platforms",                     100, "sec"),
    "Alphabet":         (r"alphabet",                             100, "sec"),
    "Amazon":           (r"amazon",                               100, "sec"),
    "Microsoft":        (r"microsoft",                            100, "sec"),
    "北米投資適格債":   (r"cdx[\s._-]*na[\s._-]*ig",              100, "cftc"),
    "北米ハイイールド債": (r"cdx[\s._-]*na[\s._-]*hy",            500, "cftc"),
}

HY_THRESHOLD_BP = 150        # これ以上なら上段（ハイイールドの水準）
WINDOW_DAYS = 92             # グラフの期間（直近3か月）
TENOR_MIN, TENOR_MAX = 4.5, 5.5   # 5年物とみなす残存年数
RECOVERY = 0.40              # 回収率（アップフロント→スプレッド換算用）
RISK_FREE = 0.04             # 割引金利（同上）

URLS = {
    "sec":  "https://pddata.dtcc.com/ppd/api/report/cumulative/sec/SEC_CUMULATIVE_CREDITS_{d}.zip",
    "cftc": "https://pddata.dtcc.com/ppd/api/report/cumulative/cftc/CFTC_CUMULATIVE_CREDITS_{d}.zip",
}

BASE = Path(__file__).resolve().parent
RAW_DIR = BASE / "data" / "raw"
OUT_DIR = BASE / "docs"          # GitHub Pages でそのまま公開できるフォルダ
HISTORY = BASE / "data" / "history.csv"
DONE = BASE / "data" / "processed_days.txt"
VERSION_FILE = BASE / "data" / "version.txt"
DATA_VERSION = "3"   # 集計方法を変えたら数字を上げる → 履歴を作り直す

# =====================================================================
# ダウンロード
# =====================================================================

def file_name(source, day):
    return f"{source.upper()}_CUMULATIVE_CREDITS_{day:%Y_%m_%d}.zip"


def download(source, day):
    """1日分のzipを取得（取得済みならスキップ）。成功したらパスを返す。"""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    path = RAW_DIR / file_name(source, day)
    if path.exists() and path.stat().st_size > 0:
        return path
    url = URLS[source].format(d=f"{day:%Y_%m_%d}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (cds-daily-report)"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
    except Exception as e:  # 休日・未公開日は 404 になる
        print(f"  - {source.upper()} {day:%Y-%m-%d}: 取得できず ({e.__class__.__name__})")
        return None
    if not data.startswith(b"PK"):
        print(f"  - {source.upper()} {day:%Y-%m-%d}: zip ではない応答のためスキップ")
        return None
    path.write_bytes(data)
    print(f"  + {source.upper()} {day:%Y-%m-%d}: {len(data)/1e6:.1f} MB")
    return path


# =====================================================================
# 読み込みと列の推定（DTCCは列名が時々変わるため候補から探す）
# =====================================================================

def read_zip(path):
    with zipfile.ZipFile(path) as z:
        frames = []
        for n in z.namelist():
            if n.lower().endswith(".csv"):
                with z.open(n) as f:
                    frames.append(pd.read_csv(io.TextIOWrapper(f, encoding="utf-8", errors="replace"),
                                              dtype=str, low_memory=False))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def find_col(df, *keywords, exclude=()):
    """列名に keywords をすべて含み、exclude を含まない最初の列を返す。"""
    for c in df.columns:
        cl = c.lower()
        if all(k in cl for k in keywords) and not any(x in cl for x in exclude):
            return c
    return None


def name_text(df):
    """銘柄名が入っていそうな列をつなげた文字列（正規表現での検索用）。"""
    keys = ("underl", "entity", "fisn", "product", "index", "reference", "asset")
    cols = [c for c in df.columns if any(k in c.lower() for k in keys)]
    if not cols:
        return pd.Series([""] * len(df), index=df.index)
    return df[cols].fillna("").astype(str).agg(" | ".join, axis=1)


def to_num(s):
    return pd.to_numeric(s.astype(str).str.replace(r"[,+\s]", "", regex=True), errors="coerce")

# =====================================================================
# 価格 → スプレッド(bp) の換算
# =====================================================================

def rpv01(spread_bp, t):
    lam = spread_bp / 1e4 / (1 - RECOVERY)
    k = RISK_FREE + lam
    return (1 - math.exp(-k * t)) / k if k > 0 else t


def upfront_to_spread(upfront_pts, coupon_bp, t):
    """アップフロント（額面100に対するポイント、買い手が払う方向が正）をスプレッドbpに換算。
    フラットなハザードレートを仮定した近似（ISDA標準モデルと数bp程度ずれます）。"""
    target = upfront_pts / 100

    def f(s):
        return (s - coupon_bp) / 1e4 * rpv01(s, t) - target

    lo, hi = 0.1, 30000.0
    if f(lo) > 0 or f(hi) < 0:
        return float("nan")
    for _ in range(80):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def normalize_coupon(v):
    if pd.isna(v):
        return float("nan")
    v = abs(v)
    if v <= 0.2:      # 0.01 = 1% 形式
        return v * 1e4
    if v <= 20:       # 1 = 1% 形式
        return v * 100
    return v          # すでにbp


def row_spread(price, notation, coupon_bp, t, is_index_hy):
    """1取引分の価格をスプレッド(bp)に変換。"""
    if pd.isna(price):
        return float("nan")
    note = str(notation).lower() if notation is not None else ""
    v = float(price)

    def as_spread(x):
        # スプレッドの単位を大きさで判定：0.021=小数, 2.1=パーセント, 210=bp
        if abs(x) < 0.2:
            return x * 1e4
        if abs(x) < 20:
            return x * 100
        return x

    hy_px = v * 1e4 if abs(v) < 1 else v           # HY指数は価格（例 105.5、0.010550 と書かれることも）
    if is_index_hy and 50 <= hy_px <= 150:
        s = upfront_to_spread(100 - hy_px, coupon_bp, t)
    elif "basis" in note or note.strip() in ("3", "bps", "bp"):
        s = v * 1e4 if abs(v) < 1 else v
    elif "percent" in note or note.strip() in ("2", "%"):
        p = v * 100 if abs(v) <= 1.5 else v       # 0.02 → 2ポイント
        if 50 <= p <= 150:                         # 債券型の価格
            p = 100 - p
        s = upfront_to_spread(p, coupon_bp, t)
    else:                                          # 表記が無い場合は大きさで推定
        s = as_spread(v)
    return s if 5 <= s <= 20000 else float("nan")


def drop_outliers(hist):
    """直近の水準から極端に外れた日（単位の読み違いなど）を除く。"""
    keep = []
    for _, g in hist.sort_values("date").groupby("name"):
        vals, ok = [], []
        for v in g["spread_bp"]:
            ref = pd.Series(vals[-10:]).median() if len(vals) >= 3 else None
            good = ref is None or 0.4 <= v / ref <= 2.5
            ok.append(good)
            if good:
                vals.append(v)
        keep.append(g[ok])
    return pd.concat(keep) if keep else hist

# =====================================================================
# 1ファイル → 銘柄ごとの当日スプレッド
# =====================================================================

def last_coupon_date(d):
    """d より前の直近の標準クーポン日（3/6/9/12月の20日）。"""
    for back in range(0, 5):
        y, m = d.year, d.month - 3 * back
        while m <= 0:
            m += 12
            y -= 1
        q = (m - 1) // 3 * 3 + 3
        c = dt.date(y, q, 20)
        if c < d:
            return c
    return d - dt.timedelta(days=45)


def upfront_candidates(payment, notional, coupon_bp, t, eff):
    """「前払い金（UFRO）」だけが記録された取引から、スプレッドの候補を2つ作る。
    支払い方向が公開データに無いため、買い手払い・売り手払いの両方を計算する。"""
    c = payment / notional * 100                         # 現金の支払額（額面に対するポイント）
    acc = coupon_bp / 1e4 * (eff - last_coupon_date(eff)).days / 360 * 100   # 経過クーポン
    s_buyer = upfront_to_spread(c + acc, coupon_bp, t)   # 買い手が払った場合
    s_seller = upfront_to_spread(acc - c, coupon_bp, t)  # 売り手が払った場合
    ok = lambda x: not math.isnan(x) and 5 <= x <= 20000
    return (s_buyer if ok(s_buyer) else None, s_seller if ok(s_seller) else None)


def extract(path, source, refs=None):
    refs = refs or {}
    df = read_zip(path)
    if df.empty:
        return []
    day = dt.datetime.strptime(path.stem[-10:], "%Y_%m_%d").date()

    c_action = find_col(df, "action")
    c_exec = find_col(df, "execution") or find_col(df, "event", "timestamp")
    c_exp = find_col(df, "expiration") or find_col(df, "end", "date") or find_col(df, "maturity")
    c_price = find_col(df, "price", exclude=("notation", "unit", "currency"))
    c_pnote = find_col(df, "price", "notation", exclude=("currency",))
    c_spread = find_col(df, "spread", exclude=("notation", "currency"))
    c_snote = find_col(df, "spread", "notation", exclude=("currency",))
    c_coupon = find_col(df, "fixed", "rate", exclude=("notation",))
    c_pay = find_col(df, "other", "payment", "amount")
    c_ptype = find_col(df, "other", "payment", "type")
    c_notional = find_col(df, "notional", "amount", exclude=("effect",))
    c_eff = find_col(df, "effective", "date", exclude=("notional",))

    # 取消・訂正を除外
    if c_action:
        a = df[c_action].fillna("").str.upper()
        df = df[~a.str.contains("CANC|TERM|EROR|ERROR")]

    names = name_text(df)
    exec_d = pd.to_datetime(df[c_exec], errors="coerce", utc=True).dt.date if c_exec else pd.Series(day, index=df.index)
    exp_d = pd.to_datetime(df[c_exp], errors="coerce").dt.date if c_exp else None

    out = []
    for label, (pattern, default_coupon, src) in ENTITIES.items():
        if src != source:
            continue
        m = names.str.contains(pattern, flags=re.I, regex=True)
        sub = df[m]
        if sub.empty:
            continue
        values, pairs = [], []
        for idx, r in sub.iterrows():
            # 残存年数（5年物だけ使う）
            t = 5.0
            if exp_d is not None and pd.notna(exp_d[idx]) and pd.notna(exec_d[idx]):
                t = (exp_d[idx] - exec_d[idx]).days / 365.25
                if not (TENOR_MIN <= t <= TENOR_MAX):
                    continue
            coupon = normalize_coupon(to_num(pd.Series([r[c_coupon]])).iloc[0]) if c_coupon else float("nan")
            if not (coupon > 0):
                coupon = default_coupon
            s = float("nan")
            if c_spread and pd.notna(r[c_spread]) and str(r[c_spread]).strip():
                s = row_spread(to_num(pd.Series([r[c_spread]])).iloc[0], r[c_snote] if c_snote else "bp",
                               coupon, t, "hy" in label.lower() or "ハイイールド" in label)
            if math.isnan(s) and c_price:
                s = row_spread(to_num(pd.Series([r[c_price]])).iloc[0], r[c_pnote] if c_pnote else None,
                               coupon, t, "hy" in label.lower() or "ハイイールド" in label)
            if not math.isnan(s):
                values.append(s)
                continue
            # 価格もスプレッドも無い取引は、前払い金と想定元本から逆算する
            if c_pay and c_notional and c_ptype and "UFRO" in str(r[c_ptype]).upper():
                notional_txt = str(r[c_notional])
                if "+" in notional_txt:          # 想定元本が「5,000,000+」のように伏せられたものは使えない
                    continue
                pay = to_num(pd.Series([r[c_pay]])).iloc[0]
                notional = to_num(pd.Series([notional_txt])).iloc[0]
                eff = pd.to_datetime(r[c_eff], errors="coerce").date() if c_eff and pd.notna(r[c_eff]) else None
                if eff is None and pd.notna(exec_d[idx]):
                    eff = exec_d[idx] + dt.timedelta(days=1)
                if pd.notna(pay) and pay > 0 and pd.notna(notional) and notional > 0 and eff:
                    pairs.append(upfront_candidates(pay, notional, coupon, t, eff))
        # 支払い方向の判定：同じ日の価格ベースの値 → 無ければ前回の水準 → 無ければクーポン500の銘柄は買い手払い
        ref = float(pd.Series(values).median()) if values else refs.get(label)
        for buyer, seller in pairs:
            cands = [x for x in (buyer, seller) if x is not None]
            if not cands:
                continue
            if ref:
                best = min(cands, key=lambda x: abs(math.log(x / ref)))
                if 0.5 <= best / ref <= 2.0:
                    values.append(best)
            elif default_coupon >= 500 and buyer is not None:
                values.append(buyer)
        if values:
            # 外れ値に強い中央値を当日の値とする
            out.append({"date": day, "name": label,
                        "spread_bp": float(pd.Series(values).median()), "trades": len(values)})
    return out


# =====================================================================
# 履歴（抽出結果だけを data/history.csv に貯める。元のzipは消してよい）
# =====================================================================

def load_history():
    if HISTORY.exists():
        h = pd.read_csv(HISTORY, parse_dates=["date"])
        h["date"] = h["date"].dt.date
        return h
    return pd.DataFrame(columns=["date", "name", "spread_bp", "trades"])


def load_done():
    return set(DONE.read_text().split()) if DONE.exists() else set()


def update_history(asof, backfill, download_ok=True, keep_raw=True):
    """まだ処理していない日だけ取得・集計して履歴に追加する。"""
    if not VERSION_FILE.exists() or VERSION_FILE.read_text().strip() != DATA_VERSION:
        print("集計方法が変わったため、履歴を作り直します。")
        HISTORY.unlink(missing_ok=True)
        DONE.unlink(missing_ok=True)
        VERSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        VERSION_FILE.write_text(DATA_VERSION + "\n")
    hist = load_history()
    done = load_done()
    if backfill:
        n = backfill
    elif not done:
        n = WINDOW_DAYS + 3                       # 初回：約3か月分
    else:                                         # 前回から空いた分＋念のため1週間
        last = max(dt.date.fromisoformat(d) for d in done)
        n = min(max(7, (asof - last).days + 7), WINDOW_DAYS + 3)
    sources = sorted({v[2] for v in ENTITIES.values()})
    days = [asof - dt.timedelta(days=i) for i in range(n, -1, -1)]
    todo = [d for d in days if d.weekday() < 5 and d.isoformat() not in done]
    if not todo:
        return hist
    print(f"未処理の営業日: {len(todo)} 日")
    for day in todo:
        prev = hist[hist["date"] < day].sort_values("date")
        refs = prev.groupby("name")["spread_bp"].last().to_dict() if len(prev) else {}
        rows, got = [], 0
        for src in sources:
            path = download(src, day) if download_ok else None
            if path is None:
                cand = RAW_DIR / file_name(src, day)
                path = cand if cand.exists() else None
            if path is None:
                continue
            got += 1
            try:
                rows += extract(path, src, refs)
            except Exception as e:
                print(f"  ! {path.name} の読み込みに失敗: {e}")
            if not keep_raw:
                path.unlink(missing_ok=True)
            if download_ok:
                time.sleep(0.5)
        if got == 0:
            continue                      # 休日・未公開（次回また確認）
        hist = hist[hist["date"] != day]
        if rows:
            hist = pd.concat([hist, pd.DataFrame(rows)], ignore_index=True)
        if got == len(sources):
            done.add(day.isoformat())
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    hist = hist.sort_values(["date", "name"])
    hist.to_csv(HISTORY, index=False)
    DONE.write_text("\n".join(sorted(done)) + "\n")
    return hist


def to_wide(hist, start, end):
    h = drop_outliers(hist)
    h = h[(h["date"] >= start) & (h["date"] <= end)]
    if h.empty:
        return pd.DataFrame()
    return h.pivot_table(index="date", columns="name", values="spread_bp").sort_index()

# =====================================================================
# グラフ
# =====================================================================

def setup_japanese_font():
    import matplotlib
    try:
        import japanize_matplotlib  # noqa: F401  (pip install japanize-matplotlib)
        return
    except ImportError:
        pass
    from matplotlib import font_manager
    for f in ["Noto Sans CJK JP", "Hiragino Sans", "Hiragino Kaku Gothic ProN", "Yu Gothic",
              "Meiryo", "IPAexGothic", "IPAGothic", "MS Gothic"]:
        if any(f == x.name for x in font_manager.fontManager.ttflist):
            matplotlib.rcParams["font.family"] = f
            return
    print("  ! 日本語フォントが見つかりません。pip install japanize-matplotlib を推奨します。")


COLORS = ["#7b1f2e", "#b05fb0", "#2e8b3a", "#555555", "#d08a1e", "#333333", "#888888",
          "#1aa3a3", "#d48a9a", "#b5b52a", "#c9a36b", "#8fa8c8", "#aaaaaa", "#1f3b5c", "#8fd18f"]


def spread_labels(values, min_gap):
    """右端のラベルが重ならないよう、縦位置を少しずつずらす。"""
    order = sorted(range(len(values)), key=lambda i: values[i])
    pos = [0.0] * len(values)
    last = -1e18
    for i in order:
        pos[i] = max(values[i], last + min_gap)
        last = pos[i]
    return pos


def plot(wide, asof, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    from matplotlib.transforms import blended_transform_factory
    setup_japanese_font()

    latest = wide.ffill().iloc[-1].dropna()
    hy = [n for n in latest.index if latest[n] >= HY_THRESHOLD_BP]
    ig = [n for n in latest.index if latest[n] < HY_THRESHOLD_BP]
    color = {n: COLORS[i % len(COLORS)] for i, n in enumerate(ENTITIES)}

    fig, axes = plt.subplots(2, 1, figsize=(13, 10), sharex=True)
    fig.suptitle(f"AI関連企業CDS（5年）　日次推移（直近3か月）　基準日 {asof:%y/%m/%d}", fontsize=14)
    panels = [(axes[0], hy, f"ハイイールド債の水準（{HY_THRESHOLD_BP}bp以上）"),
              (axes[1], ig, f"投資適格債の水準（{HY_THRESHOLD_BP}bp未満）")]

    x = pd.to_datetime(wide.index)
    for ax, names, title in panels:
        ax.set_title(title, loc="left", fontsize=11)
        ax.set_ylabel("スプレッド（bp）")
        ax.grid(alpha=0.3)
        if not names:
            ax.text(0.5, 0.5, "該当銘柄なし", transform=ax.transAxes, ha="center", color="gray")
            continue
        names = sorted(names, key=lambda n: -latest[n])
        for n in names:
            s = wide[n]
            ok = s.notna().values
            ax.plot(x[ok], s[ok].values, color=color[n], lw=1.8, marker="o", ms=2.5)
        lo, hi = ax.get_ylim()
        ys = spread_labels([latest[n] for n in names], (hi - lo) * 0.045)
        tr = blended_transform_factory(ax.transAxes, ax.transData)
        for n, y in zip(names, ys):
            ax.plot([1.0, 1.015], [latest[n], y], transform=tr, color=color[n], lw=0.8, clip_on=False)
            ax.text(1.02, y, f"{n} {latest[n]:.1f}", transform=tr, va="center",
                    fontsize=9, color=color[n], clip_on=False)
        ax.set_ylim(lo, hi)

    axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%m/%d"))
    axes[1].xaxis.set_major_locator(mdates.DayLocator(bymonthday=(1, 15)))
    plt.setp(axes[1].get_xticklabels(), rotation=30)
    fig.text(0.01, 0.005, "出所: DTCC Public Price Dissemination（約定ベース、当日中央値）。"
             "取引の無い日は前後を直線で結んでいます。", fontsize=8, color="gray")
    fig.tight_layout(rect=(0, 0.02, 0.86, 0.97))
    fig.savefig(path, dpi=150)
    plt.close(fig)

# =====================================================================
# 前日比・前週比のまとめ
# =====================================================================

def summary(wide, trades):
    ff = wide.ffill()
    last = ff.iloc[-1]
    prev = ff.iloc[-2] if len(ff) > 1 else last
    week = ff[ff.index <= ff.index[-1] - dt.timedelta(days=7)]
    week = week.iloc[-1] if len(week) else ff.iloc[0]
    last_trade = {n: wide[n].last_valid_index() for n in wide.columns}
    df = pd.DataFrame({
        "最新(bp)": last.round(1),
        "前日比": (last - prev).round(1),
        "前週比": (last - week).round(1),
        "最終取引日": pd.Series(last_trade),
        "期間中の取引日数": wide.notna().sum(),
    }).sort_values("最新(bp)", ascending=False)
    return df

# =====================================================================
# スマホで見るためのWebページ
# =====================================================================

def write_html(table, last_day):
    from html import escape
    from zoneinfo import ZoneInfo
    now = dt.datetime.now(ZoneInfo("Asia/Tokyo"))

    def chg(v):
        if pd.isna(v):
            return "<td>-</td>"
        cls = "up" if v > 0 else "down" if v < 0 else ""
        return f'<td class="{cls}">{v:+.1f}</td>'

    rows = "\n".join(
        f"<tr><th>{escape(str(n))}</th><td>{r['最新(bp)']:.1f}</td>{chg(r['前日比'])}{chg(r['前週比'])}"
        f"<td class='d'>{'' if pd.isna(r['最終取引日']) else pd.Timestamp(r['最終取引日']).strftime('%m/%d')}</td></tr>"
        for n, r in table.iterrows())
    html = f"""<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI関連企業 CDS 日次レポート</title>
<style>
 body{{font-family:-apple-system,"Hiragino Sans","Noto Sans JP",sans-serif;margin:0;padding:12px;background:#fafafa;color:#222}}
 h1{{font-size:18px;margin:4px 0}} .meta{{color:#777;font-size:12px;margin-bottom:10px}}
 img{{width:100%;height:auto;background:#fff;border:1px solid #ddd}}
 table{{border-collapse:collapse;width:100%;margin-top:12px;font-size:14px;background:#fff}}
 th,td{{padding:6px 8px;border-bottom:1px solid #eee;text-align:right}} th{{text-align:left;font-weight:500}}
 thead th{{background:#f0f0f0;font-size:12px;text-align:right;white-space:nowrap}} thead th:first-child{{text-align:left}}
 .up{{color:#c0392b}} .down{{color:#1e7e34}} .d{{color:#888;font-size:12px}}
 .note{{color:#888;font-size:11px;margin-top:10px;line-height:1.5}}
</style></head><body>
<h1>AI関連企業 CDS（5年）</h1>
<div class="meta">基準日 {last_day:%Y/%m/%d}　／　更新 {now:%Y/%m/%d %H:%M}（日本時間）</div>
<a href="latest.png"><img src="latest.png?v={now:%Y%m%d%H%M}" alt="CDSグラフ"></a>
<table><thead><tr><th>銘柄</th><th>最新bp</th><th>前日比</th><th>前週比</th><th>最終取引</th></tr></thead>
<tbody>
{rows}
</tbody></table>
<div class="note">赤＝スプレッド拡大（信用リスク上昇）、緑＝縮小。出所: DTCC Public Price Dissemination（約定ベースの当日中央値）。
取引が無い日は前回値のまま表示しています。<a href="cds_daily.csv">CSVをダウンロード</a></div>
</body></html>
"""
    (OUT_DIR / "index.html").write_text(html, encoding="utf-8")

# =====================================================================

def inspect(asof, days=10):
    """銘柄名の表記や列の中身を確認するための診断（docs/inspect.txt に保存して使う）。"""
    probes = {"CoreWeave": r"weave|crwv", "Equinix": r"equinix", "Oracle(all)": r"oracle",
              "SoftBank": r"softbank", "CDX HY": r"cdx.{0,4}na.{0,4}hy"}
    for src in ("sec", "cftc"):
        frames = []
        for i in range(1, days + 1):
            d = asof - dt.timedelta(days=i)
            if d.weekday() >= 5:
                continue
            path = download(src, d)
            if path:
                f = read_zip(path)
                f.insert(0, "_file_date", d.isoformat())
                frames.append(f)
        if not frames:
            print(f"{src.upper()}: ファイルなし")
            continue
        df = pd.concat(frames, ignore_index=True)
        print(f"\n===== {src.upper()} 直近{len(frames)}営業日 ({len(df)} 行) =====")
        print("列名:", list(df.columns))
        print("\n銘柄名の列として使っている列:",
              [c for c in df.columns if any(k in c.lower() for k in
               ("underl", "entity", "fisn", "product", "index", "reference", "asset"))])
        alltext = df.fillna("").astype(str).agg(" | ".join, axis=1)
        for label, pat in probes.items():
            m = alltext.str.contains(pat, case=False, regex=True)
            print(f"\n--- {label}: {int(m.sum())} 行 ---")
            if m.any():
                print(df[m].head(4).T.to_string())
        top = name_text(df).str.slice(0, 150).value_counts().head(60)
        print("\nよく出る銘柄名（上位60）:")
        print(top.to_string())


def main():
    ap = argparse.ArgumentParser(description="AI関連企業 CDS 日次レポート")
    ap.add_argument("--backfill", type=int, default=0, help="過去N日分をまとめて取得（初回は自動で約3か月分）")
    ap.add_argument("--no-download", action="store_true", help="ダウンロードせず手元のzipだけ使う")
    ap.add_argument("--delete-raw", action="store_true", help="集計後に元のzipを消す（GitHub用）")
    ap.add_argument("--asof", help="基準日 YYYY-MM-DD（省略時は今日）")
    ap.add_argument("--inspect", action="store_true", help="列名と銘柄名を表示して終了")
    args = ap.parse_args()

    asof = dt.date.fromisoformat(args.asof) if args.asof else dt.date.today()
    if args.inspect:
        inspect(asof)
        return

    hist = update_history(asof, args.backfill, download_ok=not args.no_download,
                          keep_raw=not args.delete_raw)
    wide = to_wide(hist, asof - dt.timedelta(days=WINDOW_DAYS), asof)
    if wide.empty:
        print("対象銘柄のデータがありません。--inspect で銘柄名の表記を確認してください。")
        sys.exit(1)

    OUT_DIR.mkdir(exist_ok=True)
    last_day = wide.index[-1]
    png = OUT_DIR / "latest.png"
    wide.round(2).to_csv(OUT_DIR / "cds_daily.csv", encoding="utf-8-sig")
    plot(wide, last_day, png)
    table = summary(wide, None)
    write_html(table, last_day)

    print(f"\n基準日 {last_day:%Y-%m-%d} の CDS（5年）")
    print(table.to_string())
    missing = [n for n in ENTITIES if n not in wide.columns]
    if missing:
        print("\n期間中に取引が見つからなかった銘柄:", "、".join(missing))
    print(f"\nグラフ: {png}\nページ: {OUT_DIR / 'index.html'}")


if __name__ == "__main__":
    main()
