import json
import os
from typing import TypedDict, Dict, Any, List
from langgraph.graph import StateGraph, END

from .nodes import run_node_0, run_node_1, run_node_2, run_node_3, run_node_4, run_node2_1, run_node2_2, NODE_1_RESULT_FILE
from config_loader import get_node_config, get_config


class ResearchState(TypedDict):
    topic: str
    language: str
    queries: List[str]
    node_0_result: Dict[str, Any]
    node_1_result: Dict[str, Any]
    node_2_result: Dict[str, Any]
    node2_1_result: Dict[str, Any]
    node2_2_result: Dict[str, Any]
    node_3_result: Dict[str, Any]
    node_4_result: Dict[str, Any]


def _build_node_config_overrides() -> Dict[str, Dict[str, Any]]:
    """
    从 config.yaml 读取节点配置，支持代码级覆盖。
    config.yaml 为默认值，代码中可以覆盖用于测试。
    """
    config = get_config()
    workflow_cfg = config.get("workflow", {})

    # 从 config.yaml 读取默认值
    node_config = {}
    for node_name in ["node_0", "node_1", "node_2", "node_3", "node_4", "node2_1", "node2_2", "node_2_3"]:
        cfg = workflow_cfg.get(node_name, {})
        if cfg:
            node_config[node_name] = dict(cfg)

    # 代码级覆盖（用于快速调整测试参数）
    # 注意：修改 config.yaml 中的值是更推荐的方式
    _APPLY_CODE_OVERRIDES = True  # 设为 False 可完全使用 config.yaml 中的值

    if _APPLY_CODE_OVERRIDES:
        # 测试友好的默认值
        overrides = {
            "node_1": {"max_cases": 10, "issues_per_query": 3},
            "node_3": {"max_queries": 1, "max_per_query": 2},
            "node_4": {"max_candidates": 0},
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
        queries=state["queries"],
        topic=state["topic"],
        language=state["language"],
        **NODE_CONFIG.get("node_1", {}),
    )
    return {"node_1_result": result}


def decide_after_node1(state: ResearchState) -> str:
    count = 0
    if os.path.exists(NODE_1_RESULT_FILE):
        with open(NODE_1_RESULT_FILE, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    count += 1

    print(f"\n{'='*60}")
    print(f"📊 当前 node_1_result.json 记录数: {count}")
    print(f"{'='*60}")

    while True:
        choice = input("\n请选择下一步操作:\n"
                       "  1. 继续运行节点 2（提炼缺陷模式）\n"
                       "  2. 再跑一遍节点 1（继续收集案例）\n"
                       "请输入 1 或 2: ").strip()
        if choice == "1":
            print("✓ 选择继续运行节点 2")
            return "node_2"
        elif choice == "2":
            print("✓ 选择再跑一遍节点 1")
            return "node_1"
        else:
            print("⚠️ 无效输入，请输入 1 或 2")


def node_2_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_2()
    return {"node_2_result": result}


def node_3_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_3(
        language=state["language"],
        **NODE_CONFIG.get("node_3", {}),
    )
    return {"node_3_result": result}


def node_4_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node_4(
        language=state["language"],
        **NODE_CONFIG.get("node_4", {}),
    )
    return {"node_4_result": result}


def node2_1_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node2_1(language=state["language"])
    return {"node2_1_result": result}


def node2_2_step(state: ResearchState) -> Dict[str, Any]:
    result = run_node2_2(language=state["language"])
    return {"node2_2_result": result}


def build_workflow() -> StateGraph:
    workflow = StateGraph(ResearchState)

    workflow.add_node("node_0", node_0_step)
    workflow.add_node("node_1", node_1_step)
    workflow.add_node("node_2", node_2_step)
    workflow.add_node("node_3", node_3_step)
    workflow.add_node("node_4", node_4_step)

    workflow.add_edge("node_0", "node_1")
    workflow.add_conditional_edges("node_1", decide_after_node1)
    workflow.add_edge("node_2", "node_3")
    workflow.add_edge("node_3", "node_4")
    workflow.add_edge("node_4", END)

    workflow.set_entry_point("node_0")

    return workflow


def build_workflow_direct_queries(queries: List[str], topic: str) -> StateGraph:
    workflow = StateGraph(ResearchState)

    workflow.add_node("node_1", node_1_step)
    workflow.add_node("node_2", node_2_step)
    workflow.add_node("node_3", node_3_step)
    workflow.add_node("node_4", node_4_step)

    workflow.add_conditional_edges("node_1", decide_after_node1)
    workflow.add_edge("node_2", "node_3")
    workflow.add_edge("node_3", "node_4")
    workflow.add_edge("node_4", END)

    workflow.set_entry_point("node_1")

    return workflow


def build_workflow_with_detector() -> StateGraph:
    workflow = StateGraph(ResearchState)

    workflow.add_node("node_0", node_0_step)
    workflow.add_node("node_1", node_1_step)
    workflow.add_node("node_2", node_2_step)
    workflow.add_node("node2_1", node2_1_step)
    workflow.add_node("node2_2", node2_2_step)
    workflow.add_node("node_3", node_3_step)
    workflow.add_node("node_4", node_4_step)

    workflow.add_edge("node_0", "node_1")
    workflow.add_conditional_edges("node_1", decide_after_node1)
    workflow.add_edge("node_2", "node2_1")
    workflow.add_edge("node2_1", "node2_2")
    workflow.add_edge("node2_2", "node_3")
    workflow.add_edge("node_3", "node_4")
    workflow.add_edge("node_4", END)

    workflow.set_entry_point("node_0")

    return workflow


def build_workflow_with_detector_direct_queries(queries: List[str], topic: str) -> StateGraph:
    workflow = StateGraph(ResearchState)

    workflow.add_node("node_1", node_1_step)
    workflow.add_node("node_2", node_2_step)
    workflow.add_node("node2_1", node2_1_step)
    workflow.add_node("node2_2", node2_2_step)
    workflow.add_node("node_3", node_3_step)
    workflow.add_node("node_4", node_4_step)

    workflow.add_conditional_edges("node_1", decide_after_node1)
    workflow.add_edge("node_2", "node2_1")
    workflow.add_edge("node2_1", "node2_2")
    workflow.add_edge("node2_2", "node_3")
    workflow.add_edge("node_3", "node_4")
    workflow.add_edge("node_4", END)

    workflow.set_entry_point("node_1")

    return workflow