#!/usr/bin/env python3
"""
品牌入驻资料一键审核工具
========================

用法：
  python audit.py "D:/审核文件夹/品牌-平台-入驻"           # 单个审核
  python audit.py "D:/审核文件夹/品牌-平台-入驻" --fast     # 快速模式（低DPI OCR）
  python audit.py "D:/审核文件夹" --batch                    # 批量审核文件夹下所有品牌
  python audit.py "D:/审核文件夹/品牌-平台-入驻" --keep-temp # 保留中间文件

流程：
  extract_all.py --batch  →  validate_documents.py  →  生成审核报告.md  →  清理中间文件
"""

import sys
import os
import json
import subprocess
import argparse
import time
import shutil
from datetime import datetime
from pathlib import Path


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(SCRIPTS_DIR)
PYTHON = sys.executable

# Windows GBK 兼容
if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 审核类型识别
FOLDER_PATTERNS = {
    "已在品牌库": "品牌库通道（入驻申请书 + 货盘表豁免）",
    "升星": "升星通道（五星评估强制必做）",
    "入驻": "标准入驻",
}

# 严重度标签
SEVERITY = {
    "fatal": "🔴 致命",
    "error": "🟡 严重",
    "warning": "🟢 建议",
}


# ---------------------------------------------------------------------------
# 核心流程
# ---------------------------------------------------------------------------

def run_step(cmd: list, description: str, timeout: int = 300) -> bool:
    """运行一个步骤，打印进度"""
    print(f"  [{description}] ... ", end="", flush=True)
    start = time.time()
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                                encoding="utf-8", errors="replace")
        elapsed = time.time() - start
        if result.returncode == 0:
            print(f"OK ({elapsed:.0f}s)")
            return True
        else:
            print(f"FAILED (exit={result.returncode})")
            if result.stderr:
                print(f"    {result.stderr[-200:]}")
            return False
    except subprocess.TimeoutExpired:
        print(f"TIMEOUT ({timeout}s)")
        return False
    except Exception as e:
        print(f"ERROR: {e}")
        return False


def extract_folder(folder: str, fast: bool = False) -> bool:
    """阶段1: 批量提取（含自动 OCR）"""
    cmd = [PYTHON, os.path.join(SCRIPTS_DIR, "extract_all.py"), folder, "--batch"]
    return run_step(cmd, "提取文件内容 + OCR", timeout=600)


def validate_folder(folder: str) -> dict:
    """阶段2: 自动化校验"""
    cmd = [PYTHON, os.path.join(SCRIPTS_DIR, "validate_documents.py"), folder]
    ok = run_step(cmd, "自动化校验", timeout=60)
    report_path = os.path.join(folder, "validation_report.json")
    if os.path.exists(report_path):
        with open(report_path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"overall_result": "校验失败", "checks": [], "fatal_count": 0, "error_count": 0}


def parse_folder_name(folder_name: str) -> dict:
    """从文件夹名提取：品牌名、平台名、审核类型、是否品牌库"""
    info = {
        "brand": folder_name,
        "platform": "",
        "review_type": "入驻",
        "in_brand_library": False,
        "is_star_upgrade": False,
    }

    # 已在品牌库
    if "已在品牌库" in folder_name:
        info["in_brand_library"] = True
        info["review_type"] = "入驻（品牌库）"

    # 升星
    if "升星" in folder_name:
        info["is_star_upgrade"] = True
        info["review_type"] = "升星"

    # 提取品牌-平台
    parts = folder_name.split("-")
    if len(parts) >= 2:
        info["brand"] = parts[0]
        info["platform"] = parts[1] if len(parts) > 1 else ""

    return info


def check_missing_documents(folder: str, folder_info: dict) -> list:
    """检查缺失的必要文件"""
    files = set(os.listdir(folder))
    missing = []

    # 入驻申请书
    if not folder_info["in_brand_library"]:
        has_application = any("申请书" in f for f in files)
        if not has_application:
            missing.append("入驻申请书")

        has_inventory = any(
            kw in f for f in files
            for kw in ["货盘表", "登记表", "入驻登记", ".xlsx"]
        )
        if not has_inventory:
            missing.append("产品货盘表/入驻登记表")

    # 爱企查数据
    has_aiqicha = any("爱企查" in f for f in files)
    if not has_aiqicha:
        missing.append("爱企查数据.png（降级：使用商标证 OCR）")

    return missing


def generate_markdown_report(
    folder: str,
    folder_info: dict,
    validation: dict,
    missing_docs: list,
    extra_notes: list = None,
) -> str:
    """生成审核报告 Markdown"""
    brand = folder_info["brand"]
    platform = folder_info["platform"]
    review_type = folder_info["review_type"]
    today = datetime.now().strftime("%Y-%m-%d")

    # 判定结果
    is_fatal = validation.get("fatal_count", 0) > 0
    has_errors = validation.get("error_count", 0) > 0
    missing_blocking = [d for d in missing_docs if "降级" not in d and "爱企查" not in d]

    if is_fatal:
        verdict = "🔴 直接驳回（致命问题）"
    elif missing_blocking or has_errors:
        verdict = "❌ 驳回（补充后重审）"
    else:
        verdict = "✅ 通过"

    # 构建报告
    lines = [
        f"# {brand} - {platform} 入驻审核报告",
        "",
        "## 审核结论",
        "",
        f"| 项目 | 结果 |",
        f"|------|------|",
        f"| **最终判定** | **{verdict}** |",
        f"| 审核类型 | {review_type} |",
        f"| 审核日期 | {today} |",
        f"| **自动化校验** | **{_check_summary(validation)}** |",
        "",
    ]

    # 驳回原因
    reasons = []
    for d in missing_blocking:
        reasons.append(f"🔴 {d}缺失")
    for c in validation.get("checks", []):
        if not c.get("passed", True):
            severity = c.get("severity", "")
            reasons.append(f"{severity} {c['check']} 未通过")
    if not reasons:
        reasons.append("无")

    lines.append("### 驳回/待处理事项：")
    for r in reasons:
        lines.append(f"- {r}")
    lines.append("")

    # 品牌库筛查
    lib_status = "**已在品牌库**（入驻申请书 + 货盘表豁免）" if folder_info["in_brand_library"] else "不在品牌库，正常审核"
    lines.append(f"## 1. 品牌库筛查")
    lines.append(f"- {lib_status}")
    lines.append("")

    # 资料完整性
    lines.append("## 2. 资料完整性检查")
    files = sorted(os.listdir(folder))
    lines.append(f"| # | 文件名 |")
    lines.append(f"|---|------|")
    for i, f in enumerate(files, 1):
        if f.endswith((".json", ".md")):
            continue
        lines.append(f"| {i} | {f} |")
    lines.append("")

    if missing_docs:
        lines.append("### 缺失/待补充：")
        for d in missing_docs:
            lines.append(f"- ❌ {d}")
        lines.append("")

    # 自动化校验详情
    lines.append("## 3. 自动化校验结果")
    lines.append(f"| 校验项 | 严重度 | 结果 |")
    lines.append(f"|--------|--------|------|")
    for c in validation.get("checks", []):
        status = "✅" if c.get("passed", True) else "❌"
        severity = c.get("severity", "")
        lines.append(f"| {c['check']} | {severity} | {status} |")

    lines.append("")
    lines.append(f"### 综合判定：{verdict}")
    lines.append("")

    # 关键数据速览（从 validation 提取）
    lines.append("## 4. 关键数据速览")
    for c in validation.get("checks", []):
        if c["check"] == "黑名单筛查":
            hits = c.get("hits", [])
            if hits:
                for h in hits:
                    lines.append(f"- 🔴 黑名单命中: {h.get('matched_name', h)}")
            else:
                lines.append("- ✅ 黑名单：未命中")
        if c["check"] == "商标状态":
            lines.append(f"- 商标状态：{'✅ 正常' if c.get('passed') else '❌ 异常'}")
        if c["check"] == "委托生产协议":
            unit = c.get("production_unit", "")
            need = c.get("need_agreement", False)
            lines.append(f"- 生产单位：{unit or '待确认'} | 需委托协议：{'是' if need else '否'}")
        if c["check"] == "许可证匹配":
            license_info = c.get("required_license", "")
            lines.append(f"- 所需许可证：{license_info or '待确认'}")
    lines.append("")

    # 人工复核项
    lines.append("## 5. 人工复核清单")
    lines.append(f"- [ ] 核实爱企查数据（如未提供截图）")
    lines.append(f"- [ ] 核实质检报告 CMA/CNAS 标识（如自动检测未通过）")
    lines.append(f"- [ ] 核实授权书转授权条款（境外品牌）")
    lines.append(f"- [ ] 核实委托生产关系（如有第三方生产）")
    if folder_info["is_star_upgrade"]:
        lines.append(f"- [ ] 提取升星截图数据（粉丝数/TOP3 销量）")
    lines.append("")

    if extra_notes:
        lines.append("## 6. 备注")
        for n in extra_notes:
            lines.append(f"- {n}")
        lines.append("")

    lines.append(f"---")
    lines.append(f"*报告生成：{today} | 引擎：brand-entry-review | 自动化校验：{_check_summary(validation)}*")

    return "\n".join(lines)


def _check_summary(validation: dict) -> str:
    """校验摘要"""
    total = len(validation.get("checks", []))
    passed = sum(1 for c in validation.get("checks", []) if c.get("passed", True))
    return f"{passed}/{total} ✅"


def audit_single(folder: str, fast: bool = False, keep_temp: bool = False) -> str:
    """审核单个文件夹"""
    folder = os.path.abspath(folder)
    folder_name = os.path.basename(folder)

    print(f"\n{'='*60}")
    print(f"审核: {folder_name}")
    print(f"{'='*60}")

    # 解析文件夹名
    folder_info = parse_folder_name(folder_name)
    print(f"  品牌: {folder_info['brand']}")
    print(f"  平台: {folder_info['platform']}")
    print(f"  类型: {folder_info['review_type']}")
    if folder_info["in_brand_library"]:
        print(f"  通道: 品牌库（申请书+货盘表豁免）")

    # 阶段1: 提取
    print(f"\n-- 阶段1: 文件提取 --")
    if not extract_folder(folder, fast=fast):
        print("❌ 提取失败，终止审核")
        return None

    # 阶段2: 校验
    print(f"\n-- 阶段2: 自动化校验 --")
    validation = validate_folder(folder)
    if not validation:
        print("❌ 校验失败")
        return None

    # 阶段3: 缺失检查
    print(f"\n-- 阶段3: 资料完整性 --")
    missing = check_missing_documents(folder, folder_info)
    for m in missing:
        print(f"  ❌ {m}")
    if not missing:
        print(f"  ✅ 必要资料齐全")

    # 阶段4: 生成报告
    print(f"\n-- 阶段4: 生成报告 --")
    report = generate_markdown_report(folder, folder_info, validation, missing)
    report_path = os.path.join(folder, f"{folder_info['brand']}-{folder_info['platform']}-审核报告-{datetime.now().strftime('%Y-%m-%d')}.md")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(report)
    print(f"  报告: {report_path}")

    # 阶段5: 清理
    if not keep_temp:
        print(f"\n-- 阶段5: 清理中间文件 --")
        for fname in os.listdir(folder):
            if fname.endswith((".json",)) and fname != "validation_report.json":
                p = os.path.join(folder, fname)
                os.remove(p)
                print(f"  删除: {fname}")
        # validation_report 也清理
        vr = os.path.join(folder, "validation_report.json")
        if os.path.exists(vr):
            os.remove(vr)
        print(f"  清理完成")

    # 打印摘要
    print(f"\n{'='*60}")
    print(f"审核完成: {folder_info['brand']} - {folder_info['platform']}")
    print(f"校验结果: {_check_summary(validation)}")
    print(f"缺失项: {len(missing)}")
    if validation.get("fatal_count", 0) > 0:
        print(f"🔴 致命问题: {validation['fatal_count']} 项")
    print(f"报告: {report_path}")
    print(f"{'='*60}\n")

    return report_path


def audit_batch(parent_folder: str, fast: bool = False, keep_temp: bool = False) -> list:
    """批量审核父文件夹下的所有品牌文件夹"""
    print(f"\n批量审核: {parent_folder}")
    results = []
    entries = sorted(os.listdir(parent_folder))
    folders = [e for e in entries if os.path.isdir(os.path.join(parent_folder, e))]

    # 过滤：只处理品牌审核文件夹（排除非审核目录）
    review_folders = []
    for f in folders:
        if any(kw in f for kw in ["入驻", "升星", "品牌库"]):
            review_folders.append(f)
        elif os.path.exists(os.path.join(parent_folder, f, "商标证.pdf")):
            # 有商标证的也可能是审核文件夹
            review_folders.append(f)

    if not review_folders:
        print("  未找到审核文件夹")
        return results

    print(f"  找到 {len(review_folders)} 个审核文件夹\n")
    for i, f in enumerate(review_folders, 1):
        print(f"[{i}/{len(review_folders)}]")
        report = audit_single(os.path.join(parent_folder, f), fast=fast, keep_temp=keep_temp)
        results.append(report)

    # 汇总
    print(f"\n{'='*60}")
    print(f"批量审核完成: {len(results)} 个品牌")
    print(f"{'='*60}")
    for r in results:
        if r:
            print(f"  ✅ {os.path.basename(r)}")
        else:
            print(f"  ❌ 审核失败")

    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="品牌入驻资料一键审核工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python audit.py "D:/审核/品牌-平台-入驻"
  python audit.py "D:/审核/品牌-平台-入驻" --fast
  python audit.py "D:/审核" --batch
  python audit.py "D:/审核/品牌-平台-入驻" --keep-temp
        """,
    )
    parser.add_argument("path", help="审核文件夹路径（或 --batch 时为父文件夹）")
    parser.add_argument("--batch", "-b", action="store_true", help="批量审核父文件夹下所有品牌")
    parser.add_argument("--fast", "-f", action="store_true", help="快速模式（72 DPI OCR，速度优先）")
    parser.add_argument("--keep-temp", "-k", action="store_true", help="保留中间 JSON 文件")
    parser.add_argument("--output", "-o", help="汇总报告输出路径（仅 --batch 模式）")

    args = parser.parse_args()
    path = os.path.abspath(args.path)

    if not os.path.exists(path):
        print(f"❌ 路径不存在: {path}")
        sys.exit(1)

    start_time = time.time()

    if args.batch:
        results = audit_batch(path, fast=args.fast, keep_temp=args.keep_temp)
        if args.output and results:
            # 生成汇总
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(f"# 批量审核汇总\n\n")
                f.write(f"审核时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n")
                f.write(f"审核数量: {len(results)}\n\n")
                for r in results:
                    if r:
                        f.write(f"- ✅ [{os.path.basename(r)}]({r})\n")
                    else:
                        f.write(f"- ❌ 审核失败\n")
            print(f"\n汇总报告: {args.output}")
    else:
        report = audit_single(path, fast=args.fast, keep_temp=args.keep_temp)
        if not report:
            sys.exit(1)

    elapsed = time.time() - start_time
    print(f"总耗时: {elapsed:.0f}s")


if __name__ == "__main__":
    main()
