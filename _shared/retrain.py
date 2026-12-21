#!/usr/bin/env python3
"""按「上次训练时间 + 间隔」触发重训，失败不覆盖现有模型。

配置：
[retrain]
interval_weeks = 2
train_cmd = "python train.py --out {version_dir}"
models_dir = "/path/models"
state_file = "/path/state/last_train.json"
prune_keep = 0        # 0 表示不清理旧版本

用法：
  python retrain.py --config config.toml [--force] [--dry-run]
"""
from __future__ import annotations
import argparse, json, subprocess, sys, tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))


def load_state(p: Path) -> dict:
    if p.exists():
        try:
            return json.loads(p.read_text("utf-8"))
        except Exception:
            return {}
    return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    cfg = tomllib.load(open(a.config, "rb"))["retrain"]
    interval = timedelta(weeks=float(cfg.get("interval_weeks", 2)))
    models_dir = Path(cfg["models_dir"]).expanduser()
    state_file = Path(cfg["state_file"]).expanduser()
    state = load_state(state_file)
    now = datetime.now(TZ)

    last = state.get("last_train")
    if last and not a.force:
        due = datetime.fromisoformat(last) + interval
        if now < due:
            print(f"SKIP last_train={last} next_due={due.isoformat(timespec='seconds')}")
            return 0

    version = now.strftime("v%Y%m%d%H%M")
    version_dir = models_dir / version
    cmd = cfg["train_cmd"].replace("{version_dir}", str(version_dir))
    print(f"TRAIN version={version} cmd={cmd}")
    if a.dry_run:
        return 0

    version_dir.parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if p.returncode != 0:
        print((p.stderr or p.stdout or "").strip()[-500:])
        print(f"FAIL rc={p.returncode}；保留原模型，不更新状态")
        return p.returncode

    # 原子切 latest：只在训练成功后移动
    latest = models_dir / "latest"
    tmp = models_dir / ".latest.tmp"
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    tmp.symlink_to(version)
    tmp.replace(latest)

    state_file.parent.mkdir(parents=True, exist_ok=True)
    state.update(last_train=now.isoformat(timespec="seconds"), version=version, train_cmd=cmd)
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")
    print(f"OK version={version} state={state_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
