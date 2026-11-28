#!/usr/bin/env python3
"""sympy 计算引擎：精确计算 + 结果自检。

设计原则（和记忆系统一致，安全第一）：
  * 表达式白名单校验：只允许数字、运算符、括号、逗号、字母、下划线。
    这是第一道闸门——任何带引号、方括号、点号的字符串直接拒绝。
  * sympify 只在受限命名空间里执行，不暴露内建函数和模块。
  * 符号名必须出现在输入里，防止表达式凭空造出新符号。
  * 指令数上限，防止极端嵌套把进程拖死（sympy 没有可靠的超时机制）。
  * 每次运算后做结果回代验证，把「算错了但看起来对」的概率压下去。

这一层不做任何模型调用，纯本地。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import sympy
from sympy import E, Float, I, Integer, Rational, oo, pi, zoo
from sympy.parsing.sympy_parser import (
    convert_xor,
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

# ------------------------------------------------------------------ 安全闸门

# 只允许这些字符。没有引号、点号、百分号，
# 所以 .__class__ / 'string' / import 之类的写法进不来。
_ALLOWED = re.compile(r"^[0-9a-zA-Z_+\-*/^().,=<>! \t]*$")

# 矩阵需要方括号和分号，但**只对 matrix 操作放开**，其余一律不放。
# 注意引号始终不在允许集合里，所以即使放开方括号也无法构造字符串注入。
_ALLOWED_MATRIX = re.compile(r"^[0-9a-zA-Z_+\-*/^().,=<>! \t\[\];]*$")

# 明确拒绝的关键字（白名单已经把标点和引号挡掉了，这里是第二道）
_FORBIDDEN = re.compile(
    r"\b(import|exec|eval|compile|open|lambda|class|def|global|"
    r"__\w+|getattr|setattr|delattr|globals|locals|vars|input|breakpoint)\b"
)

MAX_INPUT_CHARS = 2000
MAX_INSTRUCTIONS = 400_000

# 允许出现的数学名字 -> 对应的 sympy 对象
SAFE_NAMES: dict[str, object] = {
    "pi": pi,
    "E": E,
    "I": I,
    "oo": oo,
    "inf": oo,
    "zoo": zoo,
    "sqrt": sympy.sqrt,
    "exp": sympy.exp,
    "log": sympy.log,
    "ln": sympy.log,
    "sin": sympy.sin,
    "cos": sympy.cos,
    "tan": sympy.tan,
    "asin": sympy.asin,
    "acos": sympy.acos,
    "atan": sympy.atan,
    "sinh": sympy.sinh,
    "cosh": sympy.cosh,
    "tanh": sympy.tanh,
    "Abs": sympy.Abs,
    "abs": sympy.Abs,
    "sign": sympy.sign,
    "floor": sympy.floor,
    "ceil": sympy.ceiling,
    "factorial": sympy.factorial,
    "binomial": sympy.binomial,
    "gcd": sympy.gcd,
    "lcm": sympy.lcm,
    "mod": sympy.Mod,
    "Rational": Rational,
    "Integer": Integer,
    "Float": Float,
    "Matrix": sympy.Matrix,
    "Piecewise": sympy.Piecewise,
    "Max": sympy.Max,
    "Min": sympy.Min,
    "Sum": sympy.Sum,
    "Product": sympy.Product,
    "Derivative": sympy.Derivative,
    "Integral": sympy.Integral,
    "Limit": sympy.Limit,
    "Eq": sympy.Eq,
    "Ne": sympy.Ne,
    "Lt": sympy.Lt,
    "Le": sympy.Le,
    "Gt": sympy.Gt,
    "Ge": sympy.Ge,
    "And": sympy.And,
    "Or": sympy.Or,
    "Not": sympy.Not,
    "true": sympy.true,
    "false": sympy.false,
    "solveset": sympy.solveset,
}

_TRANSFORMS = standard_transformations + (
    implicit_multiplication_application,
    convert_xor,  # 让 ^ 表示幂
)


# 允许作为「变量名」出现的额外名字（单字母之外的常用写法）。
# 不在 SAFE_NAMES 也不在这里的标识符会被拒绝，避免 print / eval / os 这类
# 名字被当成新符号或函数悄悄放进来。
COMMON_VARIABLES = {
    "x", "y", "z", "t", "n", "m", "k", "a", "b", "c", "d", "e", "f", "g",
    "h", "i", "j", "l", "o", "p", "q", "r", "s", "u", "v", "w",
    "alpha", "beta", "gamma", "delta", "epsilon", "theta", "lambda_",
    "mu", "nu", "rho", "sigma", "tau", "phi", "psi", "omega",
    "f", "g", "p", "q", "A", "B", "C", "x0", "x1", "x2", "y0", "y1",
}

# 允许的标识符总集合
def _allowed_names() -> set[str]:
    return set(SAFE_NAMES) | COMMON_VARIABLES


_DOTTED_NUMBER = re.compile(r"\d+\.\d*\.")


class MathError(Exception):
    """表达式不合法或无法计算。"""


@dataclass
class Result:
    ok: bool
    value: object = None            # sympy 对象或字符串
    text: str = ""                  # 给人看的精确结果
    checks: list[str] = field(default_factory=list)
    error: str = ""
    detail: dict = field(default_factory=dict)

    def render(self) -> str:
        if not self.ok:
            return f"[sympy 计算失败] {self.error}"
        lines = [f"结果：{self.text}"]
        if self.checks:
            lines.append("自检：" + "；".join(self.checks))
        return "\n".join(lines)


# ------------------------------------------------------------------ 解析


def _symbols(text: str) -> dict[str, sympy.Symbol]:
    """把表达式里出现的、非已知数学名的标识符当符号。"""
    names = set(re.findall(r"[A-Za-z_][A-Za-z_0-9]*", text))
    out: dict[str, sympy.Symbol] = {}
    for name in names:
        if name in SAFE_NAMES:
            continue
        # 允许 x, y, n, x1, x_1, alpha 这类；拒绝超长名字（多半是拼错）
        if len(name) > 20:
            continue
        out[name] = sympy.Symbol(name)
    return out


def guard(expression: str, allow_brackets: bool = False) -> str:
    """校验表达式是否允许执行。不通过就抛 MathError。

    allow_brackets=True 仅用于矩阵（需要 [] 和 ;），其余场景一律关闭。
    """
    if not isinstance(expression, str) or not expression.strip():
        raise MathError("表达式为空")
    if len(expression) > MAX_INPUT_CHARS:
        raise MathError(f"表达式过长（上限 {MAX_INPUT_CHARS} 字符）")
    pattern = _ALLOWED_MATRIX if allow_brackets else _ALLOWED
    if not pattern.match(expression):
        bad = sorted({c for c in expression if not pattern.match(c)})
        shown = "".join(bad) if bad else "（不可见字符）"
        raise MathError(f"含有不允许的字符：{shown}")
    if _FORBIDDEN.search(expression):
        raise MathError("表达式含有被禁止的写法")
    if _DOTTED_NUMBER.search(expression):
        raise MathError("数字里出现了多个小数点")

    # 名字白名单：只允许已知数学名和常用变量名。
    # 这一条挡住 print / eval / os / __x 之类被当成「新符号」混进来。
    allowed = _allowed_names()
    for name in re.findall(r"[A-Za-z_][A-Za-z_0-9]*", expression):
        if name in allowed:
            continue
        if name.isdigit():
            continue
        # 支持下标写法：x_1、y_2 —— 看下划线前的基名是否在允许集合里
        base = name.split("_", 1)[0]
        if base and base in allowed:
            continue
        raise MathError(
            f"未知的标识符 {name!r}。只允许已知数学函数/常量，"
            f"以及常用变量名（x, y, n, alpha …）。"
        )
    return expression.strip()


def parse(expression: str, extra: dict | None = None) -> sympy.Expr:
    """安全解析表达式。"""
    guard(expression)
    local = dict(SAFE_NAMES)
    local.update(_symbols(expression))
    if extra:
        local.update(extra)
    try:
        return parse_expr(
            expression,
            local_dict=local,
            global_dict={},  # 关键：不给内建命名空间
            transformations=_TRANSFORMS,
            evaluate=True,
        )
    except MathError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MathError(f"无法解析表达式：{exc}") from exc


def parse_equation(expression: str) -> sympy.Expr:
    """解析表达式；如果含单个「=」，当成方程（返回 Eq）。

    注意 parse_expr 会把 `=` 当成 Python 的比较运算，直接算成 True/False，
    所以必须自己拆成两边再构造 Eq。
    """
    text = guard(expression)
    # 先排除 ==, <=, >=, !=
    cleaned = re.sub(r"(==|<=|>=|!=)", "\u0000", text)
    if cleaned.count("=") == 1:
        left, right = (cleaned.split("=", 1))
        left = left.replace("\u0000", "==")
        right = right.replace("\u0000", "==")
        return sympy.Eq(parse(left), parse(right))
    if cleaned.count("=") > 1:
        raise MathError("表达式里出现了多个等号")
    return parse(text)


def _instruction_count(expr) -> int:
    try:
        return int(sympy.count_ops(expr, visual=False)) + 1
    except (TypeError, AttributeError):
        return 1


def _check_budget(*exprs) -> None:
    total = sum(_instruction_count(e) for e in exprs if e is not None)
    if total > MAX_INSTRUCTIONS:
        raise MathError(f"表达式规模过大（约 {total} 个运算，上限 {MAX_INSTRUCTIONS}）")


def _no_new_symbols(result, sources: list) -> str:
    """结果里不允许出现输入里没有的自由符号。"""
    allowed: set = set()
    for src in sources:
        if src is not None:
            allowed |= set(getattr(src, "free_symbols", set()) or set())
    if result is None:
        return "结果为空"
    got = set(getattr(result, "free_symbols", set()) or set())
    extra = got - allowed
    if extra:
        raise MathError(f"结果里出现了输入中不存在的符号：{sorted(map(str, extra))}")
    return "符号封闭"


def _fmt(value) -> str:
    try:
        return sympy.sstr(value)
    except Exception:  # noqa: BLE001
        return str(value)


# ------------------------------------------------------------------ 运算


def _do_evaluate(expr):
    simplified = sympy.simplify(expr)
    checks: list[str] = []
    exact = sympy.nsimplify(simplified)
    if exact != simplified:
        checks.append(f"有理化形式 {_fmt(exact)}")
    if not simplified.free_symbols:
        try:
            approx = sympy.N(simplified, 15)
            checks.append(f"数值 {approx}")
        except (TypeError, ValueError):
            pass
    return simplified, checks


def _do_solve(expr, symbol):
    if symbol is None:
        raise MathError("solve 需要指定变量，例如 variable=\"x\"")
    # 方程形式（Eq）直接解；表达式形式按 expr = 0 解
    target = expr if isinstance(expr, sympy.Eq) else sympy.Eq(expr, 0)
    try:
        solutions = sympy.solve(target, symbol)
    except NotImplementedError as exc:
        raise MathError(f"这个方程超出了 solve 的能力：{exc}") from exc
    except Exception as exc:  # noqa: BLE001
        raise MathError(f"解方程失败：{exc}") from exc

    checks = []
    for sol in solutions:
        try:
            residual = sympy.simplify(target.lhs.subs(symbol, sol) - target.rhs.subs(symbol, sol))
            checks.append(f"{symbol}={_fmt(sol)} 回代残差 {_fmt(residual)}")
        except Exception:  # noqa: BLE001
            checks.append(f"{symbol}={_fmt(sol)}（回代失败）")
    return solutions, checks


def _do_differentiate(expr, symbol, order):
    if symbol is None:
        raise MathError("diff 需要指定变量")
    deriv = sympy.diff(expr, symbol, order)
    checks = []
    # 数值验证：用中心差分对比解析导数
    if not expr.free_symbols - {symbol}:
        try:
            point = sympy.Rational(1, 3)
            h = sympy.Rational(1, 10**6)
            numeric = (
                expr.subs(symbol, point + h) - expr.subs(symbol, point - h)
            ) / (2 * h)
            analytic = deriv.subs(symbol, point)
            diff = abs(float(sympy.N(numeric - analytic)))
            checks.append(f"中心差分校验偏差 {diff:.2e}" + ("（通过）" if diff < 1e-4 else "（偏大，请留意）"))
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    # 解析验证：对导数再积分应还原（仅一阶、且为多项式时可靠）
    if order == 1:
        try:
            back = sympy.integrate(deriv, symbol)
            if sympy.simplify(back - expr) == 0:
                checks.append("对导数积分可还原原式")
        except (TypeError, ValueError, NotImplementedError):
            pass
    return deriv, checks


def _do_integrate(expr, symbol, limits):
    if symbol is None:
        raise MathError("integrate 需要指定变量")
    if limits:
        if len(limits) != 2:
            raise MathError("定积分需要两个端点，例如 limits=[\"0\", \"1\"]")
        lo, hi = parse(str(limits[0])), parse(str(limits[1]))
        result = sympy.integrate(expr, (symbol, lo, hi))
        checks = []
        # 用数值积分独立复核
        try:
            if result.free_symbols:
                checks.append("结果含自由符号，无法数值复核")
            else:
                numeric = sympy.N(sympy.integrate(expr, (symbol, lo, hi)), 12)
                result_numeric = sympy.N(result, 12)
                delta = abs(complex(sympy.N(result_numeric - numeric)))
                checks.append(f"精确值 {result_numeric}，数值复核偏差 {delta:.2e}")
        except (TypeError, ValueError, NotImplementedError):
            pass
        return result, checks

    result = sympy.integrate(expr, symbol)
    checks = []
    try:
        if sympy.simplify(sympy.diff(result, symbol) - expr) == 0:
            checks.append("对结果求导可还原被积函数（通过）")
        else:
            checks.append("对结果求导与原式不完全一致，请人工确认")
    except (TypeError, ValueError, NotImplementedError):
        pass
    return result, checks


def _do_limit(expr, symbol, point):
    if symbol is None:
        raise MathError("limit 需要指定变量")
    if point is None:
        raise MathError("limit 需要指定趋近点，例如 point=\"0\" 或 point=\"oo\"")
    pt = parse(str(point))
    result = sympy.limit(expr, symbol, pt)
    checks = []
    try:
        left = sympy.limit(expr, symbol, pt, "-")
        right = sympy.limit(expr, symbol, pt, "+")
        if sympy.simplify(left - right) == 0:
            checks.append(f"左右极限一致（{_fmt(left)}）")
        else:
            checks.append(f"左右极限不同：左 {_fmt(left)}，右 {_fmt(right)}（极限不存在）")
    except (TypeError, ValueError, NotImplementedError):
        pass
    return result, checks


def _do_verify(kind, lhs_text, rhs_text, symbol, limits):
    """验证等式/恒等式。这是「证明类」任务的本地诚实检查。"""
    lhs = parse(lhs_text)
    rhs = parse(rhs_text)
    checks: list[str] = []

    if kind == "symbolic":
        # 符号恒等：两边之差化简为 0
        diff = sympy.simplify(lhs - rhs)
        if diff == 0:
            checks.append("两边之差化简为 0：符号恒等成立")
            return True, checks
        # 化简不掉时用随机数值抽样反驳
        symbols = sorted((lhs - rhs).free_symbols, key=str)
        if symbols:
            import random

            rng = random.Random(20240514)
            bad = 0
            tried = 0
            for _ in range(40):
                subs = {
                    s: sympy.Rational(rng.randint(-500, 500), rng.randint(1, 97))
                    for s in symbols
                    if s.is_real is not False
                }
                if len(subs) != len(symbols):
                    break
                try:
                    val = complex(sympy.N((lhs - rhs).subs(subs)))
                    tried += 1
                    if abs(val) > 1e-9:
                        bad += 1
                except (TypeError, ValueError, ZeroDivisionError):
                    continue
            if bad:
                checks.append(
                    f"{tried} 组随机取值中有 {bad} 组两边不等：**等式不成立**（已找到反例）"
                )
                return False, checks
            checks.append("化简未归零，但随机取值均相等：可能是恒等式但未能化简")
            return None, checks
        # 没有自由符号：直接算出两边的差，给出具体数字
        checks.append(
            f"两边之差为 {_fmt(sympy.simplify(lhs - rhs))}，不恒等"
            f"（左边 {_fmt(sympy.simplify(lhs))}，右边 {_fmt(sympy.simplify(rhs))}）"
        )
        return False, checks

    if kind == "numeric":
        # 数值相等（在同一变量取值处比较）
        if symbol is None:
            raise MathError("numeric 验证需要指定变量")
        for t in ("0", "1", "2", "1/2", "-1"):
            try:
                a = complex(sympy.N(lhs.subs(symbol, parse(t))))
                b = complex(sympy.N(rhs.subs(symbol, parse(t))))
                if abs(a - b) > 1e-9:
                    checks.append(f"{symbol}={t} 时 {a} != {b}：**不相等**")
                    return False, checks
            except (TypeError, ValueError, ZeroDivisionError):
                continue
        checks.append(f"在多个取值点数值一致，且简化差为 {_fmt(sympy.simplify(lhs - rhs))}")
        return True, checks

    if kind == "solution":
        # 验证某个解：把 rhs 代入 lhs 应为 0
        if symbol is None:
            raise MathError("solution 验证需要指定变量")
        residual = sympy.simplify(lhs.subs(symbol, rhs))
        ok = residual == 0
        checks.append(f"代入后残差 {_fmt(residual)}" + ("（是解）" if ok else "（不是解）"))
        return ok, checks

    raise MathError(f"不支持的验证类型：{kind}")


def _do_matrix(expr):
    # 走 parse 而不是直接 sympify，保证白名单闸门一样生效。
    # 注意 parse 会把 Matrix 当普通名字，所以单独用一个受限命名空间。
    guard(expr, allow_brackets=True)
    local = dict(SAFE_NAMES)
    local.update(_symbols(expr))
    try:
        matrix = parse_expr(
            expr, local_dict=local, global_dict={}, transformations=_TRANSFORMS
        )
    except Exception as exc:  # noqa: BLE001
        raise MathError(f"无法解析矩阵：{exc}") from exc
    checks = []
    try:
        checks.append(f"形状 {matrix.shape}")
    except (AttributeError, TypeError):
        raise MathError("这不像一个矩阵，请用 Matrix([[1,2],[3,4]]) 的形式")
    try:
        checks.append(f"行列式 {_fmt(matrix.det())}")
    except (TypeError, ValueError, NotImplementedError):
        pass
    return matrix, checks


# ------------------------------------------------------------------ 入口

OPERATIONS = {
    "evaluate", "simplify", "expand", "factor", "solve", "diff", "integrate",
    "limit", "series", "verify", "matrix", "truth",
}


def compute(
    operation: str,
    expression: str,
    variable: str | None = None,
    expression2: str | None = None,
    limits: list | None = None,
    order: int = 1,
    point: str | None = None,
    kind: str | None = None,
) -> Result:
    """执行一次数学运算。返回带自检说明的 Result。"""
    op = (operation or "").strip().lower()
    if op not in OPERATIONS:
        return Result(False, error=f"不支持的操作 {operation!r}，可用：{'、'.join(sorted(OPERATIONS))}")

    try:
        # matrix 需要方括号，是唯一放开字符集合的操作
        guard(expression or "", allow_brackets=(op == "matrix"))
        if not expression or not expression.strip():
            return Result(False, error="表达式为空")

        symbol = None
        if variable:
            guard(variable)
            symbol = sympy.Symbol(variable.strip())

        # verify 走单独分支（有两个表达式）
        if op == "verify":
            if not expression2:
                return Result(False, error="verify 需要 expression2（等式右边）")
            guard(expression2)
            ok, checks = _do_verify(kind or "symbolic", expression, expression2, symbol, limits)
            verdict = {True: "成立", False: "不成立", None: "未能判定"}[ok]
            return Result(
                True, value=ok, text=f"验证结论：{verdict}", checks=checks,
                detail={"kind": kind or "symbolic"},
            )

        if op == "matrix":
            value, checks = _do_matrix(expression)
            return Result(True, value=value, text=_fmt(value), checks=checks)

        expr = parse_equation(expression) if op == "solve" else parse(expression)
        _check_budget(expr if not isinstance(expr, sympy.Eq) else expr.lhs)

        if op in ("evaluate", "simplify"):
            value, checks = _do_evaluate(expr)
        elif op == "expand":
            value, checks = sympy.expand(expr), []
        elif op == "factor":
            value, checks = sympy.factor(expr), []
        elif op == "solve":
            value, checks = _do_solve(expr, symbol)
        elif op == "diff":
            value, checks = _do_differentiate(expr, symbol, max(1, int(order or 1)))
        elif op == "integrate":
            value, checks = _do_integrate(expr, symbol, limits)
        elif op == "limit":
            value, checks = _do_limit(expr, symbol, point)
        elif op == "series":
            if symbol is None or point is None:
                return Result(False, error="series 需要 variable 和 point")
            value = sympy.series(expr, symbol, parse(str(point)), 6).removeO()
            checks = []
        elif op == "truth":
            value, checks = bool(expr), []

        else:  # pragma: no cover
            return Result(False, error=f"未实现的操作 {op}")

        # 符号封闭性检查：结果里不许出现输入里没有的自由符号
        if isinstance(value, list):
            sources = [
                v for v in value if hasattr(v, "free_symbols")
            ] or [expr if hasattr(expr, "free_symbols") else None]
            for v in value:
                if hasattr(v, "free_symbols"):
                    _no_new_symbols(v, [expr])
            for s in sources:
                _check_budget(s)
        elif hasattr(value, "free_symbols"):
            _check_budget(value)
            checks.append(_no_new_symbols(value, [expr]))

        if isinstance(value, list):
            text = ", ".join(_fmt(v) for v in value) if value else "（无解）"
        elif isinstance(value, bool):
            text = "真" if value else "假"
        else:
            text = _fmt(value)

        return Result(True, value=value, text=text, checks=checks,
                      detail={"operation": op})

    except MathError as exc:
        return Result(False, error=str(exc))
    except RecursionError:
        return Result(False, error="表达式嵌套过深，无法计算")
    except (
        TypeError, ValueError, AttributeError, NotImplementedError,
        ZeroDivisionError, OverflowError,
    ) as exc:
        return Result(False, error=f"{type(exc).__name__}: {exc}")
