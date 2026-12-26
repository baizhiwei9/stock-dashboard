# -*- coding: utf-8 -*-
"""三份日报生成器：MACD 宽基覆盖口径回归测试。

覆盖评审 #356：宽基部分失败被容忍后，报告/卡片文案不再写死 /5 或「五宽基」，
分母用动态宽基数，缺失宽基显式列出原因。
"""
import ast
import os
import re

REPORTS = [
    os.path.join("case", "margin_detail", "build_report.py"),
    os.path.join("case", "margin_flow", "build_report.py"),
    os.path.join("tasks", "t2b36cd2d", "build_report.py"),
]
ORDER = ["沪深300", "中证500", "中证1000", "创业板", "科创50"]
HERE = os.path.dirname(os.path.abspath(__file__))


def _helpers(rel):
    path = os.path.join(HERE, rel)
    tree = ast.parse(open(path, encoding="utf-8").read())
    nodes = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name in ("_macd_n_bases", "_macd_missing_note")]
    assert len(nodes) == 2, rel
    ns = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), path, "exec"), ns)
    return ns, open(path, encoding="utf-8").read()


def test_dynamic_bases_and_missing_note_for_all_reports():
    for rel in REPORTS:
        ns, src = _helpers(rel)
        n_bases, missing_note = ns["_macd_n_bases"], ns["_macd_missing_note"]
        bases = {"沪深300": {}, "中证500": {}, "中证1000": {}}
        macd = {
            "n_bases": 3,
            "bases": bases,
            "missing_bases": {
                "创业板": {"error": "有效交易日不足（10 行）"},
                "科创50": {"error": "配置 ETF 全部缺失", "missing_codes": ["588000.SH"]},
            },
        }
        assert n_bases(macd, ORDER) == 3
        assert n_bases({"bases": bases}, ORDER) == 3
        assert n_bases({}, ORDER) == 0
        note = missing_note(macd, ORDER)
        assert "创业板" in note and "有效交易日不足（10 行）" in note
        assert "科创50" in note and "588000.SH" in note
        # 没有缺失时不提示；旧快照没有 missing_bases 时仍给出兜底原因
        full = {n: {} for n in ORDER}
        assert missing_note({"bases": full}, ORDER) == ""
        fallback = missing_note({"bases": bases}, ORDER)
        assert "创业板" in fallback and "未产出序列" in fallback

        # 三份同步：文案里不再硬编码 /5 与「五宽基」，且实际调用动态助手
        assert not re.search(r"/5(?![0-9])", src), rel
        assert "五宽基" not in src
        assert "_macd_n_bases(MACD, MACD_ORDER)" in src
        assert "_macd_missing_note(MACD, MACD_ORDER)" in src
