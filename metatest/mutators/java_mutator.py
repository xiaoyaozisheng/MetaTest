"""Java 规则变异器（MVP：独立符号交换，无 AST 依赖）。

定位与 C 的 fallback / 规则化变异同一档：注释、字符串、字符字面量先掩码，
再按“独立符号/词边界”交换，生成引擎记为 ``rules``。相比真正 AST 级变异，
保真度较低——字符串拼接处的 ``+``、泛型外的 ``<`` 等仍可能产生不可编译变异体，
这类变异体在报告中计为 ERROR（不是 killed），需要按 engine_scores 单独解读。

已覆盖的算子（Java MVP）：

  relational          == ↔ !=、>= ↔ >、<= ↔ <
  arithmetic          + ↔ -、* ↔ /
  boolean_negation    && ↔ ||、! 删除
  condition_constant  true ↔ false

其余算子（return_value / boundary_value / none_replacement / exception_removal /
statement_deletion / loop_condition）需要表达式级重写，MVP 不生成；配置里保留这些
算子不会报错，只是不产生变异体。后续接 tree-sitter-java 后再补齐。
"""

from __future__ import annotations

from metatest.mutators.rule_mutator import (
    RuleMutator,
    _mask,
    _swap_standalone,
)

# 内置规则：operator 名与 config.OPERATORS 对齐，便于 --operators 过滤与报告统计
BUILTIN_JAVA_RULES = [
    {
        "operator": "relational",
        "swaps": [["==", "!="], ["!=", "=="], [">=", ">"], [">", ">="],
                  ["<=", "<"], ["<", "<="]],
    },
    {
        "operator": "arithmetic",
        "swaps": [["+", "-"], ["-", "+"], ["*", "/"], ["/", "*"]],
    },
    {
        "operator": "boolean_negation",
        "swaps": [["&&", "||"], ["||", "&&"], ["!", ""]],
    },
    {
        "operator": "condition_constant",
        "swaps": [["true", "false"], ["false", "true"]],
    },
]

JAVA_RULE_OPERATORS = tuple(r["operator"] for r in BUILTIN_JAVA_RULES)

# 泛型参数内允许出现的字符（含嵌套 <> 与通配符）
_GENERIC_OK = set("_.$?,[]<> \t\r\n")
_GENERIC_BREAK = set("();{}=&|!+-*/%\"'")

# 方法/类级类型参数声明前可能出现的修饰词：`public <T> T of(...)`
_TYPE_PARAM_PREFIX = {
    "public", "private", "protected", "static", "final", "abstract",
    "class", "interface", "enum", "record", "new", "default", "synchronized",
}


class JavaMutator(RuleMutator):
    """Java 内置规则变异器（可通过 mutation.rule_files 覆盖为自定义规则）。"""

    language = "java"
    file_exts = (".java",)

    def __init__(self, rules: list | None = None):
        super().__init__(rules or BUILTIN_JAVA_RULES, filter_by_operators=True)

    def generate_for_file(self, rel_path: str, source: str, operators: list) -> list:
        masked = _mask_java(source)
        mutations = []
        for rule in self._active_rules(operators):
            for sym_from, sym_to in rule["swaps"]:
                mutations.extend(
                    _swap_standalone(masked, source, sym_from, sym_to, rule["operator"])
                )
        return self._finalize(rel_path, source, mutations)


def _mask_java(source: str) -> str:
    """在通用掩码（注释/字符串）之上再遮蔽泛型参数，避免 ``List<String>`` 被当比较运算。"""
    return _mask_generics(_mask(source))


def _mask_generics(text: str) -> str:
    chars = list(text)
    n = len(text)
    i = 0
    while i < n:
        if text[i] != "<":
            i += 1
            continue
        # `List<...>` 这类紧跟标识符的泛型，或 `public <T> T of(...)` 这类类型参数声明
        if i == 0 or not (_is_ident_char(text[i - 1]) or _is_type_param_prefix(text, i)):
            i += 1
            continue
        depth = 1
        j = i + 1
        closed = False
        while j < n and text[j] != "\n":
            ch = text[j]
            if ch == "<":
                depth += 1
            elif ch == ">":
                depth -= 1
                if depth == 0:
                    closed = True
                    break
            elif ch in _GENERIC_BREAK:
                break
            j += 1
        if closed and _looks_like_type(text[i + 1:j]):
            for k in range(i, j + 1):
                if chars[k] not in "\r\n":
                    chars[k] = " "
            i = j + 1
            continue
        i += 1
    return "".join(chars)


def _is_ident_char(ch: str) -> bool:
    return bool(ch) and (ch.isalnum() or ch in "_$")


def _is_type_param_prefix(text: str, i: int) -> bool:
    """`<` 前是修饰词（public/static/class…）时，判为类型参数声明而非比较运算。

    只认关键字，不认 `(`/`,` 等符号——否则 `if (a < b)` 会被误当成泛型遮蔽掉。
    """
    j = i - 1
    while j >= 0 and text[j] in " \t":
        j -= 1
    if j < 0:
        return False
    k = j
    while k >= 0 and _is_ident_char(text[k]):
        k -= 1
    return text[k + 1:j + 1] in _TYPE_PARAM_PREFIX


def _looks_like_type(text: str) -> bool:
    t = text.strip()
    if not t:
        return True  # 菱形 <> 或 <> 空参数
    return all(ch.isalnum() or ch in _GENERIC_OK for ch in t)
