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
from Agentic_workflow.config_loader import get_base_dir, get_default, get_results_dir, reload_config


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
    print("完整流程：Keyword_Node → Profile_Node → Issue_Node → IssueCode_Node → Commit_Node → Fact_Node → Rule_Node → Search_Node → CandidateCode_Node → Verify_Node")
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
                if nine.get("skipped_count") is not None:
                    print(f"   - 无切片跳过: {nine.get('skipped_count', 0)}")
                if nine.get("llm_calls") is not None:
                    print(f"   - 调用 LLM: {nine.get('llm_calls', 0)}")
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


def _prompt_pipeline_scope(node_title: str, allow_jdk: bool = False, language: str = "") -> str:
    from Agentic_workflow.nodes import (
        _load_node7_search_scope,
        _normalize_node7_search_scope,
    )

    lang = (language or "").strip().lower()
    if lang not in {"java", "c", "c++", "cpp"}:
        shown = language.strip() if language and language.strip() else "defaults.language"
        print(f"\n{node_title} 按当前语言搜索 GitHub：{shown}")
        return "best_match"

    saved = _load_node7_search_scope()
    last = _normalize_node7_search_scope(saved.get("search_scope")) if saved else "best_match"
    if last == "android_app":
        last_label = "2. Android 应用定向"
    elif last == "jdk_local":
        last_label = "3. 本地 JDK 源码" if allow_jdk else "本地 JDK（本节点不可用）"
    else:
        last_label = "1. 原来的（GitHub best match）"
    print(f"\n{'='*60}")
    print(f"{node_title} 搜索范围:")
    print(f"{'='*60}")
    print("  1. 原来的（GitHub best match / node_7_modeN）")
    print("  2. Android 应用定向（node_7_android_modeN）")
    if allow_jdk:
        print("  3. 本地 JDK 源码（node_7_jdk_modeN，读 config 里的 source_root）")
        print(f"  上次选择: {last_label}（这次仍须选 1、2 或 3）")
    else:
        print(f"  上次选择: {last_label}（这次仍须选 1 或 2）")
    print(f"{'='*60}")
    while True:
        choice = input("请输入 1、2 或 3: " if allow_jdk else "请输入 1 或 2: ").strip()
        if choice == "1":
            return "best_match"
        if choice == "2":
            return "android_app"
        if allow_jdk and choice == "3":
            return "jdk_local"
        print("请输入有效的选项（1、2 或 3）" if allow_jdk else "请输入有效的选项（1 或 2）")


def run_single_node(node_choice, args):
    from Agentic_workflow.nodes import (
        run_node_0,
        run_node_1,
        run_node_2,
        run_node_3,
        run_node_4,
        run_node_4_search,
        run_node_14,
        run_node_5,
        run_node_6,
        run_node_7,
        run_node_8,
        run_node_9,
        run_node_10,
    )
    from Agentic_workflow.node_11 import run_node_11
    from Agentic_workflow.node_15 import run_node_15
    from Agentic_workflow.node_16 import run_node_16
    from Agentic_workflow.node_17 import run_node_17
    from Agentic_workflow.node_18 import run_node_18
    from Agentic_workflow.node_19 import run_node_19
    from Agentic_workflow.node_20 import run_node_20
    from Agentic_workflow.node_21 import run_node_21
    from Agentic_workflow.node_22 import run_node_22
    from Agentic_workflow.node_23 import run_node_23
    from Agentic_workflow.node_24 import run_node_24
    from Agentic_workflow.node_25 import run_node_25
    from Agentic_workflow.node_26 import run_node_26
    from Agentic_workflow.node_27 import run_node_27
    from Agentic_workflow.node_28 import run_node_28
    from Agentic_workflow.node_29 import run_node_29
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
        queries_file = os.path.join(get_base_dir(), "node_0_keywords.txt")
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
    elif node_choice == 13:
        print(f"\n🚀 单独运行 Commit_Search_Node（直接搜索 commit 入库）...")
        queries_file = os.path.join(get_base_dir(), "node_0_keywords.txt")
        if os.path.exists(queries_file):
            with open(queries_file, "r") as f:
                queries = [line.strip() for line in f if line.strip()]
        else:
            queries = args.query or []

        if not queries:
            print("❌ 没有找到关键词，请先运行 Keyword_Node 或使用 --query 参数")
            return

        result = run_node_4_search(
            topic=topic,
            language=language,
            queries=queries,
            **NODE_CONFIG.get("node_4_search", {}),
        )
        print(f"\n📊 Commit_Search_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            print(f"   - 本轮新增: {result.get('added_count', 0)}")
            print(f"   - 提交库: {result.get('result_file', '')}")
            for stat in result.get("per_query_stats") or []:
                print(
                    f"   - {stat.get('query')}: "
                    f"+{stat.get('accepted', 0)} "
                    f"llm={stat.get('llm_seen', 0)} "
                    f"({stat.get('stop_reason', '')})"
                )
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 14:
        print(f"\n🚀 单独运行 Merge_Commit_Node（两路 commit 库按 sha 并集）...")
        result = run_node_14(**NODE_CONFIG.get("node_14", {}))
        print(f"\n📊 Merge_Commit_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            print(f"   - Issue 通道: {result.get('issue_count', 0)}")
            print(f"   - 搜索通道: {result.get('search_count', 0)}")
            print(f"   - 搜索入选: {result.get('search_kept', 0)}")
            print(f"   - sha 碰撞丢弃: {result.get('search_dropped_dup', 0)}")
            print(f"   - 并集条数: {result.get('final_count', 0)}")
            print(f"   - 并集文件: {result.get('result_file', '')}")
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
                f"dup_sha={bs.get('skipped_dup_sha', 0)} "
                f"search={bs.get('accepted_commit_search', 0)}"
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
        _, language = resolve_topic_language(args)
        search_scope = _prompt_pipeline_scope("Search_Node", language=language)
        node7_kwargs = dict(NODE_CONFIG.get("node_7", {}) or {})
        node7_kwargs.pop("android_app", None)
        node7_kwargs.pop("jdk_local", None)
        node7_kwargs["search_scope"] = search_scope
        result = run_node_7(
            **node7_kwargs,
            language=language,
            topic=topic,
        )
        print(f"\n📊 Search_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            if result.get("search_scope"):
                print(f"   - 搜索范围: {result.get('search_scope')}")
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
            if result.get("search_languages"):
                print(f"   - 搜索语言: {result.get('search_languages')}")
            for stat in result.get("per_mode_stats") or []:
                lang = stat.get("search_language") or ""
                prefix = f"[{lang}] " if lang else ""
                print(
                    f"   - {prefix}mode{stat.get('pattern_index')} {stat.get('pattern_name', '')}: "
                    f"+{stat.get('accepted', 0)}/{stat.get('queries_used', 0)} "
                    f"(hit={stat.get('queries_hit', 0)}, miss={stat.get('queries_miss', 0)})"
                )
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 8:
        print(f"\n🚀 单独运行 CandidateCode_Node（候选源码下载）...")
        _, language = resolve_topic_language(args)
        search_scope = _prompt_pipeline_scope("CandidateCode_Node", language=language)
        node8_kwargs = dict(NODE_CONFIG.get("node_8", {}) or {})
        node8_kwargs["search_scope"] = search_scope
        result = run_node_8(**node8_kwargs)
        print(f"\n📊 CandidateCode_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            if result.get("search_scope"):
                print(f"   - 搜索范围: {result.get('search_scope')}")
            if result.get("candidates_stem"):
                print(f"   - 候选前缀: {result.get('candidates_stem')}_modeN_candidates.jsonl")
            print(f"   - 总条目: {result.get('total', 0)}")
            print(f"   - 跳过(已补全): {result.get('skipped', 0)}")
            print(f"   - 本轮成功: {result.get('newly_true', 0)}")
            print(f"   - 本轮失败: {result.get('still_false', 0)}")
            print(f"   - 本轮 native 文件: {result.get('native_downloaded', 0)}")
            print(f"   - 源码目录: {result.get('source_code_dir', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 9:
        print(f"\n🚀 单独运行 Verify_Node（代码验证）...")
        _, language = resolve_topic_language(args)
        search_scope = _prompt_pipeline_scope("Verify_Node", allow_jdk=True, language=language)
        node9_kwargs = dict(NODE_CONFIG.get("node_9", {}) or {})
        node9_kwargs["search_scope"] = search_scope
        result = run_node_9(language=language, **node9_kwargs)
        print(f"\n📊 Verify_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            if result.get("search_scope"):
                print(f"   - 搜索范围: {result.get('search_scope')}")
            if result.get("candidates_stem"):
                print(f"   - 候选前缀: {result.get('candidates_stem')}_modeN_candidates.jsonl")
            print(f"   - 验证候选数: {result.get('verified_count', 0)}")
            print(f"   - 确认误用数: {result.get('misuse_count', 0)}")
            if result.get("skipped_count") is not None:
                print(f"   - 无切片跳过: {result.get('skipped_count', 0)}")
            if result.get("llm_calls") is not None:
                print(f"   - 调用 LLM: {result.get('llm_calls', 0)}")
            if result.get("verified_file"):
                print(f"   - 结果文件: {result['verified_file']}")
            if result.get("report_file"):
                print(f"   - 报告文件: {result['report_file']}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 10:
        print("\n🚀 单独运行 Repo_Node（按种子仓库和 topic 标签收集）...")
        result = run_node_10(
            topic=topic,
            language=language,
            **NODE_CONFIG.get("node_10", {}),
        )
        print("\n📊 Repo_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        print(f"   - 仓库数: {result.get('count', 0)}")
        print(f"   - 本轮新增: {result.get('added', 0)}")
        if result.get("repos_file"):
            print(f"   - 名单: {result['repos_file']}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 11:
        print(f"\n🚀 单独运行 Extract_Node（按规则符号抽取所在函数）...")
        _, language = resolve_topic_language(args)
        search_scope = _prompt_pipeline_scope("Extract_Node", allow_jdk=True, language=language)
        node11_kwargs = dict(NODE_CONFIG.get("node_11", {}) or {})
        node11_kwargs["search_scope"] = search_scope
        result = run_node_11(**node11_kwargs)
        print(f"\n📊 Extract_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            if result.get("search_scope"):
                print(f"   - 搜索范围: {result.get('search_scope')}")
            if result.get("extract_prefix"):
                print(f"   - 抽取前缀: {result.get('extract_prefix')}_modeN_extract.jsonl")
            print(f"   - 候选条数: {result.get('total', 0)}")
            print(f"   - hit_hints: {result.get('hint_count', 0)}")
            for key, val in (result.get("by_status") or {}).items():
                print(f"   - {key}: {val}")
            for path in result.get("output_files") or []:
                print(f"   - 产出: {path}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 15:
        print(f"\n🚀 单独运行 Critic_Node（复核 Node 9 已确认的误用）...")
        _, language = resolve_topic_language(args)
        search_scope = _prompt_pipeline_scope("Critic_Node", allow_jdk=True, language=language)
        result = run_node_15(
            search_scope=search_scope,
            **(NODE_CONFIG.get("node_15", {}) or {}),
        )
        print(f"\n📊 Critic_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            print(f"   - Node 9 确认: {result.get('confirmed', 0)}")
            print(f"   - 已核对: {result.get('checked', 0)}")
            print(f"   - 留下: {result.get('kept', 0)}")
            print(f"   - 拿掉: {result.get('dropped', 0)}")
            print(f"   - 调用 LLM: {result.get('llm_calls', 0)}")
            print(
                f"   - 已上报 43 条: 留下 {result.get('reported_kept', 0)}，"
                f"拿掉 {result.get('reported_dropped', 0)}"
            )
            if result.get("report_file"):
                print(f"   - 报告文件: {result['report_file']}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 16:
        print(f"\n🚀 单独运行 Gate_Node（按创建点过滤 Node 11 切片）...")
        _, language = resolve_topic_language(args)
        search_scope = _prompt_pipeline_scope("Gate_Node", allow_jdk=True, language=language)
        result = run_node_16(search_scope=search_scope)
        print(f"\n📊 Gate_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success") or result.get("total") is not None:
            print(f"   - 候选: {result.get('total', 0)}")
            print(f"   - 留下: {result.get('kept', 0)}")
            print(f"   - 丢掉: {result.get('dropped', 0)}")
            if result.get("confirmed_total"):
                print(
                    f"   - Node 9 确认: 留下 {result.get('confirmed_kept', 0)} / "
                    f"{result.get('confirmed_total', 0)}"
                )
                print(
                    f"   - 已上报: 留下 {result.get('reported_kept', 0)} / "
                    f"{result.get('reported_total', 0)}"
                )
            if result.get("report_file"):
                print(f"   - 报告文件: {result['report_file']}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 17:
        print(f"\n🚀 单独运行 Dataset_Node（筛出小模型用的 commit）...")
        result = run_node_17(**(NODE_CONFIG.get("node_17", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("success"):
            print(f"   - 记录: {result.get('records', 0)}")
            print(f"   - 非 ok: {result.get('skipped_not_ok', 0)}")
            print(f"   - 一对一: {result.get('only_commit', 0)}")
            print(f"   - 主 commit: {result.get('primary_commit', 0)}")
            print(f"   - 重复 sha 丢掉: {result.get('skipped_duplicate_sha', 0)}")
            print(f"   - 案例清单: {result.get('kept', 0)}")
            print(f"   - 清单文件: {result.get('output_file', '')}")
            if result.get("sample_extensions"):
                print(
                    f"   - 样本扩展名 ({result.get('extensions_source', '')}): "
                    f"{', '.join(result.get('sample_extensions') or [])}"
                )
            print(f"   - useful: {result.get('useful', 0)}")
            print(f"   - 无这种扩展名: {result.get('no_extension', 0)}")
            print(f"   - 无本地源码: {result.get('no_source', 0)}")
            print(f"   - 重复补丁: {result.get('duplicate_patch', 0)}")
            print(f"   - 没有共同调用: {result.get('no_shared_change', 0)}")
            if result.get("useful_file"):
                print(f"   - useful 文件: {result.get('useful_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 18:
        print(f"\n🚀 单独运行 Dataset_Node（逐条判定补丁是否贴近 topic）...")
        result = run_node_18(topic=topic, **(NODE_CONFIG.get("node_18", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("input") is not None:
            print(f"   - 输入: {result.get('input', 0)}")
            print(f"   - 留下: {result.get('kept', 0)}")
            print(f"   - 丢掉: {result.get('dropped', 0)}")
            print(f"   - 沿用缓存: {result.get('reused', 0)}")
            print(f"   - 新判: {result.get('judged', 0)}")
            print(f"   - 调用失败: {result.get('failed', 0)}")
            if result.get("kept_file"):
                print(f"   - 留下文件: {result.get('kept_file', '')}")
            if result.get("judgments_file"):
                print(f"   - 判定文件: {result.get('judgments_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 19:
        print(f"\n🚀 单独运行 Dataset_Node（按改动块再切一刀）...")
        result = run_node_19(topic=topic, **(NODE_CONFIG.get("node_19", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("input") is not None:
            print(f"   - 输入: {result.get('input', 0)}")
            print(f"   - 留下: {result.get('kept', 0)}")
            print(f"   - 丢掉: {result.get('dropped', 0)}")
            print(f"   - 未完成: {result.get('incomplete', 0)}")
            print(f"   - 改动块: {result.get('hunks', 0)}")
            print(f"   - 块留下: {result.get('hunks_kept', 0)}")
            print(f"   - 块丢掉: {result.get('hunks_dropped', 0)}")
            print(f"   - 沿用缓存: {result.get('reused', 0)}")
            print(f"   - 新判: {result.get('judged', 0)}")
            print(f"   - 调用失败: {result.get('failed', 0)}")
            if result.get("kept_file"):
                print(f"   - 留下文件: {result.get('kept_file', '')}")
            if result.get("judgments_file"):
                print(f"   - 判定文件: {result.get('judgments_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 20:
        print(f"\n🚀 单独运行 Dataset_Node（补留下文件用到的头文件）...")
        result = run_node_20(**(NODE_CONFIG.get("node_20", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("input") is not None:
            print(f"   - 输入: {result.get('input', 0)}")
            print(f"   - 新补: {result.get('downloaded', 0)}")
            print(f"   - 已有: {result.get('cached', 0)}")
            print(f"   - 系统头文件: {result.get('system', 0)}")
            print(f"   - 第三方: {result.get('third_party', 0)}")
            print(f"   - 找不到: {result.get('unresolved', 0)}")
            print(f"   - 失败: {result.get('error', 0) + result.get('tree_error', 0)}")
            if result.get("report_file"):
                print(f"   - 报告: {result.get('report_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 21:
        print(f"\n🚀 单独运行 Dataset_Node（抽取正例和反例）...")
        result = run_node_21(**(NODE_CONFIG.get("node_21", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("input") is not None:
            print(f"   - 输入: {result.get('input', 0)}")
            print(f"   - 正反例: {result.get('pairs', 0)}")
            print(f"   - 留下: {result.get('kept', 0)}")
            print(f"   - 丢掉: {result.get('dropped', 0)}")
            print(f"   - 并进函数体: {result.get('merged', 0)}")
            if result.get("pairs_file"):
                print(f"   - 正反例文件: {result.get('pairs_file', '')}")
            if result.get("report_file"):
                print(f"   - 报告: {result.get('report_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 22:
        print(f"\n🚀 单独运行 Dataset_Node（按一处误用分组）...")
        result = run_node_22(**(NODE_CONFIG.get("node_22", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("input") is not None:
            print(f"   - 输入: {result.get('input', 0)}")
            print(f"   - 误用: {result.get('groups', 0)}")
            print(f"   - 单函数: {result.get('single', 0)}")
            print(f"   - 多函数: {result.get('multi', 0)}")
            print(f"   - 最大一组: {result.get('largest', 0)}")
            if result.get("groups_file"):
                print(f"   - 分组文件: {result.get('groups_file', '')}")
            if result.get("report_file"):
                print(f"   - 报告: {result.get('report_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 23:
        print(f"\n🚀 单独运行 Dataset_Node（按一处误用画图）...")
        result = run_node_23(**(NODE_CONFIG.get("node_23", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("input") is not None:
            print(f"   - 输入: {result.get('input', 0)}")
            print(f"   - 误用: {result.get('groups', 0)}")
            print(f"   - 拆开: {result.get('split', 0)}")
            print(f"   - 图: {result.get('graphs', 0)}")
            print(f"   - 有路径: {result.get('with_marked_path', 0)}")
            print(f"   - 退回顺序: {result.get('fallback_groups', 0)}")
            if result.get("graphs_file"):
                print(f"   - 图文件: {result.get('graphs_file', '')}")
            if result.get("report_file"):
                print(f"   - 报告: {result.get('report_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 24:
        print(f"\n🚀 单独运行 Dataset_Node（筛出能说明误用的图）...")
        result = run_node_24(**(NODE_CONFIG.get("node_24", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("input") is not None:
            print(f"   - 输入: {result.get('input', 0)}")
            print(f"   - 留下: {result.get('kept', 0)}")
            print(f"   - 去掉: {result.get('dropped', 0)}")
            print(f"   - 图: {result.get('graphs', 0)}")
            print(f"   - 敏感调用没被改: {result.get('sensitive_unchanged', 0)}")
            print(f"   - 宏没展开: {result.get('unresolved_macro', 0)}")
            print(f"   - 看不到敏感调用: {result.get('no_sensitive_edit', 0)}")
            if result.get("samples_file"):
                print(f"   - 样本: {result.get('samples_file', '')}")
            if result.get("report_file"):
                print(f"   - 报告: {result.get('report_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 25:
        print(f"\n🚀 单独运行 Dataset_Node（逐对图写事实）...")
        result = run_node_25(**(NODE_CONFIG.get("node_25", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("input") is not None:
            print(f"   - 输入: {result.get('input', 0)}")
            print(f"   - 可用: {result.get('usable', 0)}")
            print(f"   - 失败: {result.get('failed', 0)}")
            print(f"   - 沿用: {result.get('reused', 0)}")
            print(f"   - 新写: {result.get('written', 0)}")
            if result.get("facts_file"):
                print(f"   - 事实: {result.get('facts_file', '')}")
            if result.get("report_file"):
                print(f"   - 报告: {result.get('report_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 26:
        print(f"\n🚀 单独运行 Dataset_Node（事实归成训练类）...")
        result = run_node_26(**(NODE_CONFIG.get("node_26", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("input") is not None:
            print(f"   - 输入: {result.get('input', 0)}")
            print(f"   - 可用: {result.get('usable', 0)}")
            print(f"   - 签名: {result.get('signatures', 0)}")
            print(f"   - 类数: {result.get('patterns', 0)}")
            print(f"   - 主类: {result.get('primary_pattern_id', '')} ({result.get('primary_count', 0)})")
            print(f"   - 可训练: {result.get('for_training_patterns', [])}")
            if result.get("patterns_file"):
                print(f"   - 类别文件: {result.get('patterns_file', '')}")
            if result.get("assignments_file"):
                print(f"   - 归属: {result.get('assignments_file', '')}")
            if result.get("report_file"):
                print(f"   - 报告: {result.get('report_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 27:
        print(f"\n🚀 单独运行 Dataset_Node（主类做成训练图）...")
        result = run_node_27(**(NODE_CONFIG.get("node_27", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("input") is not None:
            print(f"   - 对: {result.get('pairs', 0)}")
            print(f"   - 图: {result.get('graphs', 0)}")
            print(f"   - yes: {result.get('yes', 0)}")
            print(f"   - no: {result.get('no', 0)}")
            print(f"   - 对照: {result.get('baseline_correct', 0)}/{result.get('baseline_total', 0)}")
            print(f"   - 划分: {result.get('split', '')}")
            if result.get("graphs_file"):
                print(f"   - 训练图: {result.get('graphs_file', '')}")
            if result.get("vocab_file"):
                print(f"   - 词表: {result.get('vocab_file', '')}")
            if result.get("report_file"):
                print(f"   - 报告: {result.get('report_file', '')}")
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 28:
        print(f"\n🚀 单独运行 Dataset_Node（训练主类 GCN）...")
        result = run_node_28(**(NODE_CONFIG.get("node_28", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("test_total"):
            print(f"   - 折数: {result.get('folds', 0)}")
            print(f"   - 测试: {result.get('test_correct', 0)}/{result.get('test_total', 0)}")
            print(f"   - 改前分数更高: {result.get('pair_no_higher', 0)}/{result.get('pair_total', 0)}")
            print("   - 正类: 仍有误用（no），各折测试图合在一起")
            print(
                f"   - TP/FP/FN/TN: "
                f"{result.get('tp', 0)}/{result.get('fp', 0)}/{result.get('fn', 0)}/{result.get('tn', 0)}"
            )
            print(
                f"   - P/R/F1: "
                f"{result.get('precision')} / {result.get('recall')} / {result.get('f1')}"
            )
            if result.get("report_file"):
                print(f"   - 报告: {result.get('report_file', '')}")
            if result.get("model_file"):
                print(f"   - 权重: {result.get('model_file', '')}")
            if result.get("runs_file"):
                print(
                    f"   - 历史: {result.get('runs_file', '')}"
                    f" | {result.get('graph_id', '')}"
                    f" | 第 {result.get('run_id', 0)} 次"
                )
        if result.get("error"):
            print(f"   - 错误信息: {result['error']}")
    elif node_choice == 29:
        print(f"\n🚀 单独运行 Dataset_Node（给 Node 11 切片打分）...")
        result = run_node_29(**(NODE_CONFIG.get("node_29", {}) or {}))
        print(f"\n📊 Dataset_Node 结果:")
        print(f"   - 执行状态: {'✅ 成功' if result.get('success') else '❌ 失败'}")
        if result.get("hints") is not None:
            print(f"   - 切片: {result.get('hints', 0)}")
            print(f"   - 打分: {result.get('scored', 0)}")
            print(f"   - 没有正文: {result.get('empty_body', 0)}")
            print(f"   - 判成 no: {result.get('predicted_no', 0)}")
            print(f"   - 判成 yes: {result.get('predicted_yes', 0)}")
            print(f"   - 判成 no 且没有释放: {result.get('predicted_no_without_release', 0)}")
            print(f"   - 候选留下: {result.get('candidates_kept', 0)}")
            print(f"   - 候选拿掉: {result.get('candidates_dropped', 0)}")
            print(f"   - 其他类型跳过的切片: {result.get('skipped_hints', 0)}")
            if result.get("scores_file"):
                print(f"   - 分数: {result.get('scores_file', '')}")
            if result.get("report_file"):
                print(f"   - 报告: {result.get('report_file', '')}")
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
    print(f"结果目录: {get_results_dir()}")
    print(f"（来源: config.yaml defaults；可用 --topic / --language 覆盖）")
    if args.query:
        print(f"直接关键词: {args.query}")
    print(f"{'='*60}\n")

    while True:
        print(f"\n{'='*60}")
        print(f"请选择运行模式:")
        print(f"{'='*60}")
        print(f"  1. 完整流程（Keyword_Node → … → Verify_Node）")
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
            print(f" 13. Commit_Search_Node - 直接搜索 commit（追加写入 node_4_commits_search.jsonl）")
            print(f" 14. Merge_Commit_Node - 两路 commit 库并集（写出 node_4_commits_final.jsonl）")
            print(f"  5. Fact_Node - 生成 case facts（不合成规则）")
            print(f"  6. Rule_Node - 从已有 case facts 合成规则")
            print(f"  7. Search_Node - 零日搜索（原来的 / Android 应用定向）")
            print(f"  8. CandidateCode_Node - 候选源码下载（原来的 / Android 应用定向）")
            print(f"  9. Verify_Node - 代码验证（原来的 / Android / 本地 JDK）")
            print(f" 10. Repo_Node - 按种子仓库和 topic 标签收集，写出 topic_repos.jsonl")
            print(f" 11. Extract_Node - 静态抽取（原来的 / Android / 本地 JDK）")
            print(f" 15. Critic_Node - 复核 Node 9 已确认的误用（原来的 / Android / 本地 JDK）")
            print(f" 16. Gate_Node - 按创建点过滤 Node 11 切片（不调模型，不改 Node 9）")
            print(f" 17. Dataset_Node - 筛 commit 清单，再写出 node_17_useful_data.jsonl")
            print(f" 18. Dataset_Node - 逐条判定补丁是否贴近 topic")
            print(f" 19. Dataset_Node - 按改动块再切一刀")
            print(f" 20. Dataset_Node - 补留下文件用到的头文件")
            print(f" 21. Dataset_Node - 抽取正例和反例")
            print(f" 22. Dataset_Node - 按一处误用分组")
            print(f" 23. Dataset_Node - 按一处误用画图")
            print(f" 24. Dataset_Node - 筛出能说明误用的图")
            print(f" 25. Dataset_Node - 逐对图写事实")
            print(f" 26. Dataset_Node - 事实归成训练类")
            print(f" 27. Dataset_Node - 主类做成训练图")
            print(f" 28. Dataset_Node - 训练主类 GCN")
            print(f" 29. Dataset_Node - 给 Node 11 切片打分")
            print(f"{'='*60}")

            valid_nodes = {"0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "13", "14", "15", "16", "17", "18", "19", "20", "21", "22", "23", "24", "25", "26", "27", "28", "29"}
            while True:
                node_choice = input("请输入节点编号: ").strip()
                if node_choice in valid_nodes:
                    node_choice = int(node_choice)
                    break
                print("请输入上面列出的编号")

            run_single_node(node_choice, args)


if __name__ == "__main__":
    main()
