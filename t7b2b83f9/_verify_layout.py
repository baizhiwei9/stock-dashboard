# -*- coding: utf-8 -*-
"""用 Playwright 实测渲染合并报告：按真实网格（处理 colspan/rowspan）逐列宽一致性 + 折行检测。"""
import json, os, sys
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
HTML = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    HERE, "out", "缠论与六壬_下周方向合并预测_2026-10-23.html")

JS = r"""
() => {
  const out = [];
  document.querySelectorAll('table').forEach((tb, ti) => {
    const rows = [...tb.querySelectorAll('tr')];
    // 构建网格：occupancy[i][j] = cell
    const grid = [];
    rows.forEach((r, ri) => {
      grid[ri] = grid[ri] || [];
      let ci = 0;
      [...r.querySelectorAll('th,td')].forEach(cell => {
        while (grid[ri][ci]) ci++;
        const cs = cell.colSpan || 1, rs = cell.rowSpan || 1;
        for (let dr = 0; dr < rs; dr++) {
          grid[ri+dr] = grid[ri+dr] || [];
          for (let dc = 0; dc < cs; dc++) grid[ri+dr][ci+dc] = cell;
        }
        ci += cs;
      });
    });
    const ncol = Math.max(...grid.map(r => r.length));
    const colw = Array.from({length: ncol}, () => new Set());
    const wraps = [], overflow = [];
    grid.forEach((row, ri) => {
      row.forEach((cell, ci) => {
        if (!cell) return;
        const rc = cell.getBoundingClientRect();
        const cs = cell.colSpan || 1;
        // 只记录 colSpan=1 的单元格，避免跨列污染列宽
        if (cs === 1 && rc.width > 0) colw[ci].add(Math.round(rc.width));
        if (cell.scrollHeight > cell.clientHeight + 2)
          wraps.push({r: ri, c: ci, t: (cell.innerText||'').slice(0,26), sh: cell.scrollHeight, ch: cell.clientHeight});
        if (cell.scrollWidth > cell.clientWidth + 2)
          overflow.push({r: ri, c: ci, t: (cell.innerText||'').slice(0,26), sw: cell.scrollWidth, cw: cell.clientWidth});
      });
    });
    const widths = colw.map(s => [...s]);
    out.push({idx: ti, cls: tb.className || '(none)', nrow: rows.length, ncol,
              inconsistent: widths.some(w => w.length > 1),
              widths: widths.map(w => w.length === 1 ? w[0] : w),
              wraps, overflow});
  });
  return out;
}
"""

with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox"])
    pg = b.new_page(viewport={"width": 1180, "height": 1400})
    pg.goto("file://" + HTML)
    pg.wait_for_timeout(600)
    data = pg.evaluate(JS)
    pg.screenshot(path=os.path.join(HERE, "out", "_chk_full.png"), full_page=True)
    b.close()

for d in data:
    flag = "  <<< 不一致" if d["inconsistent"] else ""
    print(f"[{d['idx']:>2}] {d['cls']:<6} {d['nrow']:>2}行×{d['ncol']}列  列宽={d['widths']}  折行={len(d['wraps'])} 溢出={len(d['overflow'])}{flag}")
print("\n=== SUMMARY ===")
print("tables:", len(data),
      "| 不一致:", [d["idx"] for d in data if d["inconsistent"]],
      "| 折行合计:", sum(len(d["wraps"]) for d in data),
      "| 溢出合计:", sum(len(d["overflow"]) for d in data))
for d in data:
    for w in d["wraps"]:
        print("WRAP", d["idx"], d["cls"], w)
    for o in d["overflow"]:
        print("OVF ", d["idx"], d["cls"], o)