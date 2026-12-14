import os
import socket
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import yaml

_config_cache: Optional[Dict[str, Any]] = None
_config_dir: str = os.path.dirname(os.path.abspath(__file__))
_config_path: str = os.path.join(_config_dir, "config.yaml")
_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
_applied_proxy: Optional[str] = None


def _proxy_reachable(proxy: str, timeout: float = 1.0) -> bool:
    parsed = urlparse(proxy)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port
    if not port:
        return False
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def apply_network_proxy(config: Optional[Dict[str, Any]] = None) -> str:
    """
    用 config.yaml 的 github.proxy 覆盖进程代理环境变量。
    Cursor 终端常注入已失效的 127.0.0.1:58364，requests 会优先走它而不是 Clash。
    """
    global _applied_proxy
    cfg = config if config is not None else _config_cache
    if cfg is None:
        return str((load_config().get("github") or {}).get("proxy") or "").strip()
    proxy = str((cfg.get("github") or {}).get("proxy") or "").strip()
    if not proxy:
        return ""
    for key in _PROXY_ENV_KEYS:
        os.environ[key] = proxy
    if proxy == _applied_proxy:
        return proxy
    _applied_proxy = proxy
    if _proxy_reachable(proxy):
        print(f"🌐 已改走 Clash 代理: {proxy}")
    else:
        print(
            f"⚠️ 已设置代理 {proxy}，但端口连不上。"
            "请确认 Clash Verge 已开且 mixed-port 是 7897"
        )
    return proxy


def get_requests_proxies() -> Optional[Dict[str, str]]:
    """给 requests 显式传入的 proxies，避免仍误用 Cursor 注入的环境变量。"""
    proxy = str(get_github_config().get("proxy") or "").strip()
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """用本地配置覆盖公开配置。字典逐层合并，其它值直接替换。"""
    merged = dict(base)
    for key, value in override.items():
        # 本地文件里的空字符串表示「没填」，不要盖掉 config.yaml 里的默认值。
        if value == "":
            continue
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = _deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def _load_yaml(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"配置文件必须是映射: {path}")
    return data


def load_config(config_path: str = None) -> Dict[str, Any]:
    """加载 config.yaml，若存在 config.local.yaml 则覆盖同名字段。"""
    global _config_cache
    if _config_cache is not None:
        return _config_cache

    path = config_path or _config_path
    if not os.path.exists(path):
        raise FileNotFoundError(f"配置文件不存在: {path}")

    _config_cache = _load_yaml(path)
    local_path = os.path.join(os.path.dirname(path), "config.local.yaml")
    if os.path.isfile(local_path):
        _config_cache = _deep_merge(_config_cache, _load_yaml(local_path))

    apply_network_proxy(_config_cache)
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


def _secret_from_env_or_config(env_name: str, config_value: Any) -> str:
    """环境变量优先。配置里的空值和变量名占位符不当成钥匙。"""
    env_value = os.environ.get(env_name, "").strip()
    if env_value:
        return env_value
    value = str(config_value or "").strip()
    if value in {"", env_name}:
        return ""
    return value


def get_llm_api_key() -> str:
    """优先 DEEPSEEK_API_KEY，其次 config.local.yaml，最后 config.yaml。"""
    return _secret_from_env_or_config("DEEPSEEK_API_KEY", get_llm_config().get("api_key", ""))


def get_github_token() -> str:
    """优先 GITHUB_TOKEN，其次 config.local.yaml，最后 config.yaml。"""
    return _secret_from_env_or_config("GITHUB_TOKEN", get_github_config().get("token", ""))


def get_node_config(node_name: str) -> Dict[str, Any]:
    """获取指定节点的配置"""
    return load_config().get("workflow", {}).get(node_name, {})


def get_default(key: str, fallback: Any = None) -> Any:
    """获取默认配置值"""
    return load_config().get("defaults", {}).get(key, fallback)


def get_extension(language: str) -> str:
    """根据语言获取文件扩展名"""
    return load_config().get("language_extensions", {}).get(language, f".{language.lower()}")


def get_language_stdlib_path_markers(language: str) -> list:
    """
    按语言取标准库路径标记（Node 7 定义站过滤用）。
    这是语言能力表，不是课题列表；换 topic 不必改。
    """
    table = load_config().get("language_stdlib_path_markers") or {}
    markers = table.get(language)
    if not isinstance(markers, list):
        return []
    return [str(x).strip() for x in markers if str(x).strip()]


def get_project_root() -> str:
    """仓库根目录。代码在其中的 Agentic_workflow。"""
    return os.path.dirname(_config_dir)


def get_results_dir() -> str:
    """当前课题的结果目录。换课题只改 config.yaml 的 defaults.results_dir。"""
    raw = str(get_default("results_dir", "") or "").strip()
    if not raw:
        return _config_dir
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    return os.path.normpath(os.path.join(get_project_root(), raw))


def get_base_dir() -> str:
    """节点产物目录，和当前课题的结果目录相同。"""
    return get_results_dir()


def get_prompts_dir() -> str:
    """优先用课题目录里的 prompts，没有则用引擎自带的那一份。"""
    topic_prompts = os.path.join(get_results_dir(), "prompts")
    if os.path.isdir(topic_prompts):
        return topic_prompts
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


def get_batch_thresholds() -> Dict[str, int]:
    """旧 Issue-only Map-Reduce 分批阈值；现行节点 5/6 未调用。"""
    node5_cfg = get_node_config("node_5")
    return node5_cfg.get("batch_thresholds", {"small": 100, "medium": 300, "large": 800, "huge": 20})