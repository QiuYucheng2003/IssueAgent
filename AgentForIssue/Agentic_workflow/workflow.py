import json
import os
from typing import TypedDict, Dict, Any, List
from langgraph.graph import StateGraph, END

from .nodes import (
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
    run_node_summary,
    NODE_2_RESULT_FILE,
)
from config_loader import get_config


class ResearchState(TypedDict):
    topic: str
    language: str
    queries: List[str]
    node_0_result: Dict[str, Any]
    node_1_result: Dict[str, Any]
    node_2_result: Dict[str, Any]
    node_3_result: Dict[str, Any]
    node_4_result: Dict[str, Any]
    node_5_result: Dict[str, Any]
    node_6_result: Dict[str, Any]
    node_7_result: Dict[str, Any]
    node_8_result: Dict[str, Any]
    node_9_result: Dict[str, Any]
    node_summary_result: Dict[str, Any]


def _build_node_config_overrides() -> Dict[str, Dict[str, Any]]:
    """
    从 config.yaml 读取节点配置，支持代码级覆盖。
    config.yaml 为默认值，代码中可以覆盖用于测试。
    """
    config = get_config()
    workflow_cfg = config.get("workflow", {})

    node_config = {}
    for node_name in [
        "node_0",
        "node_1",
        "node_2",
        "node_3",
        "node_4",
        "node_5",
        "node_6",
        "node_7",
        "node_8",
        "node_9",
        "node_10",
        "node_11",
        "node_summary",
    ]:
        cfg = workflow_cfg.get(node_name, {})
        if cfg:
            node_config[node_name] = dict(cfg)

    # 代码级覆盖（用于快速调整测试参数）
    # 注意：修改 config.yaml 中的值是更推荐的方式
    _APPLY_CODE_OVERRIDES = True  # 设为 False 可完全使用 config.yaml 中的值

    if _APPLY_CODE_OVERRIDES:
        overrides = {
            "node_9": {"max_candidates": 0},
        }
        for node_name, override_cfg in overrides.items():
            if node_name not in node_config:
                node_config[node_name] = {}
            node_config[node_name].update(override_cfg)

    return node_config


NODE_CONFIG = _build_node_config_overrides()


def node_0_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_0(
        topic=state["topic"],
        **NODE_CONFIG.get("node_0", {}),
    )
    return {"node_0_result": result, "queries": result["queries"]}


def node_1_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_1(
        topic=state["topic"],
        language=state["language"],
        **NODE_CONFIG.get("node_1", {}),
    )
    return {"node_1_result": result}


def node_2_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_2(
        queries=state["queries"],
        topic=state["topic"],
        language=state["language"],
        **NODE_CONFIG.get("node_2", {}),
    )
    return {"node_2_result": result}


def decide_after_node2(state: ResearchState) -> str:
    count = 0
    if os.path.exists(NODE_2_RESULT_FILE):
        with open(NODE_2_RESULT_FILE, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    count += 1

    print(f"\n{'='*60}")
    print(f"📊 当前 node_2_result.json 记录数: {count}")
    print(f"{'='*60}")

    while True:
        choice = input("\n请选择下一步操作:\n"
                       "  1. 继续运行 IssueCode_Node（随后 Commit_Node → … → Verify_Node）\n"
                       "  2. 再跑一遍 Issue_Node（继续收集案例；会先经 Profile_Node 校验/复用 profile）\n"
                       "请输入 1 或 2: ").strip()
        if choice == "1":
            print("✓ 选择继续运行 IssueCode_Node")
            return "node_3"
        elif choice == "2":
            print("✓ 选择再跑一遍 Issue_Node（经 Profile_Node）")
            return "node_1"
        else:
            print("⚠️ 无效输入，请输入 1 或 2")


def node_3_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_3(**NODE_CONFIG.get("node_3", {}))
    return {"node_3_result": result}


def node_4_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_4(
        topic=state["topic"],
        language=state["language"],
        **NODE_CONFIG.get("node_4", {}),
    )
    return {"node_4_result": result}


def node_5_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_5()
    return {"node_5_result": result}


def node_6_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_6()
    return {"node_6_result": result}


def node_7_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_7(
        **NODE_CONFIG.get("node_7", {}),
        language=state["language"],
        topic=state["topic"],
    )
    return {"node_7_result": result}


def node_8_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_8(**NODE_CONFIG.get("node_8", {}))
    return {"node_8_result": result}


def node_9_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_9(
        language=state["language"],
        **NODE_CONFIG.get("node_9", {}),
    )
    return {"node_9_result": result}


def node_summary_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_summary(
        topic=state.get("topic"),
        language=state.get("language"),
        **NODE_CONFIG.get("node_summary", {}),
    )
    return {"node_summary_result": result}


def _add_main_path_nodes(workflow: StateGraph) -> None:
    workflow.add_node("node_1", node_1_step)
    workflow.add_node("node_2", node_2_step)
    workflow.add_node("node_3", node_3_step)
    workflow.add_node("node_4", node_4_step)
    workflow.add_node("node_5", node_5_step)
    workflow.add_node("node_6", node_6_step)
    workflow.add_node("node_7", node_7_step)
    workflow.add_node("node_8", node_8_step)
    workflow.add_node("node_9", node_9_step)
    workflow.add_node("node_summary", node_summary_step)

    workflow.add_edge("node_1", "node_2")
    workflow.add_conditional_edges("node_2", decide_after_node2)
    workflow.add_edge("node_3", "node_4")
    workflow.add_edge("node_4", "node_5")
    workflow.add_edge("node_5", "node_6")
    workflow.add_edge("node_6", "node_7")
    workflow.add_edge("node_7", "node_8")
    workflow.add_edge("node_8", "node_9")
    workflow.add_edge("node_9", "node_summary")
    workflow.add_edge("node_summary", END)


def build_workflow() -> StateGraph:
    workflow = StateGraph(ResearchState)
    workflow.add_node("node_0", node_0_step)
    _add_main_path_nodes(workflow)
    workflow.add_edge("node_0", "node_1")
    workflow.set_entry_point("node_0")
    return workflow


def build_workflow_direct_queries(queries: List[str], topic: str) -> StateGraph:
    """跳过 Keyword_Node；仍经 Profile_Node 确保 profile，再进 Issue_Node。"""
    workflow = StateGraph(ResearchState)
    _add_main_path_nodes(workflow)
    workflow.set_entry_point("node_1")
    return workflow
