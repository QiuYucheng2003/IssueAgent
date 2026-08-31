# ============================================================
# 自动化漏洞挖掘智能体 - 主启动文件
# ============================================================
# 使用方式:
#   python -m Agentic_workflow.main
#   python -m Agentic_workflow.main --topic "你的研究课题"   # 可选，覆盖 config.yaml
# topic / language 默认一律从 Agentic_workflow/config.yaml 的 defaults 读取
# ============================================================

import argparse
import os
import sys

# 添加项目根目录到 Python 路径，确保能正确导入模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from Agentic_workflow.workflow import (
    build_workflow,
    build_workflow_direct_queries,
)
from Agentic_workflow.config_loader import get_default, reload_config


def resolve_topic_language(args):
    """
    topic / language 以 config.yaml defaults 为准。
    每次调用前 reload，便于菜单停留期间修改配置后生效。
    仅当命令行显式传入 --topic / --language 时才覆盖配置。
    """
    reload_config()
    topic = args.topic if args.topic is not None else get_default(
        "topic", "ThreadLocal misuse in Java thread pools"
    )
    language = args.language if args.language is not None else get_default(
        "language", "Java"
    )
    return topic, language


def _empty_state(topic, language, queries):
    return {
        "topic": topic,
        "language": language,
        "queries": queries,
        "node_0_result": {},
        "node_1_result": {},
        "node_2_result": {},
        "node_3_result": {},
        "node_4_result": {},
        "node_5_result": {},
        "node_6_result": {},
        "node_7_result": {},
        "node_8_result": {},
        "node_9_result": {},
        "node_summary_result": {},
    }


def _print_node_status(label, result, extra_lines=None):
    if not result:
        return
    print(f"\n📊 {label}:")
    if "success" in result:
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
    if extra_lines:
        for line in extra_lines:
            print(line)
    if result.get("error"):
        print(f"   - 错误信息: {result['error']}")


def run_complete_workflow(args):
    topic, language = resolve_topic_language(args)
    use_direct_queries = args.query is not None and len(args.query) > 0

    print(f"\n{'='*60}")
    print("完整流程：Keyword_Node → Profile_Node → Issue_Node → IssueCode_Node → Commit_Node → Fact_Node → Rule_Node → Search_Node → CandidateCode_Node → Verify_Node → Summary_Node")
    print(f"  （当前课题: {topic} | 语言: {language}，来自 config.yaml，可用 --topic/--language 覆盖）")
    print(f"{'='*60}")

    if use_direct_queries:
        workflow = build_workflow_direct_queries(queries=args.query, topic=topic)
    else:
        workflow = build_workflow()

    initial_state = _empty_state(
        topic, language, args.query if use_direct_queries else []
    )
    app = workflow.compile()

    try:
        final_state = app.invoke(initial_state)

        print(f"\n{'='*60}")
        print(f"🎉 工作流执行完成！")
        print(f"{'='*60}")

        if not use_direct_queries:
            zero_result = final_state.get("node_0_result", {})
            if zero_result:
                print(f"\n📊 Keyword_Node 结果:")
                print(f"   - 生成关键词: {zero_result.get('queries', [])}")

        one_result = final_state.get("node_1_result", {})
        if one_result:
            print(f"\n📊 Profile_Node 结果:")
            print(f"   - 是否跳过 LLM: {one_result.get('skipped', False)}")
            print(f"   - profile: {one_result.get('profile_file', '')}")
            if one_result.get("error"):
                print(f"   - 错误信息: {one_result['error']}")

        two_result = final_state.get("node_2_result", {})
        if two_result:
            print(f"\n📊 Issue_Node 结果:")
            print(f"   - 新增漏洞案例: {two_result.get('added_count', 0)}")
            if two_result.get("error"):
                print(f"   - 错误信息: {two_result['error']}")

        _print_node_status("IssueCode_Node 结果", final_state.get("node_3_result", {}), extra_lines=(
            [
                f"   - 总条目: {final_state['node_3_result'].get('total', 0)}",
                f"   - 本轮标为 True: {final_state['node_3_result'].get('newly_true', 0)}",
            ] if final_state.get("node_3_result", {}).get("success") else None
        ))
        _print_node_status("Commit_Node 结果", final_state.get("node_4_result", {}), extra_lines=(
            [
                f"   - 新增记录: {final_state['node_4_result'].get('added', 0)}",
                f"   - ok: {final_state['node_4_result'].get('ok', 0)}",
            ] if final_state.get("node_4_result", {}).get("success") else None
        ))
        _print_node_status("Fact_Node 结果", final_state.get("node_5_result", {}), extra_lines=(
            [
                f"   - case facts: {final_state['node_5_result'].get('case_fact_count', 0)}",
            ] if final_state.get("node_5_result") else None
        ))
        _print_node_status("Rule_Node 结果", final_state.get("node_6_result", {}), extra_lines=(
            [
                f"   - 规则数: {final_state['node_6_result'].get('pattern_count', 0)}",
            ] if final_state.get("node_6_result") else None
        ))

        seven = final_state.get("node_7_result", {})
        if seven:
            print(f"\n📊 Search_Node 结果:")
            print(f"   - 执行状态: {'✅ 成功' if seven.get('success') else '❌ 失败'}")
            if seven.get("success"):
                print(f"   - 本轮新增候选: {seven.get('candidates_count', 0)}")
                print(f"   - 模式数: {seven.get('patterns_count', 0)}")
                for stat in seven.get("per_mode_stats") or []:
                    print(
                        f"   - mode{stat.get('pattern_index')}: "
                        f"+{stat.get('accepted', 0)}/{stat.get('queries_used', 0)} "
                        f"(hit={stat.get('queries_hit', 0)}, miss={stat.get('queries_miss', 0)})"
                    )
            if seven.get("error"):
                print(f"   - 错误信息: {seven['error']}")

        _print_node_status("CandidateCode_Node 结果", final_state.get("node_8_result", {}), extra_lines=(
            [
                f"   - 本轮成功: {final_state['node_8_result'].get('newly_true', 0)}",
                f"   - 本轮失败: {final_state['node_8_result'].get('still_false', 0)}",
            ] if final_state.get("node_8_result", {}).get("success") else None
        ))

        nine = final_state.get("node_9_result", {})
        if nine:
            print(f"\n📊 Verify_Node 结果:")
            print(f"   - 执行状态: {'✅ 成功' if nine.get('success') else '❌ 失败'}")
            if nine.get("success"):
                print(f"   - 验证候选数: {nine.get('verified_count', 0)}")
                print(f"   - 确认误用数: {nine.get('misuse_count', 0)}")
            if nine.get("error"):
                print(f"   - 错误信息: {nine['error']}")

        summary = final_state.get("node_summary_result", {})
        if summary:
            print(f"\n📊 Summary_Node 结果:")
            print(f"   - 执行状态: {'✅ 成功' if summary.get('success') else '❌ 失败'}")
            if summary.get("summary_file"):
                print(f"   - 总结文件: {summary['summary_file']}")
            funnel = summary.get("funnel") or {}
            if funnel:
                print(
                    f"   - 漏斗: issues={funnel.get('issues', 0)} "
                    f"facts={funnel.get('case_facts', 0)} "
                    f"rules={funnel.get('rules', 0)} "
                    f"candidates={funnel.get('zero_day_candidates', 0)} "
                    f"misuse={funnel.get('confirmed_misuse', 0)}"
                )
            if summary.get("error"):
                print(f"   - 错误信息: {summary['error']}")

        print(f"\n{'='*60}")

    except Exception as e:
        print(f"\n❌ 工作流执行失败: {e}")
        import traceback
        traceback.print_exc()


def run_single_node(node_choice, args):
    from Agentic_workflow.nodes import (
        run_node_0,
        run_node_1,
        run_node_2,
        run_node_3,
        run_node_4,
        run_node_5,
        run_node_6,
        run_node_7,
        run_node_8,
        run_node_9,
        run_node_10,
        run_node_11,
        run_node_summary,
    )
    from Agentic_workflow.workflow import NODE_CONFIG

    topic, language = resolve_topic_language(args)

    if node_choice == 0:
        print(f"\n🚀 单独运行 Keyword_Node（关键词泛化）...")
        result = run_node_0(topic=topic, **NODE_CONFIG.get("node_0", {}))
        print(f"\n📊 Keyword_Node 结果:")
        print(f"   - 生成关键词: {result.get('queries', [])}")
    elif node_choice == 1:
        print(f"\n🚀 单独运行 Profile_Node（课题过滤画像）...")
        result = run_node_1(
            topic=topic,
            language=language,
            **NODE_CONFIG.get("node_1", {}),
        )
        print(f"\n📊 Profile_Node 结果:")
        print(f"   - 是否跳过 LLM: {result.get('skipped', False)}")
        print(f"   - 是否新生成: {result.get('generated', False)}")
        print(f"   - profile: {result.get('profile_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 2:
        print(f"\n🚀 单独运行 Issue_Node（漏洞打捞）...")
        queries_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "node_0_keywords.txt")
        if os.path.exists(queries_file):
            with open(queries_file, "r") as f:
                queries = [line.strip() for line in f if line.strip()]
        else:
            queries = args.query or []

        if not queries:
            print("❌ 没有找到关键词，请先运行 Keyword_Node 或使用 --query 参数")
            return

        result = run_node_2(
            queries=queries,
            topic=topic,
            language=language,
            **NODE_CONFIG.get("node_2", {}),
        )
        print(f"\n📊 Issue_Node 结果:")
        print(f"   - 新增漏洞案例: {result.get('added_count', 0)}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 3:
        print(f"\n🚀 单独运行 IssueCode_Node（Issue 源码下载/补全）...")
        result = run_node_3(**NODE_CONFIG.get("node_3", {}))
        print(f"\n📊 IssueCode_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            print(f"   - 总条目: {result.get('total', 0)}")
            print(f"   - 跳过(已 True): {result.get('skipped', 0)}")
            print(f"   - 本轮标为 True: {result.get('newly_true', 0)}")
            print(f"   - 本轮仍为 False: {result.get('still_false', 0)}")
            print(f"   - 源码目录: {result.get('source_code_dir', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 4:
        print(f"\n🚀 单独运行 Commit_Node（从 Issue/PR 反查提交入库）...")
        result = run_node_4(
            topic=topic,
            language=language,
            **NODE_CONFIG.get("node_4", {}),
        )
        print(f"\n📊 Commit_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            print(f"   - Issue/PR 总数: {result.get('total', 0)}")
            print(f"   - 跳过(已处理): {result.get('skipped', 0)}")
            print(f"   - 新增记录: {result.get('added', 0)}")
            print(f"   - ok: {result.get('ok', 0)}")
            print(f"   - no_commit_found: {result.get('no_commit_found', 0)}")
            print(f"   - no_qualified_commit: {result.get('no_qualified_commit', 0)}")
            print(f"   - commits 入库: {result.get('commits_saved', 0)}")
            print(f"   - 提交库: {result.get('result_file', '')}")
            print(f"   - 报告: {result.get('report_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 5:
        print(f"\n🚀 单独运行 Fact_Node（生成 case facts，不合成规则）...")
        result = run_node_5()
        print(f"\n📊 Fact_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        print(f"   - case facts: {result.get('case_fact_count', 0)}")
        if result.get("usable_case_fact_count") is not None:
            print(f"   - 有效 case facts: {result.get('usable_case_fact_count', 0)}")
        print(f"   - 规则数: {result.get('pattern_count', 0)}")
        print(f"   - case facts 文件: {result.get('case_facts_file', '')}")
        print(f"   - 规则文件: {result.get('rules_file', '')}")
        bs = result.get("build_stats") or {}
        if bs:
            print(
                f"   - 入选/跳过: accepted={bs.get('accepted', 0)} "
                f"not_ok={bs.get('skipped_not_ok', 0)} "
                f"no_issue={bs.get('skipped_no_issue', 0)} "
                f"no_primary={bs.get('skipped_no_primary', 0)} "
                f"dup_sha={bs.get('skipped_dup_sha', 0)}"
            )
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 6:
        print(f"\n🚀 单独运行 Rule_Node（从已有 case facts 合成规则）...")
        result = run_node_6()
        print(f"\n📊 Rule_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        print(f"   - case facts: {result.get('case_fact_count', 0)}")
        if result.get("usable_case_fact_count") is not None:
            print(f"   - 有效 case facts: {result.get('usable_case_fact_count', 0)}")
        print(f"   - 规则数: {result.get('pattern_count', 0)}")
        print(f"   - case facts 文件: {result.get('case_facts_file', '')}")
        print(f"   - 规则文件: {result.get('rules_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 7:
        print(f"\n🚀 单独运行 Search_Node（零日搜索）...")
        result = run_node_7(
            **NODE_CONFIG.get("node_7", {}),
            language=language,
            topic=topic,
        )
        print(f"\n📊 Search_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            if result.get("rules_file"):
                print(f"   - 规则文件: {result.get('rules_file')}")
            if result.get("topic_filters_file"):
                print(f"   - 课题过滤槽: {result.get('topic_filters_file')}")
            if result.get("query_required_terms"):
                print(f"   - query 必含词: {result.get('query_required_terms')}")
            if result.get("candidates_stem"):
                print(f"   - 候选前缀: {result.get('candidates_stem')}_modeN_candidates.jsonl")
            print(f"   - 本轮新增候选: {result.get('candidates_count', 0)}")
            print(f"   - 模式数: {result.get('patterns_count', 0)}")
            for stat in result.get("per_mode_stats") or []:
                print(
                    f"   - mode{stat.get('pattern_index')} {stat.get('pattern_name', '')}: "
                    f"+{stat.get('accepted', 0)}/{stat.get('queries_used', 0)} "
                    f"(hit={stat.get('queries_hit', 0)}, miss={stat.get('queries_miss', 0)})"
                )
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 8:
        print(f"\n🚀 单独运行 CandidateCode_Node（候选源码下载）...")
        result = run_node_8(**NODE_CONFIG.get("node_8", {}))
        print(f"\n📊 CandidateCode_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            print(f"   - 总条目: {result.get('total', 0)}")
            print(f"   - 跳过(已 True): {result.get('skipped', 0)}")
            print(f"   - 本轮成功: {result.get('newly_true', 0)}")
            print(f"   - 本轮失败: {result.get('still_false', 0)}")
            print(f"   - 源码目录: {result.get('source_code_dir', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 9:
        print(f"\n🚀 单独运行 Verify_Node（代码验证）...")
        result = run_node_9(language=language, **NODE_CONFIG.get("node_9", {}))
        print(f"\n📊 Verify_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            print(f"   - 验证候选数: {result.get('verified_count', 0)}")
            print(f"   - 确认误用数: {result.get('misuse_count', 0)}")
            if result.get("verified_file"):
                print(f"   - 结果文件: {result['verified_file']}")
            if result.get("report_file"):
                print(f"   - 报告文件: {result['report_file']}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 10:
        print(f"\n🚀 单独运行 Checker_Node（根据规则生成 SootUp 检测器）...")
        result = run_node_10(**NODE_CONFIG.get("node_10", {}))
        print(f"\n📊 Checker_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("skipped"):
            print(f"   - 已跳过: 规则未变且上次编译成功")
        if result.get("success") or result.get("tool_dir"):
            print(f"   - 规则文件: {result.get('rules_file', '')}")
            print(f"   - 模式数: {result.get('pattern_count', 0)}")
            print(f"   - 生成 checkers: {result.get('generated_count', 0)}")
            print(f"   - 编译修复轮数: {result.get('repair_rounds', 0)}")
            print(f"   - Maven 编译: {'通过' if result.get('compile_ok') else '未通过'}")
            print(f"   - tool 目录: {result.get('tool_dir', '')}")
            if result.get("manifest_file"):
                print(f"   - manifest: {result['manifest_file']}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 11:
        print(f"\n🚀 单独运行 Detect_Node（SootUp 检测：单文件或工程）...")
        result = run_node_11(**NODE_CONFIG.get("node_11", {}))
        print(f"\n📊 Detect_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        print(f"   - 模式: {result.get('mode', '')}")
        if result.get("target"):
            print(f"   - 目标: {result['target']}")
        if result.get("output"):
            print(f"   - findings: {result['output']}")
        if result.get("finding_count") is not None:
            print(f"   - 命中条数: {result['finding_count']}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 12:
        print(f"\n🚀 单独运行 Summary_Node（汇总 Keyword_Node–Verify_Node 产物）...")
        result = run_node_summary(
            topic=topic,
            language=language,
            **NODE_CONFIG.get("node_summary", {}),
        )
        print(f"\n📊 Summary_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("summary_file"):
            print(f"   - 总结文件: {result['summary_file']}")
        if result.get("llm_used") is not None:
            print(f"   - LLM 综述: {'已生成' if result.get('llm_used') else '未生成（仅漏斗统计）'}")
        funnel = result.get("funnel") or {}
        if funnel:
            print(
                f"   - 漏斗: keywords={funnel.get('keywords', 0)} "
                f"issues={funnel.get('issues', 0)} "
                f"ok_commits={funnel.get('commit_ok', 0)} "
                f"facts={funnel.get('case_facts', 0)} "
                f"rules={funnel.get('rules', 0)} "
                f"candidates={funnel.get('zero_day_candidates', 0)} "
                f"misuse={funnel.get('confirmed_misuse', 0)}"
            )
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")

    print(f"\n{'='*60}")
    print(f"🎉 单独节点执行完成！")
    print(f"{'='*60}")


def main():
    parser = argparse.ArgumentParser(description="自动化漏洞挖掘智能体 - LangGraph 工作流")

    parser.add_argument(
        "--topic",
        default=None,
        help="研究课题（默认读取 config.yaml 的 defaults.topic）",
    )
    parser.add_argument(
        "--language",
        default=None,
        help="目标编程语言（默认读取 config.yaml 的 defaults.language）",
    )
    parser.add_argument(
        "--query",
        action="append",
        help="直接指定搜索关键词（可多次使用，跳过 Keyword_Node 的 LLM 泛化）",
    )

    args = parser.parse_args()
    topic, language = resolve_topic_language(args)

    print(f"\n{'='*60}")
    print(f"自动化漏洞挖掘智能体 - LangGraph Workflow")
    print(f"{'='*60}")
    print(f"研究课题: {topic}")
    print(f"目标语言: {language}")
    print(f"（来源: config.yaml defaults；可用 --topic / --language 覆盖）")
    if args.query:
        print(f"直接关键词: {args.query}")
    print(f"{'='*60}\n")

    while True:
        print(f"\n{'='*60}")
        print(f"请选择运行模式:")
        print(f"{'='*60}")
        print(f"  1. 完整流程（Keyword_Node → … → Verify_Node → Summary_Node）")
        print(f"  2. 单独运行某个节点")
        print(f"  3. 退出")
        print(f"{'='*60}")

        while True:
            choice = input("请输入 1、2 或 3: ").strip()
            if choice in ["1", "2", "3"]:
                break
            print("请输入有效的选项（1、2 或 3）")

        if choice == "3":
            print(f"\n{'='*60}")
            print(f"👋 感谢使用！再见！")
            print(f"{'='*60}")
            return

        if choice == "1":
            run_complete_workflow(args)
        else:
            print(f"\n{'='*60}")
            print(f"请选择要运行的节点:")
            print(f"{'='*60}")
            print(f"  0. Keyword_Node - 关键词泛化")
            print(f"  1. Profile_Node - 课题过滤画像（Topic Profile）")
            print(f"  2. Issue_Node - 漏洞打捞（搜索+过滤入库）")
            print(f"  3. IssueCode_Node - Issue 源码下载/补全")
            print(f"  4. Commit_Node - 从 Issue/PR 反查提交入库")
            print(f"  5. Fact_Node - 生成 case facts（不合成规则）")
            print(f"  6. Rule_Node - 从已有 case facts 合成规则")
            print(f"  7. Search_Node - 零日搜索")
            print(f"  8. CandidateCode_Node - 候选源码下载")
            print(f"  9. Verify_Node - 代码验证")
            print(f" 10. Checker_Node - 根据规则生成 SootUp 检测器（tool/）")
            print(f" 11. Detect_Node - 跑检测器（config.yaml 的 node_11.target：.java / 工程目录 / .jar）")
            print(f" 12. Summary_Node - 汇总 Keyword_Node–Verify_Node 产物，写出 node_summary.md")
            print(f"{'='*60}")

            while True:
                node_choice = input("请输入节点编号: ").strip()
                if node_choice in [str(i) for i in range(13)]:
                    node_choice = int(node_choice)
                    break
                print("请输入有效的选项（0-12）")

            run_single_node(node_choice, args)


if __name__ == "__main__":
    main()
