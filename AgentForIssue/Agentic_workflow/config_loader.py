import os
import yaml
from typing import Any, Dict, Optional

_config_cache: Optional[Dict[str, Any]] = None
_config_dir: str = os.path.dirname(os.path.abspath(__file__))
_config_path: str = os.path.join(_config_dir, "config.yaml")


def load_config(config_path: str = None) -> Dict[str, Any]:
    """加载配置文件，支持缓存"""
    global _config_cache
    if _config_cache is not None:
        return _config_cache

    path = config_path or _config_path
    if not os.path.exists(path):
        raise FileNotFoundError(f"配置文件不存在: {path}")

    with open(path, "r", encoding="utf-8") as f:
        _config_cache = yaml.safe_load(f)

    return _config_cache


def reload_config() -> Dict[str, Any]:
    """强制重新加载配置"""
    global _config_cache
    _config_cache = None
    return load_config()


def get_config() -> Dict[str, Any]:
    """获取当前配置"""
    return load_config()


def get_llm_config() -> Dict[str, Any]:
    """获取 LLM 配置"""
    return load_config().get("llm", {})


def get_github_config() -> Dict[str, Any]:
    """获取 GitHub 配置"""
    return load_config().get("github", {})


def get_node_config(node_name: str) -> Dict[str, Any]:
    """获取指定节点的配置"""
    return load_config().get("workflow", {}).get(node_name, {})


def get_default(key: str, fallback: Any = None) -> Any:
    """获取默认配置值"""
    return load_config().get("defaults", {}).get(key, fallback)


def get_extension(language: str) -> str:
    """根据语言获取文件扩展名"""
    return load_config().get("language_extensions", {}).get(language, f".{language.lower()}")


def get_tree_sitter_config(language: str) -> Optional[Dict[str, str]]:
    """根据语言获取 tree-sitter 配置"""
    return load_config().get("tree_sitter_languages", {}).get(language)


def get_base_dir() -> str:
    """获取项目根目录"""
    return _config_dir


def get_prompts_dir() -> str:
    """获取 prompts 目录"""
    return os.path.join(_config_dir, "prompts")


def get_env(key: str, default: str = "") -> str:
    """获取环境变量，优先从配置的 env key 读取"""
    config = load_config()
    env_key = config.get(key, {}).get("env") if isinstance(config.get(key), dict) else None
    if env_key:
        return os.environ.get(env_key, default).strip()
    return os.environ.get(key, default).strip()


# ============================================================
# 以下为新增的配置访问函数
# ============================================================

def get_node_llm_max_tokens(node_name: str, fallback: int = 16000) -> int:
    """获取指定节点的 LLM max_tokens 配置"""
    llm_cfg = get_llm_config()
    key_map = {
        "node2_1": "node2_1_max_tokens",
        "node2_3_analyze": "node2_3_analyze_max_tokens",
        "node2_3_optimize": "node2_3_optimize_max_tokens",
        "label": "label_max_tokens",
        "search": "search_max_tokens",
    }
    key = key_map.get(node_name)
    if key and key in llm_cfg:
        return llm_cfg[key]
    # 尝试从节点配置获取
    node_cfg = get_node_config(node_name)
    if "max_tokens" in node_cfg:
        return node_cfg["max_tokens"]
    return llm_cfg.get("max_tokens", fallback)


def get_node_sleep(node_name: str, fallback: float = 1.0) -> float:
    """获取指定节点的 sleep 配置"""
    node_cfg = get_node_config(node_name)
    if "sleep" in node_cfg:
        return node_cfg["sleep"]
    return fallback


def get_node_max_code_chars(node_name: str, fallback: int = 8000) -> int:
    """获取指定节点的 max_code_chars 配置"""
    node_cfg = get_node_config(node_name)
    if "max_code_chars" in node_cfg:
        return node_cfg["max_code_chars"]
    return fallback


def get_github_timeout(timeout_type: str = "request") -> int:
    """获取 GitHub API 超时配置"""
    github_cfg = get_github_config()
    key_map = {
        "request": "request_timeout",
        "pr": "pr_timeout",
    }
    return github_cfg.get(key_map.get(timeout_type, "request_timeout"), 15)


def get_http_timeout() -> int:
    """获取默认 HTTP 请求超时"""
    return get_default("http_timeout", 10)


def get_runtime_validation_timeout() -> int:
    """获取运行时验证超时"""
    node23_cfg = get_node_config("node_2_3")
    return node23_cfg.get("runtime_validation_timeout", get_default("runtime_validation_timeout", 30))


def get_batch_thresholds() -> Dict[str, int]:
    """获取 Map-Reduce 分批阈值"""
    node2_cfg = get_node_config("node_2")
    return node2_cfg.get("batch_thresholds", {"small": 100, "medium": 300, "large": 800, "huge": 20})


def get_regression_threshold() -> float:
    """获取回归阈值"""
    node23_cfg = get_node_config("node_2_3")
    return node23_cfg.get("regression_threshold", 0.01)


def is_rollback_enabled() -> bool:
    """是否启用回归保护回退"""
    node23_cfg = get_node_config("node_2_3")
    return node23_cfg.get("rollback_enabled", True)


def is_dashboard_enabled() -> bool:
    """是否启用进度仪表盘"""
    node23_cfg = get_node_config("node_2_3")
    return node23_cfg.get("dashboard_refresh", True)