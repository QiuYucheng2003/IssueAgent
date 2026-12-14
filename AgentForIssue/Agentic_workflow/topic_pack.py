"""换课题时生成一份课题材料。提示词骨架不动，只填这份文件。"""

from __future__ import annotations

import json
import os
from typing import Any

from openai import OpenAI

try:
    from config_loader import (
        get_base_dir,
        get_llm_api_key,
        get_llm_config,
        get_node_llm_max_tokens,
    )
except ImportError:
    from Agentic_workflow.config_loader import (
        get_base_dir,
        get_llm_api_key,
        get_llm_config,
        get_node_llm_max_tokens,
    )

PACK_NAME = "topic_pack.json"
FEWSHOT_KEYS = (
    "topic",
    "language",
    "consequence_patterns",
    "misuse_signal_examples",
    "self_check_narrative",
    "mention_noise_terms",
    "no_deprecation_example",
    "no_spurious_example",
    "no_omnibus_example",
    "no_correct_adoption_example",
)
SEARCH_KEYS = (
    "query_required_terms",
    "false_friend_terms",
    "real_api_evidence",
    "definition_basenames",
)


def pack_path() -> str:
    return os.path.join(get_base_dir(), PACK_NAME)


def _engine_prompt() -> str:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts", "topic_pack_prompt.txt")
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _strip_json(text: str) -> str:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1]
        if raw.endswith("```"):
            raw = raw[: raw.rfind("```")]
    return raw.strip()


def _string_list(value: Any, allow_empty: bool) -> list[str] | None:
    if not isinstance(value, list):
        return None
    items = [str(item).strip() for item in value if str(item).strip()]
    if not items and not allow_empty:
        return None
    return items


def _validate(pack: Any, topic: str, language: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(pack, dict):
        return ["不是 JSON 对象"]
    if pack.get("topic") != topic:
        errors.append("topic 对不上")
    if pack.get("language") != language:
        errors.append("language 对不上")
    fewshot = pack.get("fewshot")
    if not isinstance(fewshot, dict):
        errors.append("fewshot 不是对象")
    else:
        for key in FEWSHOT_KEYS:
            if not str(fewshot.get(key) or "").strip():
                errors.append(f"fewshot 缺少 {key}")
        if str(fewshot.get("topic") or "").strip() != topic:
            errors.append("fewshot.topic 对不上")
        if str(fewshot.get("language") or "").strip() != language:
            errors.append("fewshot.language 对不上")
    search = pack.get("search_example")
    if not isinstance(search, dict):
        errors.append("search_example 不是对象")
    else:
        for key in SEARCH_KEYS:
            allow_empty = key == "false_friend_terms"
            if _string_list(search.get(key), allow_empty) is None:
                errors.append(f"search_example.{key} 不是字符串数组")
    if _string_list(pack.get("audit_keep"), False) is None:
        errors.append("audit_keep 是空的")
    if _string_list(pack.get("audit_drop"), False) is None:
        errors.append("audit_drop 是空的")
    if not str(pack.get("extract_reason") or "").strip():
        errors.append("extract_reason 是空的")
    return errors


def _normalize(pack: dict[str, Any]) -> dict[str, Any]:
    search = pack.get("search_example") or {}
    return {
        "topic": str(pack.get("topic") or "").strip(),
        "language": str(pack.get("language") or "").strip(),
        "fewshot": {key: str((pack.get("fewshot") or {}).get(key) or "").strip() for key in FEWSHOT_KEYS},
        "search_example": {
            key: _string_list(search.get(key), key == "false_friend_terms") or []
            for key in SEARCH_KEYS
        },
        "audit_keep": _string_list(pack.get("audit_keep"), False) or [],
        "audit_drop": _string_list(pack.get("audit_drop"), False) or [],
        "extract_reason": str(pack.get("extract_reason") or "").strip(),
    }


def load_topic_pack(topic: str, language: str) -> dict[str, Any] | None:
    path = pack_path()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            pack = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None
    if _validate(pack, topic, language):
        return None
    return _normalize(pack)


def prompt_fields(pack: dict[str, Any]) -> dict[str, str]:
    keep = "\n".join(f"- {item}" for item in pack.get("audit_keep") or [])
    drop = "\n".join(f"- {item}" for item in pack.get("audit_drop") or [])
    return {
        "fewshot_json": json.dumps(pack.get("fewshot") or {}, ensure_ascii=False, indent=2),
        "search_example": json.dumps(pack.get("search_example") or {}, ensure_ascii=False, indent=2),
        "audit_keep": keep,
        "audit_drop": drop,
        "audit_note": "可以保留的情况：\n" + keep + "\n不要只因为下面这些情况就判成误用：\n" + drop,
        "extract_reason": str(pack.get("extract_reason") or "").strip(),
    }


def _generate(topic: str, language: str) -> dict[str, Any]:
    api_key = get_llm_api_key()
    if not api_key:
        raise RuntimeError("缺少 config.yaml 配置: llm.api_key")
    llm = get_llm_config()
    client = OpenAI(api_key=api_key, base_url=llm.get("base_url"))
    prompt = _engine_prompt().format(topic=topic, language=language)
    response = client.chat.completions.create(
        model=llm.get("model", "deepseek-v4-flash"),
        messages=[
            {"role": "system", "content": "只输出 JSON 对象，不要解释。"},
            {"role": "user", "content": prompt},
        ],
        temperature=0,
        max_tokens=get_node_llm_max_tokens("node_1", 4000),
    )
    raw = _strip_json(response.choices[0].message.content or "")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"课题材料不是 JSON：{raw[:180]}") from exc
    errors = _validate(parsed, topic, language)
    if errors:
        raise RuntimeError("课题材料缺字段：\n  - " + "\n  - ".join(errors))
    return _normalize(parsed)


def _print_pack(path: str, pack: dict[str, Any]) -> None:
    search = pack.get("search_example") or {}
    print(f"💾 课题材料 -> {path}")
    print("   搜索锚点: " + ", ".join(search.get("query_required_terms") or []))
    print("   可以保留: " + "；".join(pack.get("audit_keep") or []))
    print("   不要误报: " + "；".join(pack.get("audit_drop") or []))


def ensure_topic_pack(topic: str, language: str) -> dict[str, Any]:
    """课题目录里已有且课题名对得上就复用，否则问一次模型。"""
    topic = str(topic or "").strip()
    language = str(language or "").strip()
    if not topic or not language:
        raise RuntimeError("生成课题材料需要 topic 和 language")
    cached = load_topic_pack(topic, language)
    if cached is not None:
        print(f"✅ 已有课题材料，跳过生成 -> {pack_path()}")
        return cached
    print(f"🤖 正在按课题生成材料：{topic}")
    pack = _generate(topic, language)
    path = pack_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(pack, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    _print_pack(path, pack)
    return pack
