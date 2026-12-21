# -*- coding: utf-8 -*-
"""周度管线 · 前视自检：把序列截断到某日重算，应与全量运行在该日及之前完全一致。

检查点自动从可得周五中均匀取 5 个（含最新决策日），结果写入 out/verify_weekly.json，
供合并报告引用（避免报告里的自检日期写死）。
"""
import os, sys, json
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")
sys.path.insert(0, HERE)
from run_weekly import run_index, INDICES


def signal_cols(df):
    return [c for c in df.columns if c.startswith(("cls", "daily_", "h60_", "m30_")) and
            c not in ("daily_type", "h60_type", "m30_type")]


def checkpoints(fridays):
    """从可得周五中均匀取 5 个检查点（含首尾），不足 5 个则全取。"""
    n = len(fridays)
    if n <= 5:
        return list(fridays)
    idx = sorted({round(i * (n - 1) / 4) for i in range(5)})
    return [fridays[i] for i in idx]


def main():
    full = {}
    for code, name in INDICES.items():
        _, df = run_index(code, name)
        full[code] = df.set_index("date")

    fridays = sorted(full[list(INDICES)[0]].index.tolist())
    dates = checkpoints(fridays)
    print("检查点:", " / ".join(dates))

    ok_all = True
    detail = []
    for d in dates:
        os.environ["CHAN_END"] = d
        row = {"日期": d, "各指数": {}}
        for code, name in INDICES.items():
            _, df = run_index(code, name)
            sub = df.set_index("date")
            cols = signal_cols(sub)
            common = [x for x in sub.index if x <= d]
            diffs = []
            for x in common:
                if x not in full[code].index:
                    diffs.append((x, "缺行"))
                    continue
                for c in cols:
                    a, b = full[code].loc[x, c], sub.loc[x, c]
                    if pd.isna(a) and pd.isna(b):
                        continue
                    if str(a) != str(b):
                        diffs.append((x, c, str(a), str(b)))
            ok = len(diffs) == 0
            ok_all &= ok
            row["各指数"][code] = {"共同决策日": len(common), "差异": len(diffs),
                                   "判定": "PASS" if ok else "FAIL"}
            print(f"  {code} 截断至 {d}: 共同决策日 {len(common):>3}  差异 {len(diffs)}  "
                  f"{'PASS' if ok else 'FAIL'}")
            for x in diffs[:5]:
                print("     ", x)
        detail.append(row)
        os.environ.pop("CHAN_END", None)

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "verify_weekly.json"), "w", encoding="utf-8") as f:
        json.dump({"checkpoints": dates, "result": "PASS" if ok_all else "FAIL",
                   "detail": detail}, f, ensure_ascii=False, indent=2)
    print("前视自检总判定:", "PASS" if ok_all else "FAIL")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())