"""发布按头模和指定靶点查看的三视图与结果清单。"""

from collections import defaultdict
import csv
from datetime import datetime
import json
from math import isclose
from pathlib import Path
import re
from shutil import copyfile
from typing import Any
from urllib.parse import unquote, urlsplit


SCREENING = {f"{code:02d}" for code in range(4, 13)} | {"20"}
SEARCH = {"15", "16"}
DECISIONS = {"improved": "通过改善门槛", "maintained": "保持", "failed": "未通过", "indeterminate": "不可判定"}
COMPARISON_16 = Path("results/16/run-002/comparison")


def read_rows(path: Path) -> list[dict[str, str]]:
    """读取带字段名的研究结果表。"""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def selected_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """保留指定靶点的选中布局、同靶参照和各项诊断场。"""
    selected = []
    for entry in entries:
        code = entry["experiment"]
        if code == "pool" or (code == "04" and entry["title"].startswith("定位线索")):
            continue
        if code == "20" and not entry["title"].endswith("shift00 · 排名 1"):
            continue
        group = {"03": "baseline"}.get(code, "screening" if code in SCREENING else "search" if code in SEARCH else "diagnostic")
        selected.append(entry | {"group": group, "id": len(selected), "pairs": []})
    return selected


def add_pair(
    candidate: dict[str, Any], reference: dict[str, Any], raw: dict[str, str], path: Path, root: Path, label: str,
) -> None:
    """登记原表配对，核对两端图像与原表的目标及指标相同。"""
    if (candidate["subject"], candidate["target"]) != (reference["subject"], reference["target"]):
        raise ValueError(f"配对跨越头模或靶区 {path}")
    for entry, prefix in ((candidate, ""), (reference, "reference_")):
        for name, column in (("distance", "D_hot_mm"), ("coverage", "Cov010"), ("spill", "Vout010")):
            source_value = raw.get(prefix + column, "NA")
            if source_value in ("", "NA"):
                continue
            expected = float(source_value)
            if entry[name] is None:
                entry[name] = expected
            elif not isclose(entry[name], expected, abs_tol=1e-7, rel_tol=1e-8):
                raise ValueError(f"图项指标与配对来源不一致 {path} {entry['title']} {column}")
    candidate["pairs"].append({"reference_id": reference["id"], "reference_title": reference["title"],
                              "label": label, "table": path.relative_to(root).as_posix(),
                              "delta_distance": candidate["distance"] - reference["distance"],
                              "delta_coverage_pp": 100 * (candidate["coverage"] - reference["coverage"]),
                              "delta_spill_cm3": (candidate["spill"] - reference["spill"]) / 1000,
                              "decision": DECISIONS.get(raw["decision"], raw["decision"]),
                              "reason": "" if raw["reason"] == "NA" else raw["reason"]})


def attach_pairs(selected: list[dict[str, Any]], root: Path, arms: dict[str, str]) -> None:
    """用原配对表给各靶的首选和搜索胜者添加同条件参照。"""
    by_case = defaultdict(list)
    for entry in selected:
        by_case[entry["experiment"], entry["subject"], entry["target"]].append(entry)
    for code in sorted(SCREENING):
        path = root / "results" / code / "run-001/paired.csv"
        for raw in read_rows(path):
            group = by_case[code, raw["subject"], raw["target"]]
            matched = []
            for prefix in ("", "reference_"):
                name = raw[prefix + "arm"]
                title = arms.get(name, name)
                if code == "20":
                    title += " · shift00 · 排名 1"
                token = raw[prefix + "case_id"].rsplit(":", 1)[-1]
                entry, = (item for item in group if item["title"] == title and item["token"] == token)
                matched.append(entry)
            matched[1]["reference"] = True
            add_pair(matched[0], matched[1], raw, path, root, "固定候选库配对")
    path = root / "results/15/run-001/paired.csv"
    for raw in read_rows(path):
        group = by_case["15", raw["subject"], raw["target"]]
        prefix = f"{arms[raw['method']]} · 种子组 {raw['seed_group']} · "
        candidate, = (item for item in group if item["title"] == prefix + arms[raw["arm"]])
        reference, = (item for item in group if item["title"] == prefix + arms[raw["reference_arm"]])
        add_pair(candidate, reference, raw, path, root, "同路线、同种子组")
    path = root / COMPARISON_16 / "paired.csv"
    if not path.is_file():
        return
    for raw in read_rows(path):
        key = raw["case_id"].split("_", 2)
        group = by_case["16", key[0], key[1]]
        method = arms[raw["receiver"]]
        candidate_title = f"{method} · {arms[raw['arm']]}"
        reference_title = f"{method} · {arms['random']}"
        label = "同有效评价预算"
        if raw["comparison"] == "from_zero_time_boundary":
            reference_title = candidate_title + " · 从零计时对照"
            label = "从零计时对照"
        elif raw["comparison"] != "cached_donor":
            raise ValueError(f"未登记的 16 配对类型 {raw['comparison']}")
        candidate = next((item for item in group if item["title"] == candidate_title), None)
        reference = next((item for item in group if item["title"] == reference_title), None)
        if candidate and reference and raw["D_hot_mm"] not in ("", "NA") and raw["reference_D_hot_mm"] not in ("", "NA"):
            add_pair(candidate, reference, raw, path, root, label)


def comparison_status(root: Path, arms: dict[str, str]) -> dict[str, Any]:
    """汇总 16 的运行状态与缺少场图的失败臂。"""
    folder = root / COMPARISON_16
    run = json.loads((folder / "run.json").read_text(encoding="utf-8-sig"))
    failures = []
    for row in read_rows(folder / "warm_start.csv"):
        if row["status"] != "failed":
            continue
        name = "未修复跨路供体" if row["arm"] == "cross" else arms[row["arm"]]
        reason = row["reason"]
        if "partly overlaps with invalid skin region" in reason:
            reason = "电极部分落在有效头皮区域之外，放置检查失败"
        failures.append({"name": f"{arms[row['receiver']]} · {name}", "reason": reason})
    controls = read_rows(folder / "cold_restart.csv")
    return {"finished": bool(run["finished_at"]), "passed": run["passed"], "failed": run["failed"],
            "pending": run["pending"], "controls": sum(row["status"] == "ok" for row in controls),
            "failures": failures, "report": (COMPARISON_16 / "report.md").as_posix()}


def reference_montages(selected: list[dict[str, Any]], root: Path, roc0_title: str) -> dict[int, dict[str, Any]]:
    """按场来源读取原生基线和 ROC0 实际使用的有符号电流。"""
    montages = {}
    by_source = {}
    for row in selected:
        if row["group"] != "baseline" and row["title"] != roc0_title:
            continue
        source = row["source"]
        if source not in by_source:
            receipt_path = (root / source).with_suffix(".json")
            receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
            config_path = root / "simulations" / Path(receipt["source"]).name / "params.json"
            config = json.loads(config_path.read_text(encoding="utf-8-sig"))
            by_source[source] = {"A": config["electrode_A"], "B": config["electrode_B"],
                                 "config": config_path.relative_to(root).as_posix()}
        montages[row["id"]] = by_source[source]
    return montages


def copy_evidence(root: Path, out: Path, files: set[str], reports: set[str]) -> None:
    """按研究根目录的相对路径复制证据，保留报告的本地链接。

    Parameters
    ----------
    root, out : Path
        研究根目录和图集目录。副本写入图集的 evidence 子目录。
    files, reports : set of str
        页面引用的结果及参数文件，以及需要一并收录直接本地引用的报告。
    """
    root = root.resolve()
    sources = {Path(relative) for relative in files | reports}
    for relative in sorted(reports):
        report = root / relative
        for match in re.findall(r"\]\(([^)\r\n]+)\)", report.read_text(encoding="utf-8-sig")):
            link = urlsplit(match)
            if link.scheme or link.netloc or not link.path:
                continue
            target = (report.parent / unquote(link.path)).resolve()
            if target.is_relative_to(root) and target.is_file():
                sources.add(target.relative_to(root))
    for relative in sorted(sources):
        source = (root / relative).resolve()
        if relative.is_absolute() or ".." in relative.parts or not source.is_relative_to(root):
            raise ValueError(f"证据路径超出研究目录 {relative}")
        destination = out / "evidence" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".tmp")
        copyfile(source, temporary)
        temporary.replace(destination)


def publish_targeted(
    entries: list[dict[str, Any]], root: Path, out: Path, targets: dict[str, str],
    experiments: dict[str, str], arms: dict[str, str],
) -> None:
    """收录两套页面的证据，写出主入口及同靶配对清单。"""
    selected = selected_entries(entries)
    attach_pairs(selected, root, arms)
    reports = {row["experiment"]: row["report_path"] for row in read_rows(root / "results/index.csv")
               if (root / row["report_path"]).is_file()}
    data = {"entries": selected, "targets": targets, "experiments": experiments, "roc0_title": arms["roc0"],
            "reports": reports,
            "montages": reference_montages(selected, root, arms["roc0"]),
            "comparison16": comparison_status(root, arms),
            "snapshot": datetime.now().astimezone().isoformat(timespec="minutes")}
    evidence_files = {entry["table"] for entry in entries}
    evidence_files.update(pair["table"] for entry in selected for pair in entry["pairs"])
    evidence_files.update(montage["config"] for montage in data["montages"].values())
    copy_evidence(root, out, evidence_files, set(reports.values()) | {data["comparison16"]["report"]})
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    html = out / "index.html"
    temp_html = out / "index.html.tmp"
    temp_html.write_text(HTML.replace("@@DATA@@", encoded), encoding="utf-8")
    temp_csv = out / "manifest.csv.tmp"
    with temp_csv.open("w", encoding="utf-8-sig", newline="") as stream:
        fields = tuple(key for key in selected[0] if key != "pairs")
        comparison = ("reference_id", "reference_title", "label", "table", "delta_distance", "delta_coverage_pp",
                      "delta_spill_cm3", "decision", "reason")
        writer = csv.DictWriter(stream, fieldnames=fields + tuple(f"pair_{key}" for key in comparison))
        writer.writeheader()
        for entry in selected:
            record = {key: entry[key] for key in fields}
            for pair in entry["pairs"] or [{}]:
                writer.writerow(record | {f"pair_{key}": value for key, value in pair.items()})
    temp_csv.replace(out / "manifest.csv")
    temp_html.replace(html)
    print(f"已发布同靶汇总 {len(selected)} 项图文，{sum(len(row['pairs']) for row in selected)} 项配对。", flush=True)


HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>TI 同靶场强对照</title>
<style>
:root{color-scheme:light;font:16px/1.55 "Microsoft YaHei",system-ui,sans-serif;color:#18334a;background:#ecf1f6}
*{box-sizing:border-box}body{margin:0}main{width:min(1420px,100%);margin:auto;padding:24px 26px 50px}
header{margin-bottom:20px}h1{font-size:clamp(1.8rem,4vw,2.5rem);margin:0 0 5px}h2{font-size:1.15rem;margin:0}h3{font-size:1rem;margin:0}
p{margin:.45em 0}small,.subtle{font-size:.87rem;color:#516378}a{color:#065b70}a:hover{text-decoration-thickness:2px}
.controls,.table-wrap,.panel{background:#fff;border:1px solid #d2dfe9;border-radius:12px}.controls{padding:14px 18px;display:flex;flex-wrap:wrap;gap:12px 22px;margin-bottom:22px}
.filter-note{flex:1 0 100%;margin:0}
label{display:grid;gap:4px;font-size:.88rem}select{font:inherit;min-width:130px;padding:6px 10px;border:1px solid #a9bacb;border-radius:6px;background:#fff;color:#18334a}
.section-head{display:flex;align-items:baseline;justify-content:space-between;gap:5px 16px;flex-wrap:wrap;margin:20px 0 8px}
.cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.panel{padding:11px 13px 8px;scroll-margin-top:12px;min-width:0}
.panel:target{outline:3px solid #168e9d}.panel img{display:block;width:100%;height:auto;margin:8px 0 4px;border-radius:3px}
.metrics{display:flex;flex-wrap:wrap;gap:2px 14px;font-size:.88rem}.panel b,td{font-variant-numeric:tabular-nums}
.montage{display:flex;flex-wrap:wrap;gap:2px 16px;padding:3px 0;font-size:.87rem;font-variant-numeric:tabular-nums;color:#324d64}
.montage span{white-space:nowrap}.montage b{margin-right:.45em;color:#18334a}
.roc0-note{margin:8px 0;padding:4px 9px;border-left:3px solid #168e9d;background:#f2f7fa;font-size:.87rem;color:#324d64}
.score-explainer{margin-top:10px;padding:10px 12px;background:#f2f7fa;border:1px solid #d2dfe9;border-radius:8px;font-size:.9rem}
.score-explainer dl{margin:.65em 0}.score-explainer dt{font-weight:700;margin-top:.5em}.score-explainer dd{margin:.15em 0 0}
#baseline-explanation:not(:empty){margin-bottom:10px}
.table-wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;text-align:left;font-size:.9rem}th,td{padding:8px 10px;border-bottom:1px solid #e4ebf1;vertical-align:top}
th{background:#f2f6f9;white-space:nowrap}tbody tr:last-child td{border-bottom:0}.good{color:#006b59}.bad{color:#a33d30}
details{background:#f8fbfc;border:1px solid #d2dfe9;border-radius:10px;margin:10px 0;padding:9px 12px}summary{cursor:pointer;font-weight:600}details .cards{margin-top:10px}
footer{margin-top:22px;font-size:.87rem;color:#516378}footer a{margin-right:14px}.pairs{white-space:nowrap}.comparison{min-width:175px}
@media(max-width:820px){main{padding:15px 10px 35px}.cards{grid-template-columns:minmax(0,1fr)}th,td{padding:6px 8px}}
</style></head><body><main>
<header><h1>TI 同靶场强对照</h1><p>固定头模和靶点，对照原生基线与各方案选中的布局。</p>
<section id="study-conclusion" class="score-explainer" aria-labelledby="study-conclusion-title">
<h2 id="study-conclusion-title">深部聚焦性结论 <small>截至 2026-12-03</small></h2>
<p><strong>已评估的深部主热点中心均在靶外，目前尚未证实有方案能在维持靶内覆盖和控制靶外超阈的同时改善深部定位。</strong></p>
<p>03 的 24 个深部原生结果均未命中。04、05 在同一固定电流候选库中与 ROC0 比较，72 组深部配对中有 8 组把主热点移近至少 2 mm，0 组同时满足覆盖、靶内场强和靶外约束。</p>
<p>例如 sub2 背侧尾状核的主热点距靶从 23.21 mm 缩到 1.04 mm，靶内覆盖从 79.67% 降到 22.88%。sub2 苍白球有布局能将主热点移近且覆盖仍为 100%，其靶外超阈体积从 162.54 增到 458.11 cm³。</p>
<p>06–12 的先导筛查及 15、16 的先导搜索也未通过综合改善门槛。20 的两种评分选中同一布局。新目标的逐路线闭环对照与 sub3 保留验证尚未开展。</p>
<p class="subtle"><a href="evidence/results/03/run-001/baseline_fields.csv">03 原生基线</a> · <a href="evidence/results/04/run-001/paired.csv">04 配对表</a> · <a href="evidence/results/05/run-001/paired.csv">05 配对表</a> · <a href="full_audit.csv">全量场图清单</a></p>
</section>
<p class="subtle">同一靶点使用相同切面和 0–0.40 V/m 色标。青色轮廓为靶区，白色 × 为主热点投影。覆盖与外溢按 0.10 V/m 计算。</p></header>
<section class="controls" aria-label="选择对照范围">
<label>头模<select id="subject" aria-label="头模"></select></label>
<label>靶点<select id="target" aria-label="靶点"></select></label>
<label>实验<select id="experiment" aria-label="实验"></select></label>
<p class="filter-note subtle">选择实验后，头模和靶点仅列出该实验有场图的组合。</p>
</section>
<section id="baseline-section" aria-labelledby="baseline-title"><div class="section-head"><h2 id="baseline-title">03 原生基线</h2>
<small>实际原生电流，作为同靶浏览对照</small></div><div id="baseline-explanation"></div><div id="baselines" class="cards"></div></section>
<section id="results-section" aria-labelledby="results-title"><div class="section-head"><h2 id="results-title">所选靶点的结果</h2>
<small id="summary" role="status"></small></div>
<div id="table-wrap" class="table-wrap"><table><thead><tr><th>方案与布局</th><th>热点距靶</th><th>靶内覆盖</th><th>靶外超阈</th><th>实验内配对差值及判定</th></tr></thead><tbody id="results"></tbody></table></div>
<p class="subtle" id="pair-note">差值相对该实验登记的同条件参照。候选库重排与逐靶搜索各用自己的参照。</p>
<div id="figures"></div></section>
<footer><a href="manifest.csv">下载同靶结果清单</a><a href="full_audit.html">查看全量场图</a><span id="snapshot"></span></footer>
</main>
<template id="experiment-explanations">
<section id="objective-01">
<h3>01 核对历史记录的来源</h3>
<p>清点旧截图、MRI、网格和结果页，核对原始扫描身份、结果所属路线，以及历史资料里能追溯到的电极、阈值与读数。</p>
<p>原报告记录了派生头模重复和旧网格缺少场数据的情况。截图中的原始读数用于追溯历史现象，供本轮用独立头模和统一指标重新验证。</p>
</section>
<section id="objective-02">
<h3>02 统一两条路线的评价规则</h3>
<p>登记三个独立头模、十个靶点和两条逆向路线。sub1、sub2 用于开发，sub3 留作锁定方案后的验证。两条路线的最终具名布局用共同正向模型评价。</p>
<dl>
<dt>覆盖与外溢</dt><dd>把场强达到 0.10 V/m 的四面体按体积累加。靶内取其占靶区的比例，靶外报告超阈体积。0.20 V/m 用于辅助检查阈值敏感性。</dd>
<dt>热点距靶</dt><dd>从全脑场强最高的约 100 mm³ 中找主连通簇，计算簇中心到靶区的最短距离。覆盖、定位和靶外读数共同用于判定。</dd>
</dl>
</section>
<section id="objective-03">
<h3>03 两条路线的原生结果</h3>
<dl>
<dt>leadfield-based</dt><dd>在离散帽位上搜索电极布局，同时按原生设置搜索两路电流。</dd>
<dt>leadfield-free</dt><dd>按给定电流在连续头皮位置上搜索，再把优化得到的位置映射到具名帽位。</dd>
</dl>
<p>两张图都将最终具名电极和各自的实际电流送入共同有限元模型（FEM）复算。卡片显示实际电流与共同评价读数，供浏览同头模、同靶点的原生表现。固定电流候选库的 ROC0 参照另由各实验登记。</p>
</section>
<section id="objective-04">
<h3>04 的 A、D、P 评分</h3>
<p>三种评分分别最小化 <b>A</b>、<b>A + D</b>、<b>A + D + P</b>。这里的场强阈值 τ 为 0.10 V/m。</p>
<dl>
<dt>A · 靶内场强不足</dt>
<dd>靶内每个单元的不足量为 max(0, 1 − 场强 / τ)，再按单元体积取平均。低于阈值越多，惩罚越大。</dd>
<dt>D · 全脑强场离靶</dt>
<dd>取脑实质中场强最高的 100 mm³。每个入选单元的 d 是其重心到靶区的最短距离，靶内 d 为 0。对 d / (d + 10 mm) 按入选体积取平均。结果表的「热点距靶」另取主热点簇中心到靶区的距离。</dd>
<dt>P · 靶外皮层热点</dt>
<dd>H<sub>C</sub> 是靶外皮层内场强最高的 100 mm³ 的平均场强，m<sub>T</sub> 是靶内场强的体积加权中位数。P = max(0, H<sub>C</sub> − m<sub>T</sub>) / τ，高于靶内中位数的部分计入惩罚。</dd>
</dl>
</section>
<section id="objective-05">
<h3>05 的覆盖评分和外溢预算</h3>
<p>固定头模和靶点后，三种方案给同一批布局计算同一个覆盖分 <b>S = (K + F) / 2</b>，越高越好。靶内和靶外统一用 0.10 V/m 作为阈值。</p>
<dl>
<dt>K · 硬覆盖</dt>
<dd>靶内达到阈值的体积占整个靶区体积的比例，对应结果表的「靶内覆盖」。</dd>
<dt>F · 软覆盖</dt>
<dd>靶内每个单元按场强 ÷ 0.10 V/m 得分，最高为 1，再按单元体积取平均。</dd>
</dl>
<p>外溢预算以同头模、同靶点的 ROC0 参照为基准。全脑靶外和靶外皮层分别统计超阈体积，各有一个上限。</p>
<dl>
<dt>仅靶区覆盖</dt>
<dd>直接从全部候选中选 S 最高的布局，不设外溢上限。</dd>
<dt>原外溢预算</dt>
<dd>两项靶外超阈体积都须小于或等于 ROC0 各自的基准值，再选 S 最高的布局。</dd>
<dt>75% 外溢预算</dt>
<dd>两个上限分别设为 ROC0 对应基准值的 75%，满足两项约束的布局按 S 排名。</dd>
</dl>
</section>
<section id="objective-06">
<h3>06 计数 ROC 与体积加权 ROC</h3>
<p>对同一批场按 0.10 V/m 计算靶内未达标率和靶外超阈率，沿用两种比率平方和的平方根作为损失。</p>
<dl>
<dt>ROC0</dt><dd>每个四面体计一票。相同体积的组织划分得越细，在该区域的权重越大。</dd>
<dt>体积加权 ROC</dt><dd>每个四面体按自身的体积计权。比较两种损失各自选出的首选布局，再看其热点位置、覆盖和外溢。</dd>
</dl>
</section>
<section id="objective-07">
<h3>07 硬阈值与平滑阈值</h3>
<p>同一个 0.10 V/m 阈值下，多个布局的超阈单元数可能相同。平滑方案让阈值附近的场强变化也能改变 ROC 评分。</p>
<dl>
<dt>硬阈值 ROC0</dt><dd>每个单元未达标记 0，达标记 1。</dd>
<dt>两档平滑</dt><dd>把单元的 0 或 1 换成 1 / [1 + exp((0.10 − 场强) / w)]，w 分别取 0.005 和 0.020 V/m。靶内、靶外各自按单元求平均，再计算 ROC 损失。</dd>
</dl>
<p>平滑分用于排序，表中靶内覆盖仍按 0.10 V/m 计算实际达标体积。</p>
</section>
<section id="objective-08">
<h3>08 全靶不足量与低场尾部</h3>
<p>两项外溢上限沿用同靶 ROC0 的全脑靶外和靶外皮层超阈体积。在满足两项约束的候选内，按体积加权的平均不足量选优。</p>
<dl>
<dt>全靶对照</dt><dd>对整个靶区平均，每个单元的不足量为 max(0, 1 − 场强 / 0.10)。</dd>
<dt>最弱 10%、20% 或 30%</dt><dd>把靶内单元按场强从低到高累加到指定体积，边界单元按剩余体积纳入。只在这部分体积内平均不足量，取损失最低的布局。</dd>
</dl>
<p>结果表的覆盖率仍统计整个靶区。低场尾部的改善可结合原实验中按体积计算的靶内场强第 10 百分位数读取。</p>
</section>
<section id="objective-09">
<h3>09 靶区周围的壳层惩罚</h3>
<p>按靶外单元重心到靶区的距离划分近层（至 5 mm）、第二层（大于 5 mm 至 15 mm）及更远脑区。</p>
<dl>
<dt>体积加权 ROC 对照</dt><dd>用 0.10 V/m 下的靶内和全脑靶外比例计分。</dd>
<dt>近层惩罚</dt><dd>在对照损失上加「近层体积覆盖率 × 权重」，权重为 0.25 或 1。第二层和更远区域用于查看超阈体积是否随之增加。</dd>
</dl>
<p>表中的「靶外超阈」仍是全脑靶外体积。各距离层的体积在壳层评分明细中查看。</p>
</section>
<section id="objective-10">
<h3>10 单一阈值与三档阈值平均评分</h3>
<p>同一个布局的靶内阈值依次取 0.10、0.15 和 0.20 V/m，靶外阈值固定在 0.10 V/m。每档都计算一次体积加权 ROC 损失。</p>
<dl>
<dt>单阈值对照</dt><dd>按靶内 0.10 V/m 对应的损失选优。</dd>
<dt>跨阈值方案</dt><dd>取三个损失的算术平均后选优。三档覆盖曲线可在阈值明细中查看，页面的覆盖列读的是 0.10 V/m 这一点。</dd>
</dl>
</section>
<section id="objective-11">
<h3>11 同侧靶覆盖与对侧同名区</h3>
<p>用同一图谱的左右独立标签评价右侧靶和左侧同名区，两边都按 0.10 V/m 统计体积覆盖率。全脑靶外与靶外皮层的外溢预算均沿用同靶 ROC0。</p>
<dl>
<dt>仅同侧对照</dt><dd>最小化 1 − 右侧靶覆盖率。</dd>
<dt>对侧惩罚</dt><dd>再加「左侧同名区覆盖率 × 权重」，权重为 0.25 或 1。结合左右各自的覆盖和全脑靶外读数判断强场是否转移到第三处。</dd>
</dl>
</section>
<section id="objective-12">
<h3>12 等体积热点与靶区重叠</h3>
<p>从全脑最强场开始累计，取与靶区同样大的体积。用这片强场和靶区的交集体积除以靶区体积得到重叠分，越高越好。</p>
<dl>
<dt>重叠方案与 ROC0</dt><dd>在覆盖、全脑外溢和皮层强场通过保持线的候选里，按重叠分选优，再与同池 ROC0 比较。</dd>
<dt>图中的主热点</dt><dd>白色 × 仍表示从约 100 mm³ 强场中选出的主热点簇中心投影。用于评分的等体积强场范围由靶区体积决定，可能包含多片不相连的强场。</dd>
</dl>
</section>
<section id="objective-13">
<h3>13 按解剖靶区选择目标函数</h3>
<dl>
<dt>皮层靶</dt><dd>沿用原 ROC 路线，核对原生布局是否已绝对命中且有正覆盖。</dd>
<dt>深部靶</dt><dd>按预定的定位、覆盖和外溢条件比较同条件新旧解。新解达到采用门槛才选用，否则回到已核验的原解。</dd>
</dl>
<p>当前图组展示已核验的原生场。深部新解和双 ROC 等成本对照等待 04、05 的开发方案锁定。</p>
</section>
<section id="objective-14">
<h3>14 两路电流配比与等分参照</h3>
<p>固定具名电极、极性和头模，分别按新幅值缩放 A、B 两路已有向量场，再计算 TI 包络。配对在同一路线、同一布局和同一总幅值内进行。</p>
<dl>
<dt>总幅值 2 mA</dt><dd>以 1 + 1 mA 为参照，比较 0.5 + 1.5 和 1.5 + 0.5 mA。</dd>
<dt>总幅值 4 mA</dt><dd>以 2 + 2 mA 为参照，比较 1 + 3 和 3 + 1 mA。</dd>
</dl>
<p>先在同一总幅值下看热点位移，再看覆盖和外溢是否随配比改变。</p>
</section>
<section id="objective-15">
<h3>15 等预算下的单起点与三起点</h3>
<p>每条路线固定两路各 1 mA 和 ROC0。先用自然搜索测算该路线的有效评价预算 B。缓存命中和无效布局不计入新评价。</p>
<dl>
<dt>单起点</dt><dd>一次搜索用完整的 B。</dd>
<dt>三起点</dt><dd>三个独立种群各用 B / 3，再按搜索时的 ROC0 损失选一个胜者。</dd>
</dl>
<p>结果按同路线、同种子组配对。三视图和差值来自各臂胜者的共同正向复算。</p>
</section>
<section id="objective-16">
<h3>16 随机初值、同路供体与跨路供体</h3>
<p>对每条接收路线，固定个体、靶点、电流、ROC0 和随机种群。供体臂只替换初始种群的第一个个体。同路和跨路布局分别比较，几何修复后的跨路布局另设一臂。</p>
<dl>
<dt>同有效评价预算</dt><dd>把接收搜索的有效评价次数对齐，比较已有供体的搜索结果和随机初值参照。</dd>
<dt>从零计时对照</dt><dd>将获得供体、修复及接收搜索的耗时纳入时间边界，与同路线在该时限内从随机初值出发的独立搜索配对。</dd>
</dl>
</section>
<section id="objective-17">
<h3>17 最大包络与三个固定方向</h3>
<p>固定布局、电流和两路向量场。max_TI 允许每个位置取包络最大的方向。LR、AP、IS 分别沿个体空间的左右、前后、上下轴计算。</p>
<p>沿单位方向 n 的包络等于两路场在该轴上的投影绝对值中较小者的两倍。将每一轴和同布局的 max_TI 比较，观察主热点和覆盖对方向的敏感程度。</p>
</section>
<section id="objective-18">
<h3>18 单电极帽位扰动</h3>
<p>以原生布局的名义位置（offset00）为参照，保留实际电流。每次只移动一个电极，沿局部头皮的两条切向分别尝试 ±2 mm，并投影回头皮。四个电极共 16 个扰动位置组合。</p>
<p>几何有效的偏移布局用 FEM 重算。按同一路线、同一名义布局比较距离、覆盖和外溢，原报告还列出了扰动中的最差值、中位数和保持门槛通过数。</p>
</section>
<section id="objective-19">
<h3>19 组织电导率敏感性</h3>
<p>保持头模几何、帽位和电流，先算标准电导率下的名义场。每次只将白质、灰质或网格中实际存在的颅骨组织组乘 0.8 或 1.2，其余仍取名义值。</p>
<p>每个布局比较名义条件和六项扰动下的定位、覆盖与外溢。当前结果对应原生布局，新旧布局的物性配对等待新解锁定。</p>
</section>
<section id="objective-20">
<h3>20 原位评分与最差位移评分</h3>
<p>使用同一批固定候选场。两种评分都要求靶区处在原位时，全脑靶外和靶外皮层超阈体积满足同一组 ROC0 预算。</p>
<dl>
<dt>名义靶区</dt><dd>按原位靶区的平均场强不足量排序。</dd>
<dt>稳健评分</dt><dd>对原位与三个方向上的六种 ±1 mm 位移分别计算平均不足量，以其中最大值排序。另留六种 ±2 mm 位移检验胜者。</dd>
</dl>
<p>当前图组显示两臂各自选出的布局在原位掩膜（shift00）上的读数。各偏移位置的覆盖与距靶变化见原实验结果。</p>
</section>
<section id="objective-21">
<h3>21 固定电场下的靶区掩膜位移</h3>
<p>先核对个体靶区在体素影像和四面体网格上的对应关系。保持同一电场，以原位（shift00）为参照，让靶区掩膜沿三个轴分别移动 ±1 mm 和 ±2 mm 后重新取样。</p>
<p>对每一份新掩膜重算覆盖、热点距靶及外溢。三视图中的轮廓表示当前掩膜，表中变化来自评估区域的位置和网格取样。</p>
</section>
<section id="objective-22">
<h3>22 电极位置映射与正向场复算</h3>
<p>在相同头模、评价网格和电流下，按三个配对分别检查电极位置映射和正向场求解带来的差异。</p>
<dl>
<dt>F1 · free 帽位映射</dt><dd>连续位置双层场与帽位映射后的双层场配对，用于检查位置变化。</dd>
<dt>F2 · free 共同正向</dt><dd>保持映射后的具名帽位，比较 free 双层复算与共同单层 FEM。差异包含电极建模和求解流程。</dd>
<dt>B1 · based 共同正向</dt><dd>保持具名帽位和单层电极设置，比较导联场重建与直接 FEM。原报告分别记录 A、B 单频向量场和 TI 包络的一致性。</dd>
</dl>
</section>
<section id="objective-23">
<h3>23 固定帽位覆盖上界与复算见证</h3>
<dl>
<dt>覆盖上界</dt><dd>在固定帽位和电流的导联场模型中枚举四个互异帽位。每个靶内单元的 TI 最大包络至多为两路场幅值较小者的两倍。按 0.10 和 0.20 V/m 分别统计可能达阈的体积，在所有合法布局中取最大覆盖上界。</dd>
<dt>已找到的可行布局</dt><dd>在同一模型内复核候选的实际包络、热点位置和外溢，满足条件的候选为可达到的覆盖提供下界。</dd>
<dt>共同正向见证</dt><dd>三视图显示已有具名布局在共同 FEM 中的实际包络，两路各 1 mA。全枚举的覆盖上界只适用于建界时使用的导联场模型。</dd>
</dl>
</section>
</template>
<script type="application/json" id="gallery-data">@@DATA@@</script>
<script>
const data=JSON.parse(document.getElementById('gallery-data').textContent);
const q=id=>document.getElementById(id);
const subject=q('subject'),target=q('target'),experiment=q('experiment');
const categories={screening:'候选库重排',search:'逐靶搜索',diagnostic:'诊断'};
const scoreNotes={'04':'A、D、P 评分说明','05':'覆盖评分与外溢预算说明'};
const params=new URLSearchParams(location.search);
const codes=Object.keys(data.experiments).filter(code=>code!=='pool').sort();
const codesWithFields=new Set(data.entries.map(row=>row.experiment));
const currents=new Intl.NumberFormat('zh-CN',{signDisplay:'always',minimumFractionDigits:1,maximumFractionDigits:12});
function choose(node,options,preferred){
  node.replaceChildren(...options.map(([key,label])=>new Option(label,key)));
  node.value=options.some(([key])=>key===preferred)?preferred:options[0][0];
}
function filterTarget(){return data.entries.filter(row=>row.subject===subject.value&&row.target===target.value);}
function matchesExperiment(row){
  if(experiment.value==='all')return true;
  if(experiment.value==='diagnostic')return row.group==='diagnostic';
  return row.experiment===experiment.value;
}
function filters(wantedSubject,wantedTarget){
  const rows=data.entries.filter(matchesExperiment);
  const subjects=[...new Set(rows.map(row=>row.subject))].sort();
  subject.disabled=target.disabled=!rows.length;
  if(!rows.length){
    choose(subject,[['','—']],'');
    choose(target,[['','—']],'');
    return;
  }
  choose(subject,subjects.map(id=>[id,id]),wantedSubject);
  const targets=new Set(rows.filter(row=>row.subject===subject.value).map(row=>row.target));
  choose(target,Object.entries(data.targets).filter(([id])=>targets.has(id)),wantedTarget);
}
function experimentChoices(preferred){
  const options=[['all','全部方案结果']];
  for(const code of codes){
    const suffix=codesWithFields.has(code)?'':data.reports[code]?' · 报告':' · 暂无场图';
    options.push([code,code+' '+data.experiments[code]+suffix]);
  }
  if(data.entries.some(row=>row.group==='diagnostic'))options.push(['diagnostic','同靶诊断']);
  choose(experiment,options,preferred);
}
function add(parent,tag,text,cls){
  const node=document.createElement(tag);
  if(text!==undefined)node.textContent=text;
  if(cls)node.className=cls;
  parent.append(node);
  return node;
}
function link(parent,label,href){const node=add(parent,'a',label);node.href=href;return node;}
function source(path){return 'evidence/'+path.split('/').map(encodeURIComponent).join('/');}
function showExplanation(parent,code){
  const note=q('experiment-explanations').content.getElementById('objective-'+code);
  if(!note)return;
  const block=note.cloneNode(true);
  block.classList.add('score-explainer');
  const title=block.querySelector('h3');
  title.id='objective-title-'+code;
  block.setAttribute('aria-labelledby',title.id);
  parent.append(block);
}
function metric(value,unit,scale=1){return value===null?'—':(value*scale).toFixed(2)+' '+unit;}
function signed(value,unit){const rounded=Number(value.toFixed(2));return (rounded>0?'+':'')+rounded.toFixed(2)+' '+unit;}
function showCard(row){
  const card=q('figure-'+row.id);
  if(!card)return;
  const group=card.closest('details');
  if(group)group.open=true;
  card.scrollIntoView({block:'start'});
}
function jump(parent,label,row){
  const anchor=link(parent,label,'#figure-'+row.id);
  anchor.onclick=()=>showCard(row);
  return anchor;
}
function card(parent,row){
  const panel=add(parent,'article',undefined,'panel');
  panel.id='figure-'+row.id;
  add(panel,'h3',row.title);
  add(panel,'small',row.kind+(row.reference&&row.group!=='baseline'?' · 参照':''));
  const stats=add(panel,'p',undefined,'metrics');
  add(stats,'b','热点距靶 '+metric(row.distance,'mm'));
  add(stats,'b','靶内覆盖 '+metric(row.coverage,'%',100));
  add(stats,'b','靶外超阈 '+metric(row.spill,'cm³',.001));
  if(row.title===data.roc0_title){
    const note=add(panel,'div',undefined,'roc0-note');
    add(note,'p','同一头模上，两条原生路线找到的电极布局及其单电极邻近变体组成候选库。每组布局用两路各 1 mA 复算，再针对当前靶点逐一打分，选损失最低的一组。');
    add(note,'p','打分沿用 leadfield-based 和 leadfield-free 共用的原逆向优化目标函数。以 0.10 V/m 为阈值，按四面体个数计算靶内未达标率和靶外超阈率，损失是这两个比例平方和的平方根。');
  }
  const montage=data.montages[row.id];
  if(montage){
    const currentRows=add(panel,'div',undefined,'montage');
    for(const channel of ['A','B']){
      const channelRow=add(currentRows,'span');
      add(channelRow,'b',channel+' 路');
      const electrodes=montage[channel].map(e=>e.name+' '+currents.format(e.current_mA).replace('-','−')+' mA');
      add(channelRow,'span',electrodes.join(' · '));
    }
  }
  const image=add(link(panel,undefined,row.figure),'img');
  image.src=row.figure;image.width=928;image.height=303;image.loading='lazy';
  image.alt=row.subject+' '+data.targets[row.target]+' '+row.title+'的彩色场强三视图';
  const provenance=add(panel,'p',undefined,'subtle');
  link(provenance,'原始结果',source(row.table));
  if(montage){
    add(provenance,'span',' · ');
    link(provenance,'电极与电流参数',source(montage.config));
  }
  if(scoreNotes[row.experiment]&&row.title!==data.roc0_title){
    add(provenance,'span',' · ');
    link(provenance,scoreNotes[row.experiment],'#objective-'+row.experiment);
  }
  if(row.token)add(provenance,'span',' · '+row.token);
}
function tableRow(parent,row){
  const line=add(parent,'tr');
  jump(add(line,'td'),row.experiment+' · '+row.title,row);
  add(line,'td',metric(row.distance,'mm'));
  add(line,'td',metric(row.coverage,'%',100));
  add(line,'td',metric(row.spill,'cm³',.001));
  const column=add(line,'td',undefined,'comparison');
  for(const pair of row.pairs){
    const ref=data.entries[pair.reference_id];
    const heading=add(column,'div');
    jump(heading,pair.reference_title,ref);
    add(heading,'small',' · '+pair.label);
    add(column,'div',signed(pair.delta_distance,'mm')+' · '+signed(pair.delta_coverage_pp,'百分点')+' · '+signed(pair.delta_spill_cm3,'cm³'),'pairs');
    const reason=add(column,'div',undefined,'subtle');
    add(reason,'span',pair.decision,pair.decision==='未通过'?'bad':pair.decision==='通过改善门槛'?'good':undefined);
    if(pair.reason)add(reason,'span',' · '+pair.reason);
    add(reason,'span',' · ');
    link(reason,'配对表',source(pair.table));
  }
  if(!row.pairs.length)column.textContent=row.reference?'实验参照':'—';
}
function showComparisonStatus(parent){
  const run=data.comparison16;
  const block=add(parent,'section',undefined,'score-explainer');
  add(block,'h3',run.finished?'16 已结束':'16 进行中');
  add(block,'p','等预算对照 '+run.passed+' 项已出场、'+run.failed+' 项失败、'+run.pending+' 项待处理。已完成从零计时对照 '+run.controls+' 项。');
  for(const item of run.failures)add(block,'p',item.name+' · '+item.reason);
  link(block,'16 实验报告',source(run.report));
}
function display(){
  const rows=filterTarget();
  const baselines=q('baselines'),results=q('results'),figures=q('figures');
  const baselineExplanation=q('baseline-explanation');
  baselines.replaceChildren();results.replaceChildren();figures.replaceChildren();
  baselineExplanation.replaceChildren();
  const selection=experiment.value;
  const baselineRows=rows.filter(row=>row.group==='baseline');
  q('baseline-section').hidden=!baselineRows.length;
  for(const row of baselineRows)card(baselines,row);
  q('results-section').hidden=selection==='03';
  if(selection==='03'){
    showExplanation(baselineExplanation,selection);
    return;
  }
  const visible=rows.filter(row=>row.group!=='baseline'&&matchesExperiment(row));
  q('results-title').textContent=data.experiments[selection]?selection+' '+data.experiments[selection]:'所选靶点的结果';
  q('summary').textContent=rows.length?visible.length+' 项 · '+subject.value+' · '+data.targets[target.value]:'';
  q('table-wrap').hidden=!visible.length;
  q('pair-note').hidden=!visible.some(row=>row.pairs.length);
  if(!visible.length){
    showExplanation(figures,selection);
    add(figures,'p',rows.length?'该头模和靶点目前只有原生基线。':'此项目暂无场强三视图。');
    if(data.reports[selection])link(figures,'查看原报告',source(data.reports[selection]));
  }
  for(const row of visible)tableRow(results,row);
  for(const code of codes.filter(code=>visible.some(row=>row.experiment===code))){
    const experimentRows=visible.filter(row=>row.experiment===code);
    const group=add(figures,'details');
    group.open=selection!=='all'&&selection!=='diagnostic'||code==='04';
    add(group,'summary',code+' '+data.experiments[code]+' · '+categories[experimentRows[0].group]);
    showExplanation(group,code);
    if(code==='16')showComparisonStatus(group);
    const cards=add(group,'div',undefined,'cards');
    for(const row of [...experimentRows].sort((a,b)=>Number(b.reference)-Number(a.reference)))card(cards,row);
  }
}
experimentChoices(params.get('experiment')||'all');
filters(params.get('subject')||'sub2',params.get('target')||'gp222');
subject.onchange=experiment.onchange=()=>{filters(subject.value,target.value);display();};
target.onchange=display;
q('snapshot').textContent='结果快照 '+data.snapshot;
display();
</script></body></html>
"""
