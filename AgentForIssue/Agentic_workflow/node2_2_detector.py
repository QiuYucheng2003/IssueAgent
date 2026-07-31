import os
import sys
import re
import json

# ------------------------------------------------------------------------------
# 漏洞规则定义（硬编码，但检测逻辑基于规则字段动态适配）
# ------------------------------------------------------------------------------
RULES = [
    {
        "misuse_pattern_name": "ThreadLocal_Not_Cleaned_In_Finally",
        "description": "在请求或任务的生命周期内设置了ThreadLocal值，但在出口处（如finally块）没有进行清理，导致线程池复用线程时发生上下文污染或内存泄漏。",
        "target_frameworks_or_classes": [
            "java.lang.ThreadLocal",
            "javax.servlet.Filter",
            "org.springframework.web.servlet.HandlerInterceptor",
            "org.apache.storm.utils.JCQueue",
            "org.mybatis.logging.ErrorContext"
        ],
        "vulnerable_methods": [
            "ThreadLocal.set()",
            "ThreadLocal.withInitial()"
        ],
        "sink_functions": [
            "ThreadLocal.get()",
            "ThreadLocalMap.getEntry()"
        ],
        "detection_strategy": "在静态分析中，追踪ThreadLocal.set()的调用点。检查其所在方法或调用链中，是否在所有的出口路径（正常返回、异常抛出）上都调用了ThreadLocal.remove()。特别关注try-catch-finally结构，如果remove()不在finally块中，则标记为潜在缺陷。"
    },
    {
        "misuse_pattern_name": "Mutable_NonThreadSafe_Object_In_ThreadLocal",
        "description": "将可变的、非线程安全的对象（如Kryo、Calendar、StringBuilder）存储在ThreadLocal中，并允许多个线程或同一线程上的嵌套调用并发修改其内部状态，导致数据竞争或状态损坏。",
        "target_frameworks_or_classes": [
            "com.esotericsoftware.kryo.Kryo",
            "java.util.Calendar",
            "java.lang.StringBuilder",
            "org.apache.struts2.json.StrutsJSONWriter",
            "org.apache.struts2.json.StrutsJSONReader"
        ],
        "vulnerable_methods": [
            "Kryo.writeClassAndObject()",
            "Kryo.readClassAndObject()",
            "Calendar.setTime()",
            "Calendar.setTimeInMillis()",
            "StringBuilder.append()",
            "StrutsJSONWriter.write()",
            "StrutsJSONReader.read()"
        ],
        "sink_functions": [
            "Kryo.readClassAndObject()",
            "Calendar.getTime()",
            "StringBuilder.toString()",
            "StrutsJSONWriter.write()",
            "StrutsJSONReader.read()"
        ],
        "detection_strategy": "识别所有被声明为static final ThreadLocal的字段。检查其泛型类型参数。如果该类型是可变（mutable）的，并且其关键方法（如读写状态的方法）不是同步的（synchronized），则标记为潜在缺陷。进一步分析这些方法是否可能在多线程环境下被并发调用。"
    },
    {
        "misuse_pattern_name": "Self_Referential_ThreadLocal_Leak",
        "description": "一个对象（A）在其内部定义了一个ThreadLocal字段（tl）。tl的值对象（B）又持有对对象A的强引用。这形成了一个强引用循环，阻止了ThreadLocalMap的正常弱引用清理机制，导致对象A在持有它的线程存活期间无法被垃圾回收。",
        "target_frameworks_or_classes": [
            "org.apache.storm.utils.JCQueue",
            "任何在实例字段中定义ThreadLocal，且其值对象持有外部类引用的类"
        ],
        "vulnerable_methods": [
            "ThreadLocal.set()",
            "ThreadLocal.withInitial()"
        ],
        "sink_functions": [
            "ThreadLocalMap.getEntry()",
            "ThreadLocalMap.set()"
        ],
        "detection_strategy": "进行指针分析（Pointer Analysis）。查找所有作为实例字段（非静态字段）的ThreadLocal变量。对于每个这样的ThreadLocal，分析其set()方法调用时传入的值对象。检查该值对象的类是否包含指向外部类（即定义该ThreadLocal字段的类）的强引用字段。如果存在这样的引用路径，则标记为高风险的循环引用泄漏模式。"
    },
    {
        "misuse_pattern_name": "ThreadLocal_With_Lambda_ClassLoader_Leak",
        "description": "使用ThreadLocal.withInitial(Supplier)并传入Lambda表达式。Lambda生成的匿名内部类会捕获创建它的ClassLoader。如果该ThreadLocal是static final的，且其值在应用生命周期内从未被清理，那么Lambda引用的ClassLoader将被永久固定，导致整个应用（或Webapp）的类加载器无法被GC，引发Metaspace OOM。",
        "target_frameworks_or_classes": [
            "java.lang.ThreadLocal",
            "java.lang.ClassLoader",
            "org.apache.parquet.io.api.Binary"
        ],
        "vulnerable_methods": [
            "ThreadLocal.withInitial()"
        ],
        "sink_functions": [
            "ThreadLocal.get()",
            "ThreadLocalMap.getEntry()"
        ],
        "detection_strategy": "在AST或字节码层面，识别所有对ThreadLocal.withInitial()的调用。检查传入的参数是否为Lambda表达式或方法引用。如果是，进一步分析该ThreadLocal是否为static final字段，以及其值是否在应用的正常关闭流程中被清理（如通过remove()）。如果未清理，则标记为ClassLoader泄漏风险。"
    },
    {
        "misuse_pattern_name": "ThreadLocal_Context_Not_Propagated_To_Async",
        "description": "在同步请求线程中设置了上下文（如TenantContext、SecurityContext），但该上下文存储在ThreadLocal中。当任务被提交到异步线程池或调度器执行时，工作线程无法访问原始请求线程的ThreadLocal值，导致上下文丢失。",
        "target_frameworks_or_classes": [
            "java.util.concurrent.ExecutorService",
            "java.util.concurrent.ScheduledExecutorService",
            "org.springframework.scheduling.annotation.Async",
            "org.springframework.context.event.EventListener",
            "java.util.concurrent.CompletableFuture"
        ],
        "vulnerable_methods": [
            "ExecutorService.submit()",
            "ExecutorService.execute()",
            "ScheduledExecutorService.schedule()",
            "CompletableFuture.supplyAsync()",
            "CompletableFuture.runAsync()"
        ],
        "sink_functions": [
            "ThreadLocal.get()"
        ],
        "detection_strategy": "识别所有实现了Runnable或Callable的任务提交点（如ExecutorService.submit）。追踪提交线程的ThreadLocal.set()调用。检查提交的Runnable/Callable对象是否在构造时捕获了ThreadLocal的值，或者是否有TaskDecorator来传播上下文。如果两者都没有，则标记为上下文丢失缺陷。"
    }
]

# ------------------------------------------------------------------------------
# 通用工具函数
# ------------------------------------------------------------------------------
def remove_comments(text):
    """移除Java风格的单行注释和多行注释（简单处理，不保证完全正确）"""
    # 移除多行注释（尽可能匹配）
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.DOTALL)
    # 移除单行注释
    lines = []
    for line in text.splitlines(keepends=True):
        # 保留字符串内的//？简单忽略
        line = re.sub(r'(?<!:)"[^"]*"', '', line)  # 简单移除字符串内容以减少误判
        # 移除注释
        comment_pos = line.find('//')
        if comment_pos != -1:
            # 需要检查是否在字符串中，由于我们已经移除了字符串，所以直接切除
            line = line[:comment_pos] + '\n'
        lines.append(line)
    return ''.join(lines)

def read_file_content(filepath):
    with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
        content = f.read()
    return content

def get_simple_class_names(full_names):
    """从全限定名列表中提取简短类名"""
    simple = set()
    for name in full_names:
        # 只保留点号后的最后一部分
        simple.add(name.split('.')[-1])
    return simple

def extract_generic_type(text):
    """从泛型声明中提取参数类型，如 ThreadLocal<Kryo> -> Kryo"""
    match = re.search(r'<([^>]+)>', text)
    if match:
        return match.group(1).strip()
    return None

# ------------------------------------------------------------------------------
# Step 1: 解析关键变量（含去重）
# ------------------------------------------------------------------------------
def find_target_variables(lines, target_classes, target_frameworks):
    """
    查找所有声明为 target_classes 或 target_frameworks 类型的变量（包括字段、局部变量）
    返回: [{name, type, line, modifiers: set}]
    去重：使用 (name, line) 作为键
    """
    # 合并 target_frameworks_or_classes 中的所有类
    all_classes = set(target_classes) | set(target_frameworks)
    simple_names = get_simple_class_names(all_classes)

    variables = []
    seen_vars = set()

    # 匹配变量声明的正则（考虑注释已移除）
    # 简化：匹配 修饰符? 类型 变量名 [= ...]; 且类型可能是全限定名或简单名
    # 修饰符：public, protected, private, static, final, volatile 等
    modifier_pattern = r'(?:(?:public|protected|private|static|final|volatile|synchronized|transient)\s+)*'
    type_pattern = r'([\w.]+(?:<[^>]+>)?)\s+'  # 类型可能带泛型，如 ThreadLocal<Kryo>
    var_name_pattern = r'(\w+)'
    # 完整模式：可能以等号初始化
    decl_regex = re.compile(
        modifier_pattern + type_pattern + var_name_pattern + r'\s*(?:=|;)',
        re.IGNORECASE
    )

    for lineno, line in enumerate(lines, start=1):
        # 跳过空行、注释行（已移除注释，但可能残留空行）
        if not line.strip():
            continue
        # 跳过 import 语句
        if line.strip().startswith('import '):
            continue

        for match in decl_regex.finditer(line):
            type_full = match.group(1).strip()
            var_name = match.group(2).strip()
            # 提取简单类型名（去除泛型部分再取最后一段）
            type_simple = type_full.split('<')[0].split('.')[-1]

            # 检查是否为目标类型
            if type_simple in simple_names or type_full in all_classes:
                # 提取修饰符
                before_type = line[:match.start(1)].strip()
                # 简单分割修饰符
                mods = set(re.findall(r'\b(static|final|public|private|protected)\b', before_type))
                # 去重键
                key = (var_name, lineno)
                if key not in seen_vars:
                    seen_vars.add(key)
                    variables.append({
                        'name': var_name,
                        'type': type_full,  # 记录原始声明类型（可能带泛型）
                        'type_simple': type_simple,
                        'line': lineno,
                        'modifiers': mods,
                        'line_content': line.strip()
                    })
    return variables

# ------------------------------------------------------------------------------
# Step 2: 分析方法调用（支持变量调用和类静态调用）
# ------------------------------------------------------------------------------
def find_method_calls(lines, identifier, method_names):
    """
    查找 identifier.method(...) 或 ClassName.method(...) 的调用。
    identifier: 变量名或类名
    method_names: 列表，如 ["set", "get", "withInitial"]，不含括号
    返回: [{object_name, method, line, full_call}]
    """
    calls = []
    # 转义标识符中的点号
    escaped = re.escape(identifier)
    # 匹配模式: identifier.methodName(...)
    # 忽略大小写？
    for mname in method_names:
        pattern = re.compile(r'(?<![.\w])' + escaped + r'\.' + re.escape(mname) + r'\s*\(', re.IGNORECASE)
        for lineno, line in enumerate(lines, start=1):
            for match in pattern.finditer(line):
                # 获取完整调用字符串（直到匹配的括号结束）
                start_pos = match.start()
                # 简单提取到分号或行尾，或匹配括号
                # 这里只记录行号和调用方法
                calls.append({
                    'object_name': identifier,
                    'method': mname,
                    'line': lineno,
                    'line_content': line.strip()
                })
    return calls

# ------------------------------------------------------------------------------
# 特定模式检测函数
# ------------------------------------------------------------------------------
def check_ThreadLocal_Not_Cleaned_In_Finally(file_path, lines, rule):
    """检查 finally 中是否缺少 remove()"""
    # 提取相关类：ThreadLocal (但规则中还包含了其他类，但我们主要关注ThreadLocal)
    target_classes = rule['target_frameworks_or_classes']
    # 查找所有 ThreadLocal 变量
    tl_vars = find_target_variables(lines, target_classes, [])
    results = []

    for var in tl_vars:
        # 查找 set() 调用
        set_calls = find_method_calls(lines, var['name'], ['set'])
        remove_calls = find_method_calls(lines, var['name'], ['remove'])

        # 简单启发：如果存在 set() 调用，则需检查其所在的代码块是否有 finally 中的 remove()
        # 由于无法精确解析块结构，我们采用宽松策略：
        # - 在同一方法内，如果在 set() 之后存在 try-catch-finally 结构，且 finally 块中有 remove()，则认为安全。
        # - 否则，标记。
        # 具体实现：扫描每个 set() 调用所在的方法（通过大括号粗略定位），判断是否所有路径调用了 remove()
        # 这里极度简化：如果整个文件中，对于该变量，有 set() 调用但找不到 remove() 调用，直接告警。
        # 或者至少有一次 set() 没有对应的 finally remove，则告警。
        # 由于复杂度，仅基于整个文件内 set() 存在而 remove() 不存在的情况告警（显然不准确，但作为示例）。
        # 更合理：追踪 set() 所在方法的 return 和异常路径，但时间有限。
        if set_calls and not remove_calls:
            # 给出第一次 set 的位置
            for sc in set_calls:
                results.append({
                    'pattern_name': rule['misuse_pattern_name'],
                    'file_path': file_path,
                    'line': sc['line'],
                    'message': f"ThreadLocal variable '{var['name']}' uses .set() but no .remove() call found (possibly missing in finally block).",
                    'severity': 'HIGH'
                })
                break  # 每个变量只报一次
    return results

def check_Mutable_NonThreadSafe_Object_In_ThreadLocal(file_path, lines, rule):
    """检查 static final ThreadLocal 中是否存储了可变、非线程安全对象"""
    # 目标可变类来自 target_frameworks_or_classes，但需要提取那些可变类型（除 ThreadLocal 外）
    # 从 rule 的 target_frameworks_or_classes 中筛选出非 ThreadLocal 的类作为可变类型
    mutable_classes = [c for c in rule['target_frameworks_or_classes'] if 'ThreadLocal' not in c]
    if not mutable_classes:
        return []
    target_tl_classes = ['java.lang.ThreadLocal', 'ThreadLocal']

    # 查找所有 ThreadLocal 变量（特别是 static final 的）
    tl_vars = find_target_variables(lines, target_tl_classes, [])
    results = []

    for var in tl_vars:
        mods = var['modifiers']
        if 'static' in mods and 'final' in mods:
            # 检查泛型参数
            generic = extract_generic_type(var['type'])
            if not generic:
                continue
            # 检查 generic 是否属于可变类列表
            generic_simple = generic.split('.')[-1]  # 简单名
            mutable_simple = get_simple_class_names(mutable_classes)
            if generic_simple in mutable_simple or generic in mutable_classes:
                # 标记
                results.append({
                    'pattern_name': rule['misuse_pattern_name'],
                    'file_path': file_path,
                    'line': var['line'],
                    'message': f"Static final ThreadLocal '<{generic}>' stores mutable non-thread-safe object.",
                    'severity': 'MEDIUM'
                })
    return results

def check_Self_Referential_ThreadLocal_Leak(file_path, lines, rule):
    """检查实例字段的 ThreadLocal 并尝试发现自引用"""
    target_tl_classes = ['java.lang.ThreadLocal', 'ThreadLocal']
    tl_vars = find_target_variables(lines, target_tl_classes, [])
    results = []
    # 查找类名（文件顶层类，假定文件名与类名相关）
    class_name = os.path.splitext(os.path.basename(file_path))[0]  # 可能不准确
    for var in tl_vars:
        mods = var['modifiers']
        # 实例字段：没有 static 修饰符
        if 'static' not in mods:
            # 查找该变量的 set() 调用，看参数中是否引用了 this 或当前类实例
            set_calls = find_method_calls(lines, var['name'], ['set'])
            for sc in set_calls:
                line = sc['line_content']
                # 检测参数中是否有 this（直接或通过方法返回）
                # 简化正则：set(\s*this\s*[,;)] 或包含 this 的表达式
                if re.search(r'\.\s*set\s*\(\s*this\s*[,)]', line) or re.search(r'\.\s*set\s*\(.*\bthis\b.*\)', line):
                    results.append({
                        'pattern_name': rule['misuse_pattern_name'],
                        'file_path': file_path,
                        'line': sc['line'],
                        'message': f"Instance ThreadLocal field '{var['name']}' set with reference to 'this', potential reference cycle leak.",
                        'severity': 'HIGH'
                    })
    return results

def check_ThreadLocal_With_Lambda_ClassLoader_Leak(file_path, lines, rule):
    """检查 static final ThreadLocal.withInitial(lambda) 且未清理"""
    target_tl_classes = ['java.lang.ThreadLocal', 'ThreadLocal']
    # 查找所有 ThreadLocal 变量
    tl_vars = find_target_variables(lines, target_tl_classes, [])
    results = []
    for var in tl_vars:
        mods = var['modifiers']
        if 'static' in mods and 'final' in mods:
            # 查找 withInitial 调用
            with_init_calls = find_method_calls(lines, var['name'], ['withInitial'])
            # 或者可能直接类名调用 ThreadLocal.withInitial(...) 用于初始化
            with_init_calls += find_method_calls(lines, 'ThreadLocal', ['withInitial'])
            # 对于每个 withInitial 调用，检查是否传入了 lambda（简单检测 ->）
            for wc in with_init_calls:
                line = wc['line_content']
                if '->' in line or '::' in line:  # 方法引用也可能
                    # 检查是否有全局 remove() 调用（任意位置）？若无则标为风险
                    remove_calls = find_method_calls(lines, var['name'], ['remove'])
                    if not remove_calls:
                        results.append({
                            'pattern_name': rule['misuse_pattern_name'],
                            'file_path': file_path,
                            'line': wc['line'],
                            'message': f"Static final ThreadLocal uses withInitial with lambda/method reference, and no remove() found, risking ClassLoader leak.",
                            'severity': 'HIGH'
                        })
    return results

def check_ThreadLocal_Context_Not_Propagated_To_Async(file_path, lines, rule):
    """检查异步提交时 ThreadLocal 上下文未传播"""
    target_exec_classes = rule['target_frameworks_or_classes']
    # 找到 ExecutorService 等类型的变量
    exec_vars = find_target_variables(lines, target_exec_classes, [])
    # 也需要查找 CompletableFuture 的静态方法，直接类名调用
    # 合并变量名和类名
    identifiers = set()
    identifiers.update([v['name'] for v in exec_vars])
    # 添加可能的类名短名
    identifiers.update([c.split('.')[-1] for c in target_exec_classes if c])

    results = []
    # 关注 vulnerable_methods 如 submit, execute, schedule, supplyAsync, runAsync
    vuln_methods = list(set([m.split('.')[-1].split('(')[0] for m in rule['vulnerable_methods']]))
    for ident in identifiers:
        calls = find_method_calls(lines, ident, vuln_methods)
        for call in calls:
            # 检查调用参数中是否包含 lambda 或匿名类，并且这些任务体是否捕获了 ThreadLocal 值
            # 简化：如果提交的参数是一个 lambda 或匿名 Runnable，而 lambda 中使用了 ThreadLocal.get()，说明传播了。
            # 如果提交的 Runnable 中没有直接引用 ThreadLocal，可能缺失上下文。
            # 这里我们简单标记所有 submit 调用，提示可能需要检查
            results.append({
                'pattern_name': rule['misuse_pattern_name'],
                'file_path': file_path,
                'line': call['line'],
                'message': f"Async execution '{ident}.{call['method']}' may not propagate ThreadLocal context, review Runnable/Callable.",
                'severity': 'MEDIUM'
            })
    return results

# ------------------------------------------------------------------------------
# 映射模式名到检测函数
# ------------------------------------------------------------------------------
DETECTOR_MAP = {
    "ThreadLocal_Not_Cleaned_In_Finally": check_ThreadLocal_Not_Cleaned_In_Finally,
    "Mutable_NonThreadSafe_Object_In_ThreadLocal": check_Mutable_NonThreadSafe_Object_In_ThreadLocal,
    "Self_Referential_ThreadLocal_Leak": check_Self_Referential_ThreadLocal_Leak,
    "ThreadLocal_With_Lambda_ClassLoader_Leak": check_ThreadLocal_With_Lambda_ClassLoader_Leak,
    "ThreadLocal_Context_Not_Propagated_To_Async": check_ThreadLocal_Context_Not_Propagated_To_Async,
}

# ------------------------------------------------------------------------------
# 文件级别检测（含结果去重）
# ------------------------------------------------------------------------------
def detect_file(file_path, rules):
    """对单个文件执行所有规则检测，返回结果列表（去重后）"""
    try:
        raw_content = read_file_content(file_path)
    except Exception as e:
        print(f"Error reading {file_path}: {e}", file=sys.stderr)
        return []

    clean_content = remove_comments(raw_content)
    lines = clean_content.splitlines(keepends=True)  # 保留换行符以便定位
    # 也可以保留不带换行的版本，但需要行号
    lines_plain = [line.rstrip('\n') for line in lines]

    all_results = []
    for rule in rules:
        pname = rule['misuse_pattern_name']
        detector = DETECTOR_MAP.get(pname)
        if not detector:
            continue  # 无对应检测器则跳过
        results = detector(file_path, lines_plain, rule)
        all_results.extend(results)

    # 文件内结果去重
    seen = set()
    unique_results = []
    for r in all_results:
        key = (r['pattern_name'], r['file_path'], r['line'])
        if key not in seen:
            seen.add(key)
            unique_results.append(r)
    return unique_results

# ------------------------------------------------------------------------------
# 主函数
# ------------------------------------------------------------------------------
def main():
    if len(sys.argv) < 2:
        print("Usage: python detector.py <file_or_directory>", file=sys.stderr)
        sys.exit(1)

    target_path = sys.argv[1]
    all_results = []

    # 收集所有源文件（.java）
    source_files = []
    if os.path.isfile(target_path):
        source_files.append(target_path)
    elif os.path.isdir(target_path):
        for root, dirs, files in os.walk(target_path):
            for f in files:
                if f.endswith('.java'):
                    source_files.append(os.path.join(root, f))
    else:
        print(f"Error: {target_path} is neither a file nor a directory.", file=sys.stderr)
        sys.exit(1)

    for src_file in source_files:
        file_results = detect_file(src_file, RULES)
        all_results.extend(file_results)

    # 全局去重
    seen_global = set()
    unique_global = []
    for r in all_results:
        key = (r['pattern_name'], r['file_path'], r['line'])
        if key not in seen_global:
            seen_global.add(key)
            unique_global.append(r)

    # 输出 JSON
    print(json.dumps(unique_global, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    main()