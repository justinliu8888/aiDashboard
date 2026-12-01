"""用户原话 → **必填能力参数**的确定性对照表。

为什么需要这张表（第四批主链实跑，第 7、9、10、11 步）：

* 第 7 步「把每组内部改成横向排列」—— 规则快路把整句当成**更换指标**，
  旧的一步一意图格式**不经过试做**，改了什么没人知道；
* 第 9 步「矩阵的耗电量改为保留 2 位小数」—— 模型提交了 ``SET_MATRIX``，
  但**没带 ``format.precision``**：行列改对了，小数位没改；
* 第 10 步「透视表里的耗电量设为保留 2 位小数」—— 同理，``formats`` 缺失；
* 第 11 步「复制『状态图例』，新区域命名为『状态图例副本』」—— 复制件
  **沿用原名**，用户要的新名字没生效。

这几处的共同点：**用户明确要求的那个参数没出现在提交里**，而服务端
**没有任何一条规则**说「这个要求必须由哪个参数承载」—— 于是「没改」
和「改成了另一个样子」在系统眼里长得一模一样。

这里把「用户说了什么」与「必须由哪个能力的哪个参数承载」写成**一张表**：
命中关键词 → 必须出现的能力与参数 → 缺了就**当场报错并说清怎么填**。

表是这个模块里的**唯一定义处**：模型提示词、试做校验、能力目录都不
另写一份关键词清单（不在提示词里手抄白名单）。

**误伤控制**：

* 关键词必须**成组** —— 组内任一命中、组间全部命中（"并排" 单独出现不算数，
  得同时说到"组"才谈得上组内排列；"复制" 单独出现也不算数，得同时说到
  "名字"才是「复制并命名」）；
* **精度类要求**只在「当前真的还没到这个精度」时才拦（"保持两位小数"
  这种说法不该逼模型再写一遍）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable


#: 要求类型：**参数必须在场**（"arrangement" / "newName"）。
KIND_PRESENCE = "presence"
#: 要求类型：**精度必须到位**（矩阵 / 透视表 / 重复区的小数位）。
KIND_PRECISION = "precision"


@dataclass(frozen=True)
class IntentRequirement:
    """一条「用户说了什么 → 必须由哪个能力的哪个参数承载」的规则。"""

    #: 必须使用的能力（或包装能力内部的操作）名。
    op: str
    #: 命中条件：**组内**任一命中、**组间**全部命中。
    keyword_groups: tuple[tuple[str, ...], ...]
    #: 用户**要求的那件事**（人话，进错误消息）。
    user_phrase: str
    #: 给模型看的说明：**为什么缺它就不算改到**。
    guidance: str
    #: 缺参数时给模型的**最小示例**（只给格式，不替用户编业务内容）。
    example: str
    #: 能力内部出现时，参数放在哪里（用于把话说准）。
    param_location: str = "params"
    #: 这项能力必须带上的参数（缺一个 = 用户要的那件事没被承载）。
    required_params: tuple[str, ...] = ()
    #: 能力本身没出现在清单里时是否也报错（True = 必须用这项能力）。
    op_required: bool = True
    #: 要求类型：``presence``（参数在场）/ ``precision``（精度到位）。
    kind: str = KIND_PRESENCE
    #: 精度要求的目标小数位。
    precision: int = 0
    #: 精度**必须落在哪个参数里**（矩阵 ``format`` / 透视 ``formats`` /
    #: 重复区 ``children``）—— 不指定就会把「参数名写错」的提交也放行。
    precision_path: str = ""


#: 「保留两位小数」这类说法（第四批的格式要求）。
DECIMAL_WORDS = ("保留2位小数", "保留两位小数", "两位小数", "2位小数", "小数位")

#: 要求类型：``presence``（参数在场）/ ``precision``（精度到位）。
INTENT_REQUIREMENTS: tuple[IntentRequirement, ...] = (
    IntentRequirement(
        op="SET_REPEATER",
        keyword_groups=(
            ("横向排列", "左右并排", "并排", "横排", "横向排", "左右摆放"),
            ("每组", "组内", "每一组", "每个分组", "每行"),
        ),
        required_params=("arrangement",),
        user_phrase="组内横向排列（左右并排）",
        guidance=(
            "组内横向排列由 SET_REPEATER 的 arrangement 承载；"
            "只提交 groupFields / children 的话，报表看上去一点没变。"
        ),
        example='arrangement={"mode": "FLOW", "direction": "HORIZONTAL"}',
        param_location="params.arrangement",
    ),
    IntentRequirement(
        op="COPY_REGION",
        keyword_groups=(
            ("复制", "拷贝", "复制一份", "复制件"),
            ("命名为", "新名字", "新名称", "叫做", "叫作", "名字叫", "标题为"),
        ),
        required_params=("newName",),
        user_phrase="复制件换个新名字",
        guidance=(
            "复制件的新名字由 COPY_REGION 的 newName 承载；"
            "不写就沿用原名，用户要的那个新名字不会生效。"
        ),
        example='newName="<用户要的新名字>"',
        param_location="params.newName",
    ),
    IntentRequirement(
        op="SET_REPEATER",
        keyword_groups=(
            DECIMAL_WORDS,
            ("每组", "组内", "每一组", "重复区", "组里的"),
        ),
        kind=KIND_PRECISION,
        precision=2,
        precision_path="children",
        user_phrase="每组指标保留两位小数",
        guidance=(
            "组内指标卡的小数位由 SET_REPEATER 的 children[].precision 承载；"
            "不写就沿用原来的小数位，用户要的小数位不会生效。"
            "（children 里**不写 index** = 改所有同类型的子模板；"
            "同一批还要改文字前缀，就在 children 里再加一条 "
            "{\"type\": \"text\", \"prefix\": \"…\"}。）"
        ),
        # 示例**必须是可以直接用的**：写 ``index`` 会指到别的子模板
        # （重复区里第 0 个是文字子模板），模型照抄会被能力层拒绝。
        # 不写 index = 改所有同类型的子模板。
        example='children=[{"type": "metric_card", "precision": 2}]',
        param_location="params.children[].precision",
    ),
    IntentRequirement(
        op="SET_MATRIX",
        keyword_groups=(
            DECIMAL_WORDS,
            ("矩阵",),
        ),
        kind=KIND_PRECISION,
        precision=2,
        precision_path="format",
        user_phrase="矩阵数值保留两位小数",
        guidance=(
            "矩阵数值的小数位由 SET_MATRIX 的 format 承载；"
            "不写就沿用原来的小数位，用户要的小数位不会生效。"
        ),
        # 矩阵的 format 是**整份替换**：只写 precision 会把单位丢掉，
        # 示例要把 kind 与单位一起写出来。
        example='format={"kind": "NUMBER", "precision": 2, "unitLabel": "kWh"}',
        param_location="params.format",
    ),
    IntentRequirement(
        op="SET_PIVOT_TABLE",
        keyword_groups=(
            DECIMAL_WORDS,
            ("透视",),
        ),
        kind=KIND_PRECISION,
        precision=2,
        precision_path="formats",
        user_phrase="透视表数值保留两位小数",
        guidance=(
            "透视表各指标的小数位由 SET_PIVOT_TABLE 的 formats 承载"
            "（按指标名分别给）；不写就沿用原来的小数位，"
            "用户要的小数位不会生效。"
        ),
        example=(
            'formats={"<值字段名>": {"kind": "NUMBER", "precision": 2, '
            '"unitLabel": "kWh"}}'
        ),
        param_location="params.formats",
    ),
)


def _hits(text: str, keywords: tuple[str, ...]) -> bool:
    return any(keyword and keyword in text for keyword in keywords)


def _iter_ops(steps: list[Any]) -> list[tuple[str, dict[str, Any], str, dict[str, Any]]]:
    """提交清单里的**操作项**（含包装能力内部的子操作）。

    顶层项形如 ``{"op": "SET_REPEATER", "params": {...}}``；
    包装能力（``SET_PRESENTATION``）的子操作在
    ``params.operations`` 里，形如 ``{"op": "COPY_REGION", "params": {...}}``。
    """
    out: list[tuple[str, dict[str, Any], str, dict[str, Any]]] = []
    for index, raw in enumerate(steps or []):
        if not isinstance(raw, dict):
            continue
        op = str(raw.get("op") or "").strip().upper()
        params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
        target = raw.get("target") if isinstance(raw.get("target"), dict) else {}
        if op:
            out.append((op, dict(params), f"operations[{index}]", dict(target)))
        nested = params.get("operations") if isinstance(params, dict) else None
        if isinstance(nested, list):
            for position, sub in enumerate(nested):
                if not isinstance(sub, dict):
                    continue
                sub_op = str(sub.get("op") or "").strip().upper()
                sub_params = (
                    sub.get("params") if isinstance(sub.get("params"), dict) else {}
                )
                if sub_op:
                    sub_target = (
                        sub.get("target") if isinstance(sub.get("target"), dict) else {}
                    )
                    out.append(
                        (
                            sub_op,
                            dict(sub_params),
                            f"operations[{index}].params.operations[{position}]",
                            dict(sub_target),
                        )
                    )
    return out


def _param_filled(params: dict[str, Any], name: str) -> bool:
    """这个参数**填了**没有（空串 / 空对象 / 空列表都算没填）。"""
    value = params.get(name)
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list, tuple, set)):
        return bool(value)
    return True


def _has_precision(value: Any, precision: int) -> bool:
    """参数里**任何位置**有没有 ``precision == 精度``。

    认得几种写法：``{"precision": 2}``、``{"format": {"precision": 2}}``、
    ``{"formats": {"energyKwh": {"precision": 2}}}``、
    ``{"children": [{"precision": 2}]}`` —— 遍历到底，不猜位置。

    **JSON 字符串也认**（模型常把对象字段写成字符串）：
    ``"format": "{\"precision\": 2}"`` —— 闸门不能因为「写法不同」就把
    模型挡在门外：让它先过闸门，由能力层给**更准**的类型错误
    （"format 必须是对象"），模型照着改一次就能过。
    """
    if isinstance(value, dict):
        if _precision_matches(value.get("precision"), precision):
            return True
        return any(_has_precision(item, precision) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_precision(item, precision) for item in value)
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{") and text.endswith("}"):
            try:
                parsed = json.loads(text)
            except ValueError:
                return False
            return _has_precision(parsed, precision)
    return False


def _precision_matches(value: Any, precision: int) -> bool:
    """``precision`` 是不是「两位」这个值（整数形态的字符串也算）。"""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value == precision
    if isinstance(value, str):
        return value.strip() == str(precision)
    return False


def _matched_steps(
    steps: list[Any], requirement: IntentRequirement
) -> list[tuple[str, dict[str, Any], str, dict[str, Any]]]:
    """清单里**这项能力**的所有出现（含包装能力内部的子操作）。"""
    return [item for item in _iter_ops(steps) if item[0] == requirement.op]


def check_intent_requirements(
    steps: list[Any],
    user_text: str,
    *,
    kinds: tuple[str, ...] | None = None,
    current_precision: Callable[[str, dict[str, Any], dict[str, Any]], list[int]]
    | None = None,
) -> list[dict[str, Any]]:
    """核对「用户要的那件事」有没有被**必填参数**承载。

    返回**错误清单**（空清单 = 这次提交把用户的要求都承载住了）。
    每条错误的形状与试做错误一致：``step`` / ``op`` / ``target`` /
    ``constraint`` / ``reason`` / ``message``。

    ``kinds`` 限定要核对的**要求类型**：提交层没有当前状态，只核对
    ``presence``；试做层知道当前定义，连 ``precision`` 一起核对。

    ``current_precision(op, params)`` 给出「这个目标当前已经是几位小数」，
    用来分辨「改成两位小数」（要写参数）与「保持两位小数」（不用写）。
    """
    text = str(user_text or "")
    if not text.strip():
        return []
    errors: list[dict[str, Any]] = []
    for requirement in INTENT_REQUIREMENTS:
        if kinds is not None and requirement.kind not in kinds:
            continue
        if not all(_hits(text, group) for group in requirement.keyword_groups):
            continue
        matched = _matched_steps(steps, requirement)
        satisfied = False
        missing = ""
        if requirement.kind == KIND_PRECISION:
            for _op, params, _where, target in matched:
                scope = (
                    params.get(requirement.precision_path)
                    if requirement.precision_path
                    else params
                )
                if _has_precision(scope, requirement.precision):
                    satisfied = True
                    break
                if current_precision is not None:
                    already = current_precision(_op, params, target)
                    if requirement.precision in already:
                        satisfied = True
                        break
            missing = f"precision={requirement.precision}"
        else:
            for _op, params, _where, _target in matched:
                if all(
                    _param_filled(params, name) for name in requirement.required_params
                ):
                    satisfied = True
                    break
            missing = "、".join(
                name
                for name in requirement.required_params
                if not any(_param_filled(item[1], name) for item in matched)
            )
        if satisfied:
            continue
        if matched:
            where = matched[0][2]
            constraint = (
                f"{requirement.op} 的 {requirement.precision_path or '参数'} "
                f"必须带上 {missing}"
                if requirement.kind == KIND_PRECISION
                else f"{requirement.op} 必须带上 {missing}"
            )
            message = (
                f"用户要求「{requirement.user_phrase}」，"
                f"但这次提交的 {requirement.op}（{where}）里"
                f"{missing} 没填 —— {requirement.guidance}"
                f"请补上 {requirement.param_location} = {requirement.example}，"
                f"改正 operations 后再次调用 submit_edit_plan。"
            )
        elif requirement.op_required:
            where = ""
            constraint = f"这类要求必须由 {requirement.op} 承载"
            message = (
                f"用户要求「{requirement.user_phrase}」，"
                f"但这次提交的清单里没有 {requirement.op} —— "
                f"用别的能力改不到这件事。{requirement.guidance}"
                f"请改用 {requirement.op}，并写上 "
                f"{requirement.param_location} = {requirement.example}"
                f"（能力名与参数见本轮下发的「能力总目录」），"
                f"改正 operations 后再次调用 submit_edit_plan。"
            )
        else:
            continue
        errors.append(
            {
                "step": None,
                "op": requirement.op,
                "target": where,
                "constraint": constraint,
                "reason": "intent_param_missing",
                "message": message,
            }
        )
    return errors


__all__ = [
    "IntentRequirement",
    "INTENT_REQUIREMENTS",
    "KIND_PRESENCE",
    "KIND_PRECISION",
    "check_intent_requirements",
]
