"""规则化变异器（借鉴 universalmutator 的规则驱动思路）。

让任意语言项目（command 适配器接入）也能做语法层变异：用户以 YAML 规则文件
声明"独立符号交换对"，变异器在掩码（注释/字符串）后的源码上定位独立符号并交换。

规则文件格式（mutation.rule_files 指向），每条规则二选一：

    rules:
      - operator: relational        # 符号/字面量交换（默认形态）
        swaps:
          - ["==", "!="]
          - ["404", "405"]         # 数值字面量按"整个字面量"匹配（1404、40.4 不命中）
      - operator: boundary_value    # 数值扰动：每个独立数值字面量 N → N+delta
        kind: number
        delta: 1

设计约束：
  * 只做"独立符号/字面量"替换，不做表达式重写，降低产生语法错误变异体的概率；
  * 默认掩码 //、#、!-->、/* */、--[[ ]] 与 "..." / '...' / `...` 字面量
    （Go/Rust/JS/C 系注释通吃；额外语言可通过 swap 正则自适配）；
  * 数值规则只认十进制整数字面量与带类型后缀的写法（50L、1.5f）；科学计数法、
    十六进制、下划线分隔（1_000）因后接标识符字符而天然排除；
  * 变异点定位精度低于 AST —— 报告中 engine 记为 "rules"，
    用于与 AST 级得分区分（与词法回退同一审计口径）。
"""

from __future__ import annotations

import re
from pathlib import Path

from metatest.errors import MutationError
from metatest.mutators.base import Mutation, Mutator, MutantSpec, line_starts, offset_to_lineno


def load_rule_files(paths, base_dir=None) -> list:
    """加载 YAML 规则文件 → 规则列表，去重合并。相对路径基于 base_dir（项目根）。

    规则两种形态（见模块 docstring）：
      swap（默认）→ {"operator": 名称, "swaps": [(from, to), ...]}
      number      → {"operator": 名称, "kind": "number", "delta": 非零整数}
    """
    import yaml

    if isinstance(paths, (str, Path)):
        paths = [paths]
    base = Path(base_dir) if base_dir else Path.cwd()
    rules = []
    seen = set()
    for p in paths:
        path = Path(p)
        if not path.is_absolute():
            path = base / path
        if not path.exists():
            raise MutationError(f"规则文件不存在: {p}")
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as e:
            raise MutationError(f"规则文件 YAML 解析失败: {p}: {e}")
        for rule in (data.get("rules") or []):
            if not isinstance(rule, dict):
                continue
            name = str(rule.get("operator", "")).strip()
            if not name:
                continue
            kind = str(rule.get("kind", "swap")).strip().lower()
            if kind == "number":
                delta = _parse_delta(rule.get("delta", 1), p)
                key = (name, "number", delta)
                if key in seen:
                    continue
                seen.add(key)
                rules.append({"operator": name, "kind": "number", "delta": delta})
                continue
            if kind != "swap":
                raise MutationError(f"规则文件 {p}: 未知 kind {kind!r}（支持 swap / number）")
            swaps = rule.get("swaps") or []
            if not swaps:
                continue
            norm = []
            for pair in swaps:
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    a, b = str(pair[0]), str(pair[1])
                    if a and b and a != b:
                        norm.append((a, b))
            if not norm:
                continue
            key = (name, "swap", tuple(sorted(norm)))
            if key in seen:
                continue
            seen.add(key)
            rules.append({"operator": name, "swaps": norm})
    return rules


def _parse_delta(raw, path) -> int:
    """数值规则的 delta：必须是非零整数（float 仅接受整数值，如 1.0）。"""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise MutationError(f"规则文件 {path}: delta 必须是非零整数，实际 {raw!r}")
    if isinstance(raw, float):
        if not raw.is_integer():
            raise MutationError(f"规则文件 {path}: delta 必须是非零整数，实际 {raw!r}")
        raw = int(raw)
    if raw == 0:
        raise MutationError(f"规则文件 {path}: delta 不能为 0（替换后与原文相同）")
    return raw


class RuleMutator(Mutator):
    """规则驱动的语言无关变异器（行级掩码扫描 + 独立符号交换）。"""

    language = "rules"
    file_exts = ("*",)  # 由 include_globs 决定

    def __init__(self, rules: list, filter_by_operators: bool = False):
        self.rules = rules
        # 用户规则文件是显式选择，默认不按内置算子白名单过滤；
        # 内置语言规则（如 Java）打开此开关，让 --operators 生效。
        self.filter_by_operators = filter_by_operators

    def _active_rules(self, operators) -> list:
        if not self.filter_by_operators or not operators:
            return self.rules
        allowed = set(operators)
        return [r for r in self.rules if r["operator"] in allowed]

    def generate_for_file(self, rel_path: str, source: str, operators: list) -> list:
        mutations = apply_rules(_mask(source), source, self._active_rules(operators))
        return self._finalize(rel_path, source, mutations)

    def _finalize(self, rel_path, source, mutations) -> list:
        specs, seen = [], set()
        starts = line_starts(source)
        for m in mutations:
            key = (m.start, m.end, m.replacement)
            if key in seen:
                continue
            seen.add(key)
            specs.append(MutantSpec(
                path=rel_path,
                start_offset=m.start,
                end_offset=m.end,
                lineno=offset_to_lineno(starts, m.start),
                operator=m.operator,
                original=source[m.start:m.end],
                mutated=m.replacement,
                description=m.description,
                engine="rules",
            ))
        specs.sort(key=lambda s: (s.start_offset, s.end_offset))
        return specs


def apply_rules(masked: str, source: str, rules) -> list:
    """对掩码后的源码依次应用规则，汇总 Mutation（swap / number 两类规则的共用入口）。"""
    mutations = []
    for rule in rules:
        if rule.get("kind") == "number":
            mutations.extend(_number_mutations(masked, rule["operator"], rule["delta"]))
            continue
        for sym_from, sym_to in rule["swaps"]:
            mutations.extend(
                _swap_standalone(masked, source, sym_from, sym_to, rule["operator"])
            )
    return mutations


def _mask(text: str) -> str:
    """掩码注释与字符串字面量（多语言注释约定）。"""
    chars = list(text)
    for line_match in re.finditer(r"(?m)^[ \t]*#[^\n]*", text):
        for k in range(line_match.start(), line_match.end()):
            if chars[k] != "\n":
                chars[k] = " "
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "/" and text[i + 1:i + 2] == "/":
            j = text.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                chars[k] = " "
            i = j
        elif c == "-" and text[i + 1:i + 3] == "--":
            j = text.find("]]", i + 3)  # Lua 块注释
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if text[k] != "\n":
                    chars[k] = " "
            i = j
        elif c == "/" and text[i + 1:i + 2] == "*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if text[k] != "\n":
                    chars[k] = " "
            i = j
        elif c in ('"', "'"):
            q = c
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == q:
                    break
                j += 1
            j = min(j + 1, n)
            for k in range(i + 1, max(i + 1, j - 1)):
                if text[k] != "\n":
                    chars[k] = " "
            i = j
        elif c == "`":
            # JS/TS 模板字符串：整段（含 ${} 内插）按字面量保守处理，
            # 否则 `a == b` 这类文本会被当成比较运算变异
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "`":
                    break
                j += 1
            j = min(j + 1, n)
            for k in range(i + 1, max(i + 1, j - 1)):
                if text[k] != "\n":
                    chars[k] = " "
            i = j
        else:
            i += 1
    return "".join(chars)


_ID_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_)$")
_OP_CHARS = set("=+-*/%<>&|^~!?:.,")
_PREFIX_SYMBOLS = {"!", "~"}

# 独立十进制数值字面量：两侧不得是标识符/成员访问/小数点，可带类型后缀（50L、1.5f）。
# 科学计数法（1.5e3）、十六进制（0x1F）、下划线分隔（1_000）后接标识符字符，天然不命中。
_NUMERIC_LITERAL = re.compile(r"(?<![\w.$])(\d+(?:\.\d+)?)([lLfFdD])?(?![\w.$])")


def _is_numeric_literal(sym: str) -> bool:
    return bool(re.fullmatch(r"\d+(?:\.\d+)?[lLfFdD]?", sym or ""))


def _number_mutations(masked: str, operator: str, delta: int) -> list:
    """每个独立数值字面量 N → N+delta（规则级 boundary_value）。

    整数字面量走整数运算（大整数不丢精度）；小数字面量保持原有小数位数
    （200.0 → 201.0，而不是 201）。
    """
    out = []
    for m in _NUMERIC_LITERAL.finditer(masked):
        head, suffix = m.group(1), m.group(2) or ""
        if "." in head:
            new_head = f"{float(head) + delta:.{len(head.split('.')[1])}f}"
        else:
            new_head = str(int(head) + delta)
        original, mutated = head + suffix, new_head + suffix
        out.append(Mutation(m.start(), m.end(), mutated, operator,
                            f"数值字面量 {original} → {mutated}"))
    return out


def _is_ident_char(ch: str) -> bool:
    return bool(ch) and (ch.isalnum() or ch in "_$")


def _prev_nonspace(masked, i):
    j = i - 1
    while j >= 0 and masked[j] in " \t\n\r":
        j -= 1
    return masked[j] if j >= 0 else ""


def _next_nonspace(masked, i):
    """从下标 i 起（含 i）返回第一个非空白字符。

    调用方传入的是符号之后的第一个下标；早期实现从 i+1 起跳，
    会让无空格的 ``a+b`` / ``a==b`` 全部漏检。
    """
    j = i
    while j < len(masked) and masked[j] in " \t\n\r":
        j += 1
    return masked[j] if j < len(masked) else ""


def _swap_standalone(masked: str, source: str, sym_from: str, sym_to: str,
                     operator: str) -> list:
    """在掩码文本中定位独立符号，返回 Mutation 列表。

    中缀符号（==、&&、+…）：两侧最近的非空字符需为标识符/数字/')' 与 标识符/数字/'('；
    前缀符号（!、~）：右侧非空字符需为标识符，紧邻左侧不得是 '='/'!'（排除 != 内部）；
    数值字面量（404、1.5）：按"整个字面量"匹配，1404 / 40.4 中的 404 不算命中。
    """
    out = []
    i = 0
    n = len(masked)
    slen = len(sym_from)
    if _is_numeric_literal(sym_from):
        for m in _NUMERIC_LITERAL.finditer(masked):
            if m.group(0) == sym_from:
                out.append(Mutation(m.start(), m.end(), sym_to, operator,
                                    f"规则交换 {sym_from} → {sym_to}"))
        return out
    prefix = sym_from in _PREFIX_SYMBOLS
    # 关键字/标识符交换（true↔false、null↔0 等）：按词边界匹配，不走符号邻接规则
    word = sym_from.isidentifier()
    while i <= n - slen:
        if masked[i:i + slen] != sym_from:
            i += 1
            continue
        if word:
            before = masked[i - 1] if i > 0 else ""
            after = masked[i + slen] if i + slen < n else ""
            if (_is_ident_char(before) or _is_ident_char(after)):
                i += 1
                continue
            out.append(Mutation(i, i + slen, sym_to, operator,
                                f"规则交换 {sym_from} → {sym_to or '（删除）'}"))
            i += slen
            continue
        if _part_of_longer(masked, i, slen, sym_from):
            i += 1
            continue
        if prefix:
            nxt = _next_nonspace(masked, i + slen)
            prv = masked[i - 1] if i > 0 else ""
            # 只看紧邻字符：!= / !== 已由 _part_of_longer 保护，
            # 此处不再用“左侧是否为标识符”排除，否则 return !flag 会漏检
            if nxt and (nxt.isalnum() or nxt in "_(") and prv not in "=!":
                out.append(Mutation(i, i + slen, sym_to, operator,
                                    f"规则交换 {sym_from} → {sym_to or '（删除）'}"))
                i += max(1, slen)
                continue
        else:
            prev = _prev_nonspace(masked, i)
            nxt = _next_nonspace(masked, i + slen)
            prev_ok = bool(prev) and (prev.isalnum() or prev in "_)$")
            next_ok = bool(nxt) and (nxt.isalnum() or nxt in "_(")
            if prev_ok and next_ok:
                out.append(Mutation(i, i + slen, sym_to, operator,
                                    f"规则交换 {sym_from} → {sym_to}"))
                i += slen
                continue
        i += 1
    return out


def _part_of_longer(masked: str, i: int, slen: int, sym: str) -> bool:
    """符号是否是更长运算符的一部分（== vs ===，< vs <= 等）。"""
    ops2 = {"==", "!=", "<=", ">=", "&&", "||", "->", "::", "**", "++", "--", "<<", ">>"}
    n = len(masked)
    before = masked[i - 1] if i > 0 else ""
    after = masked[i + slen] if i + slen < n else ""
    # 两字符符号的第三字符相同或构成另一运算符 → 更长 token
    if slen == 2:
        if (before + sym) in ops2 or (sym + after) in ops2:
            return True
        if sym[0] == sym[1] and after == sym[0]:
            return True  # === / &&& 类
        return False
    if slen == 1:
        pair = before + sym
        if pair in ops2 or (sym + after) in ops2:
            return True
        if before == sym and sym in "+-<>&|=":
            return True  # ++、--、<<、== 等重复符号
        return False
    return False
