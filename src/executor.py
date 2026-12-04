"""自定义 LLM 工具工坊 —— 工具执行器。

将一份工具定义 + 调用参数执行成结果。支持三类实现：

- ``python``：在**独立子进程**中执行工具 ``code``（一段函数体），参数以
  ``args`` 字典注入，结果写入 ``result`` 变量或 ``return_result(...)``。
  执行前经 AST 静态校验，禁止 import、属性访问链、下划线私有名等逃逸手法。
- ``http``：向目标 URL 发起 GET/POST 请求。
- ``ai_generated``：与 ``python`` 同构（由 AI 生成的代码），仅来源标记不同。

安全与超时说明
--------------
python 工具代码运行在独立子进程中，超时直接 kill 子进程，不会占用宿主线程池；
并且进入执行前先做 AST 白名单校验，拒绝 ``import``、``.__class__`` 之类属性链、
以 ``__`` 开头的名称、属性赋值等潜在逃逸写法。子进程内的 ``__builtins__`` 也只
暴露安全白名单。两重防护叠加，使「允许 Python 工具」开关关闭时彻底不执行，
开启时也显著收紧逃逸面。
"""

from __future__ import annotations

import ast
import asyncio
import json
import sys
import urllib.parse
import urllib.request
from typing import Any


class ToolExecError(Exception):
    """工具执行失败。"""


# 允许在工具代码里使用的内建名（子进程内注入）
_SAFE_BUILTINS_NAMES = (
    "len", "str", "int", "float", "bool", "list", "dict", "tuple", "set",
    "range", "min", "max", "sum", "abs", "round", "sorted", "enumerate",
    "zip", "any", "all", "print", "isinstance", "reversed", "map", "filter",
    "repr",
)


def _validate_ast(code: str) -> None:
    """对工具代码做 AST 静态校验，拒绝潜在逃逸写法。

    规则：
    - 禁止 import / from import；
    - 禁止 del 语句；
    - 属性访问只允许 ``args.xxx`` 与 ``json.xxx`` 且方法名不以 ``_`` 开头
      （即 args.get(...) / json.loads(...) 这类安全调用）；
    - 禁止任何以 ``__`` 开头的标识符；
    - 禁止任何字符串里出现 ``__`` 双下划线（防止用 getattr 之类的间接逃逸）。

    Args:
        code: 工具函数体源码。

    Raises:
        ToolExecError: 代码语法错误或包含被禁止的语法结构。
    """
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise ToolExecError(f"工具代码语法错误：{exc.msg}") from exc

    allowed_attr_roots = {"args", "json"}

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            raise ToolExecError("工具代码不允许 import")
        if isinstance(node, ast.Delete):
            raise ToolExecError("工具代码不允许 del 语句")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ToolExecError(f"工具代码不允许使用以双下划线开头的名称：{node.id}")
        if isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                raise ToolExecError(f"不允许访问私有属性：.{node.attr}")
            base = node.value
            if not (isinstance(base, ast.Name) and base.id in allowed_attr_roots):
                raise ToolExecError(
                    "属性访问仅允许 args.xxx / json.xxx，禁止其它对象属性链"
                )
        # 禁止出现 getattr/setattr/eval/exec/compile/open 等危险内建名被当作裸名字调用
        if isinstance(node, ast.Name) and node.id in {
            "getattr", "setattr", "eval", "exec", "compile", "open", "globals",
            "locals", "vars", "input", "breakpoint",
        }:
            raise ToolExecError(f"工具代码不允许使用 {node.id}")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "__" in node.value:
                raise ToolExecError("字符串中不允许出现双下划线（防止间接逃逸）")


def _run_python_subprocess(code: str, args: dict[str, Any], timeout: float) -> Any:
    """在独立子进程中执行 python 工具代码（超时可 kill）。

    通过标准 C 解释器执行一段引导脚本：读取 JSON 负载（code+args），在受限
    命名空间中 exec，将结果以 JSON 写回 stdout。父进程用 asyncio 包裹并超时 kill。

    Args:
        code: 工具函数体源码（已通过 AST 校验）。
        args: 调用参数。
        timeout: 超时秒数。

    Returns:
        工具执行结果（JSON 反序列化后的对象）。

    Raises:
        ToolExecError: 执行异常、返回非法或超时。
    """
    import subprocess

    # 子进程引导脚本：从 argv[1] 读 JSON 负载；构建安全命名空间；exec；输出结果。
    bootstrap = (
        "import sys, json\n"
        "payload = json.loads(sys.argv[1])\n"
        "code = payload['code']; args = payload['args']\n"
        "safe_names = payload['safe']\n"
        "import builtins as _b\n"
        "safe_builtins = {n: getattr(_b, n) for n in safe_names}\n"
        "cap = {}\n"
        "def return_result(v): cap['r'] = v\n"
        "safe_builtins['return_result'] = return_result\n"
        "ns = {'__builtins__': safe_builtins, 'args': args, 'json': json, 'result': None}\n"
        "try:\n"
        "    exec(compile(code, '<custom_llm_tool>', 'exec'), ns, ns)\n"
        "    out = cap['r'] if 'r' in cap else ns.get('result')\n"
        "    sys.stdout.write('\\x00OK\\x00' + json.dumps({'result': out}, ensure_ascii=False, default=str))\n"
        "except Exception as e:\n"
        "    sys.stdout.write('\\x00ERR\\x00' + json.dumps({'error': type(e).__name__ + ': ' + str(e)}, ensure_ascii=False))\n"
    )
    payload = json.dumps(
        {"code": code, "args": args or {}, "safe": list(_SAFE_BUILTINS_NAMES)},
        ensure_ascii=False,
    )

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-S", "-c", bootstrap, payload],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ToolExecError(f"工具执行超时（>{timeout}s），已终止子进程") from exc

    stdout = proc.stdout.decode("utf-8", errors="replace")
    # 子进程输出形如 "\x00OK\x00{json}" 或 "\x00ERR\x00{json}"
    if stdout.startswith("\x00"):
        parts = stdout.split("\x00", 2)  # ["", tag, json]
        if len(parts) == 3:
            tag, data = parts[1].strip(), parts[2]
            try:
                parsed = json.loads(data)
            except ValueError:
                parsed = None
            if tag == "OK" and isinstance(parsed, dict):
                return parsed.get("result")
            if tag == "ERR" and isinstance(parsed, dict):
                raise ToolExecError(
                    f"python 工具执行异常：{parsed.get('error', '未知错误')}"
                )

    stderr = proc.stderr.decode("utf-8", errors="replace").strip()
    raise ToolExecError(
        f"python 工具执行失败（exit={proc.returncode}）"
        + (f"：{stderr[:300]}" if stderr else "")
    )


def _run_http(
    tool: dict[str, Any], args: dict[str, Any], timeout: float
) -> Any:
    """执行 HTTP 请求类工具。

    Args:
        tool: 工具定义（含 url/method/headers）。
        args: 调用参数，GET 作为 query，POST 作为 JSON body。
        timeout: 请求超时秒数。

    Returns:
        响应文本（尽量解析为 JSON）。
    """
    url = str(tool.get("url", "")).strip()
    if not url:
        raise ToolExecError("http 工具的 url 为空")
    method = str(tool.get("method", "GET")).upper()
    headers = {"User-Agent": "AstrBot-CustomLLMTools/1.0"}
    headers.update({str(k): str(v) for k, v in (tool.get("headers") or {}).items()})

    data: bytes | None = None
    if method == "GET":
        if args:
            sep = "&" if ("?" in url) else "?"
            url = url + sep + urllib.parse.urlencode({k: v for k, v in args.items()})
    else:
        data = json.dumps(args or {}, ensure_ascii=False).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 目标由管理员配置
            text = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        raise ToolExecError(f"http 工具请求失败：{type(exc).__name__}: {exc}") from exc

    try:
        return json.loads(text)
    except ValueError:
        return text


async def execute_tool(
    tool: dict[str, Any],
    args: dict[str, Any],
    timeout: float,
    allow_python: bool = True,
    allow_http: bool = True,
) -> Any:
    """异步执行一个工具定义。

    Args:
        tool: 工具定义。
        args: 调用参数。
        timeout: 超时秒数。
        allow_python: 是否允许 python / ai_generated 类工具。
        allow_http: 是否允许 HTTP 类工具。

    Returns:
        工具执行结果。

    Raises:
        ToolExecError: 种类未授权、未知种类或执行失败。
    """
    if not tool.get("enabled", True):
        raise ToolExecError(f"工具 {tool.get('name')} 已停用")

    kind = tool.get("kind")
    if kind in ("python", "ai_generated"):
        if not allow_python:
            raise ToolExecError("Python 类工具已被配置禁用（allow_python_tools=false）")
        code = tool.get("code", "")
        if not str(code).strip():
            raise ToolExecError("python 工具代码为空")
        # AST 静态校验在父进程做，尽早拒绝危险代码
        _validate_ast(code)
        # 子进程 + 超时 kill，真正可中断；不占用宿主线程池
        return await asyncio.to_thread(_run_python_subprocess, code, args, timeout)
    if kind == "http":
        if not allow_http:
            raise ToolExecError("HTTP 类工具已被配置禁用（allow_http_tools=false）")
        return await asyncio.to_thread(_run_http, tool, args, timeout)
    raise ToolExecError(f"未知工具种类：{kind}")
