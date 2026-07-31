import importlib
import os

import tree_sitter

from config_loader import get_tree_sitter_config


# 已加载的语言对象缓存
_language_cache = {}


def get_language(language: str):
    """
    根据语言名称获取 tree-sitter 语言对象。
    支持动态加载，未安装的语言包会返回 None。
    
    Args:
        language: 语言名称，如 "Java", "Python", "Go"
        
    Returns:
        tree-sitter 语言对象，或 None（未安装）
    """
    if language in _language_cache:
        return _language_cache[language]
    
    ts_config = get_tree_sitter_config(language)
    if not ts_config:
        return None
    
    module_name = ts_config.get("module")
    try:
        module = importlib.import_module(module_name)
        lang_obj = module.language()
        _language_cache[language] = lang_obj
        return lang_obj
    except ImportError:
        return None


def parse_file(file_path: str, language: str = "Java"):
    """
    使用 tree-sitter 解析源代码文件。
    支持多语言，未安装对应语言包时返回 None。
    
    Args:
        file_path: 源文件路径
        language: 编程语言
        
    Returns:
        (tree, content) 元组，失败返回 (None, "")
    """
    lang_obj = get_language(language)
    if lang_obj is None:
        return None, ""
    
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
        
        parser = tree_sitter.Parser()
        parser.set_language(lang_obj)
        tree = parser.parse(bytes(content, "utf-8"))
        return tree, content
    except Exception as e:
        print(f"   ⚠️ tree-sitter 解析失败 ({language}): {file_path}, 错误: {e}")
        return None, ""


# 向后兼容：Java 专用函数
def parse_java_file(file_path: str):
    """解析 Java 文件（向后兼容封装）"""
    return parse_file(file_path, language="Java")


def find_nodes_with_keyword(tree, content, keyword: str):
    """
    查找包含关键字的所有节点
    
    Args:
        tree: tree-sitter Tree 对象
        content: 文件内容
        keyword: 关键字
        
    Returns:
        节点列表
    """
    nodes = []
    
    def traverse(node):
        node_text = content[node.start_byte:node.end_byte].decode("utf-8") if isinstance(content, bytes) else content[node.start_byte:node.end_byte]
        if keyword in node_text:
            nodes.append({
                "type": node.type,
                "start_byte": node.start_byte,
                "end_byte": node.end_byte,
                "start_point": node.start_point,
                "end_point": node.end_point,
                "text": node_text[:500]
            })
        
        for child in node.children:
            traverse(child)
    
    traverse(tree.root_node)
    return nodes


# 语言相关的节点类型映射
# 不同语言的 AST 节点类型不同
LANGUAGE_NODE_TYPES = {
    "Java": {
        "method": "method_declaration",
        "field": "field_declaration",
        "class": "class_declaration",
        "function": "method_declaration",
    },
    "Python": {
        "method": "function_definition",
        "field": "assignment",
        "class": "class_definition",
        "function": "function_definition",
    },
    "JavaScript": {
        "method": "function_declaration",
        "field": "variable_declaration",
        "class": "class_declaration",
        "function": "function_declaration",
    },
    "TypeScript": {
        "method": "function_declaration",
        "field": "variable_declaration",
        "class": "class_declaration",
        "function": "function_declaration",
    },
    "Go": {
        "method": "method_declaration",
        "field": "var_declaration",
        "class": "type_declaration",
        "function": "function_declaration",
    },
    "Rust": {
        "method": "method_item",
        "field": "field_declaration",
        "class": "struct_item",
        "function": "function_item",
    },
    "Ruby": {
        "method": "method",
        "field": "instance_variable",
        "class": "class",
        "function": "method",
    },
    "PHP": {
        "method": "method_declaration",
        "field": "property_declaration",
        "class": "class_declaration",
        "function": "function_declaration",
    },
    "Swift": {
        "method": "function_declaration",
        "field": "property_declaration",
        "class": "class_declaration",
        "function": "function_declaration",
    },
    "Kotlin": {
        "method": "function_declaration",
        "field": "property_declaration",
        "class": "class_declaration",
        "function": "function_declaration",
    },
    "C": {
        "method": "function_definition",
        "field": "declaration",
        "class": "struct_item",
        "function": "function_definition",
    },
    "C++": {
        "method": "function_definition",
        "field": "declaration",
        "class": "class_specifier",
        "function": "function_definition",
    },
}


def get_node_type(language: str, kind: str) -> str:
    """获取指定语言的节点类型名称"""
    return LANGUAGE_NODE_TYPES.get(language, {}).get(kind, kind)


def get_parent_method(node, content, language: str = "Java"):
    """
    获取节点所在的方法/函数定义
    
    Args:
        node: tree-sitter Node 对象
        content: 文件内容
        language: 编程语言
        
    Returns:
        方法定义的文本
    """
    method_type = get_node_type(language, "method")
    current = node
    while current is not None:
        if current.type == method_type:
            return content[current.start_byte:current.end_byte].decode("utf-8") if isinstance(content, bytes) else content[current.start_byte:current.end_byte]
        current = current.parent
    return ""


def extract_method_with_keyword(file_path: str, keyword: str, language: str = "Java"):
    """
    提取包含关键字的完整方法体
    
    Args:
        file_path: 源文件路径
        keyword: 关键字
        language: 编程语言
        
    Returns:
        方法体文本列表
    """
    tree, content = parse_file(file_path, language)
    if tree is None:
        return []
    
    nodes = find_nodes_with_keyword(tree, content, keyword)
    
    methods = []
    seen = set()
    
    for node in nodes:
        node_start = node["start_byte"]
        if node_start in seen:
            continue
        
        current_node = tree.root_node.named_descendant_for_byte_range(node_start, node_start + 1)
        method_text = get_parent_method(current_node, content, language)
        
        if method_text:
            seen.add(node_start)
            methods.append(method_text)
    
    return methods


def extract_target_context(file_path: str, target_classes: list = None, target_methods: list = None, language: str = "Java"):
    """
    提取包含目标类和方法的完整上下文
    
    Args:
        file_path: 源文件路径
        target_classes: 目标类名列表
        target_methods: 目标方法名列表
        language: 编程语言
        
    Returns:
        上下文信息字典
    """
    tree, content = parse_file(file_path, language)
    if tree is None:
        return {"fields": [], "methods": []}
    
    target_classes = target_classes or []
    target_methods = target_methods or []
    
    field_type = get_node_type(language, "field")
    method_type = get_node_type(language, "method")
    
    fields = []
    methods = []
    
    def traverse(node):
        node_text = content[node.start_byte:node.end_byte].decode("utf-8") if isinstance(content, bytes) else content[node.start_byte:node.end_byte]
        
        if node.type == field_type:
            for cls in target_classes:
                if cls in node_text:
                    fields.append({
                        "type": field_type,
                        "text": node_text,
                        "line": node.start_point[0] + 1
                    })
                    break
        
        if node.type == method_type:
            has_target_class = False
            has_target_method = False
            found_methods = set()
            
            def check_method(child):
                nonlocal has_target_class, has_target_method
                child_text = content[child.start_byte:child.end_byte].decode("utf-8") if isinstance(content, bytes) else content[child.start_byte:child.end_byte]
                
                for cls in target_classes:
                    if cls in child_text:
                        has_target_class = True
                        break
                
                for method in target_methods:
                    if method in child_text:
                        has_target_method = True
                        found_methods.add(method)
                
                for grandchild in child.children:
                    check_method(grandchild)
            
            check_method(node)
            
            if has_target_class or has_target_method:
                methods.append({
                    "type": method_type,
                    "text": node_text,
                    "line": node.start_point[0] + 1,
                    "has_target_class": has_target_class,
                    "has_target_methods": list(found_methods)
                })
        
        for child in node.children:
            traverse(child)
    
    traverse(tree.root_node)
    
    return {"fields": fields, "methods": methods}


def extract_threadlocal_context(file_path: str):
    """提取 ThreadLocal 上下文（向后兼容封装）"""
    result = extract_target_context(
        file_path,
        target_classes=["ThreadLocal", "java.lang.ThreadLocal"],
        target_methods=["set", "get", "remove", "withInitial"],
        language="Java"
    )
    
    for method in result["methods"]:
        method["has_set"] = "set" in method.get("has_target_methods", [])
        method["has_get"] = "get" in method.get("has_target_methods", [])
        method["has_remove"] = "remove" in method.get("has_target_methods", [])
        method["has_threadlocal"] = method.get("has_target_class", False)
    
    return result


def extract_class_context(file_path: str, language: str = "Java"):
    """
    提取类的完整上下文
    
    Args:
        file_path: 源文件路径
        language: 编程语言
        
    Returns:
        类上下文信息
    """
    tree, content = parse_file(file_path, language)
    if tree is None:
        return {}
    
    class_type = get_node_type(language, "class")
    classes = []
    
    def traverse(node):
        node_text = content[node.start_byte:node.end_byte].decode("utf-8") if isinstance(content, bytes) else content[node.start_byte:node.end_byte]
        
        if node.type == class_type:
            classes.append({
                "type": class_type,
                "text": node_text[:2000],
                "line": node.start_point[0] + 1
            })
        
        for child in node.children:
            traverse(child)
    
    traverse(tree.root_node)
    
    return {"classes": classes}


def get_target_usage_summary(file_path: str, target_classes: list = None, target_methods: list = None, language: str = "Java"):
    """
    获取目标类和方法的使用摘要
    
    Args:
        file_path: 源文件路径
        target_classes: 目标类名列表
        target_methods: 目标方法名列表
        language: 编程语言
        
    Returns:
        使用摘要
    """
    tree, content = parse_file(file_path, language)
    if tree is None:
        return {"has_target": False, "fields": [], "methods": []}
    
    target_classes = target_classes or []
    target_methods = target_methods or []
    
    field_type = get_node_type(language, "field")
    method_type = get_node_type(language, "method")
    
    has_target = False
    target_fields = []
    methods_by_method = {m: [] for m in target_methods}
    
    def traverse(node):
        nonlocal has_target
        node_text = content[node.start_byte:node.end_byte].decode("utf-8") if isinstance(content, bytes) else content[node.start_byte:node.end_byte]
        
        for cls in target_classes:
            if cls in node_text:
                has_target = True
                break
        
        if node.type == field_type:
            for cls in target_classes:
                if cls in node_text:
                    target_fields.append({
                        "line": node.start_point[0] + 1,
                        "text": node_text
                    })
                    break
        
        if node.type == method_type:
            method_line = node.start_point[0] + 1
            for method in target_methods:
                if f".{method}(" in node_text or f" {method}(" in node_text:
                    methods_by_method[method].append({"line": method_line, "text": node_text[:500]})
        
        for child in node.children:
            traverse(child)
    
    traverse(tree.root_node)
    
    result = {"has_target": has_target, "fields": target_fields}
    for method, method_list in methods_by_method.items():
        result[f"methods_with_{method}"] = method_list
    
    return result


def get_threadlocal_usage_summary(file_path: str):
    """获取 ThreadLocal 使用摘要（向后兼容封装）"""
    return get_target_usage_summary(
        file_path,
        target_classes=["ThreadLocal", "java.lang.ThreadLocal"],
        target_methods=["set", "get", "remove", "withInitial"],
        language="Java"
    )


def is_tree_sitter_available(language: str = "Java") -> bool:
    """检查指定语言的 tree-sitter 是否可用"""
    return get_language(language) is not None