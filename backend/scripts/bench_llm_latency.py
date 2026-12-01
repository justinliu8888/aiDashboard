"""LLM 延迟压测：智谱 BigModel，用后端真实业务提示词。

测的是后端最慢的那一步——「方案设计」阶段：8.5KB 的 report_plan.md 系统提示词
+ 一轮用户需求，输出结构化 JSON。指标：

    TTFT      首字延迟（用户从发出请求到看到第一个字）
    总耗时    整段完成（后端目前是非流式，用户实际等的就是它）
    JSON 合规 输出能否解析成合法 plan_candidate（结构化修复重试的触发条件）

配置读取顺序与应用一致：环境变量 > backend/.env > 代码默认
（ZHIPU_BASE_URL=https://open.bigmodel.cn/api/paas/v4，ZHIPU_MODEL=glm-5.3-flash）。
请求体与应用相同：temperature 用 LLM_TEMPERATURE，思考强度设为 max。

用法：
    cd backend
    python3 scripts/bench_llm_latency.py --rounds 3

依赖：只用标准库。凭据从 backend/.env 与环境变量读取，不打印。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_PROMPT_PATH = _BACKEND_DIR / "app" / "agents" / "prompts" / "report_plan.md"

# 真实用户请求（覆盖指标卡 / 对比图 / 表格三种板块 + 排除项 + 粒度）
_USER_MESSAGE = (
    "帮我做一份 PUE 专题报表，时间范围最近 7 天，粒度按天，"
    "要一个 PUE 总览指标卡、一个各机房 PUE 对比柱状图，再加一个当前告警列表表格，"
    "表格要有设备名称、告警级别、发生时间三列。不要设备耗电排名。"
)


def _load_env() -> dict[str, str]:
    """读取 backend/.env（不覆盖已存在的环境变量），与应用的 dotenv 行为一致。"""
    env: dict[str, str] = {}
    env_file = _BACKEND_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


_ENV = _load_env()


def _cfg(name: str, default: str = "") -> str:
    return os.environ.get(name) or _ENV.get(name, default)


def _stream_openai(
    base_url: str,
    api_key: str,
    model: str,
    system: str,
    user: str,
    timeout: float,
    extra: dict | None = None,
    temperature: float = 0.2,
) -> tuple[int, int, str]:
    """OpenAI 兼容协议（智谱 BigModel）。返回 (ttft_ms, total_ms, text)。"""
    url = f"{base_url.rstrip('/')}/chat/completions"
    body = {
        "model": model,
        "temperature": temperature,
        "max_tokens": 8000,
        "stream": True,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if extra:
        body.update(extra)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    t0 = time.perf_counter()
    ttft = -1
    chunks: list[str] = []
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue
            choices = data.get("choices") or []
            if not choices:
                continue
            text = (choices[0].get("delta") or {}).get("content")
            if text:
                if ttft < 0:
                    ttft = round((time.perf_counter() - t0) * 1000)
                chunks.append(text)
    return ttft, round((time.perf_counter() - t0) * 1000), "".join(chunks)


# --------------------------------------------------------------------------
# 方案契约检查（复刻 app/schemas/report_plan.py 的关键硬规则）
# --------------------------------------------------------------------------

_COMPONENT_TYPES = {"metric_card", "line_chart", "bar_chart", "pie_chart", "table", "text"}
_DISPLAY_INTENTS = {"total", "trend", "comparison", "composition", "records"}


def _strip_thinking(text: str) -> tuple[str, bool]:
    """剥掉内联的 <think>...</think>。返回 (干净文本, 是否含思考)。

    应用请求里已用 extra_body 显式关思考；这里保留剥离逻辑，
    用于在供应商行为变化时**发现**内联思考，而不是依赖它。
    """
    had = "<think>" in text or "</think>" in text
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip(), had


def _check_contract(text: str) -> list[str]:
    """返回契约问题列表；空列表表示通过。"""
    issues: list[str] = []
    body, _ = _strip_thinking(text)
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", body, flags=re.M).strip()
    try:
        obj = json.loads(body)
    except Exception:  # noqa: BLE001
        return ["输出不是合法 JSON"]
    if not isinstance(obj, dict):
        return ["顶层不是对象"]
    if obj.get("kind") != "plan_candidate":
        issues.append(f"kind={obj.get('kind')!r}（期望 plan_candidate）")
    candidate = obj.get("candidate")
    if not isinstance(candidate, dict):
        issues.append("candidate 缺失或不是对象")
        return issues
    sections = candidate.get("sections")
    if not isinstance(sections, list) or not sections:
        issues.append("sections 缺失或为空")
        sections = []
    for i, section in enumerate(sections):
        component = section.get("componentType")
        if component not in _COMPONENT_TYPES:
            issues.append(f"sections[{i}].componentType 非法={component!r}")
        if component == "text":
            if section.get("displayIntent"):
                issues.append(f"sections[{i}] 是 text 却带 displayIntent")
        elif section.get("displayIntent") not in _DISPLAY_INTENTS:
            issues.append(f"sections[{i}].displayIntent 非法={section.get('displayIntent')!r}")
        if component == "table":
            columns = section.get("columns")
            if not isinstance(columns, list) or not columns:
                issues.append(f"sections[{i}] 是 table 但没有 columns")
            elif not all(isinstance(c, dict) and c.get("label") for c in columns):
                issues.append(f"sections[{i}] 的 columns 缺 label")
        if not section.get("title"):
            issues.append(f"sections[{i}] 缺 title")
        if not section.get("metricIntents"):
            issues.append(f"sections[{i}] 缺 metricIntents")
    requirements = candidate.get("requirements")
    if not isinstance(requirements, dict) or not isinstance(requirements.get("metrics"), list):
        issues.append("requirements.metrics 缺失或不是数组")
    for field in ("assumptions", "suggestions", "referenceTemplates"):
        if not isinstance(candidate.get(field), list):
            issues.append(f"{field} 缺失或不是数组")
    return issues


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------


def _bench(label: str, call, rounds: int, timeout: float) -> None:
    ttfts: list[int] = []
    totals: list[int] = []
    lengths: list[int] = []
    ok_count = 0
    think_count = 0
    for _ in range(rounds):
        try:
            ttft, total, text = call()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            print(f"{label:<26} HTTP {exc.code}: {detail}")
            return
        except Exception as exc:  # noqa: BLE001
            print(f"{label:<26} {type(exc).__name__}: {exc}")
            return
        ttfts.append(ttft)
        totals.append(total)
        lengths.append(len(text))
        if "<think>" in text:
            think_count += 1
        issues = _check_contract(text)
        if not issues:
            ok_count += 1
        else:
            print(f"    契约问题：{issues[:3]}")
    rng = f"{min(totals) / 1000:.1f}-{max(totals) / 1000:.1f}s"
    print(
        f"{label:<26} 首字 {statistics.median(ttfts) / 1000:>6.1f}s | "
        f"总耗时 {statistics.median(totals) / 1000:>6.1f}s | "
        f"区间 {rng:>13} | 字符 {statistics.median(lengths):>5.0f} | "
        f"契约合规 {ok_count}/{len(totals)}"
        + (f" | 含内联思考 {think_count}/{len(totals)}" if think_count else "")
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="LLM 延迟压测（智谱 BigModel）")
    parser.add_argument("--rounds", type=int, default=3, help="跑几轮（默认 3）")
    parser.add_argument("--timeout", type=float, default=180.0, help="单次请求超时秒数")
    args = parser.parse_args()

    api_key = _cfg("ZHIPU_API_KEY") or _cfg("LLM_API_KEY")
    if not api_key:
        print("跳过：ZHIPU_API_KEY 未配置（backend/.env 或环境变量）")
        print("  用法：ZHIPU_API_KEY=你的key python3 scripts/bench_llm_latency.py")
        return 1
    base_url = _cfg("LLM_BASE_URL") or _cfg(
        "ZHIPU_BASE_URL", "https://open.bigmodel.cn/api/paas/v4"
    )
    model = _cfg("LLM_MODEL") or _cfg("ZHIPU_MODEL", "glm-5.3-flash")
    temperature = float(_cfg("LLM_TEMPERATURE", "0.2") or "0.2")
    extra = {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}

    system = _PROMPT_PATH.read_text(encoding="utf-8")
    user = _USER_MESSAGE
    print(f"提示词：{_PROMPT_PATH.name}（{len(system)} 字符），{args.rounds} 轮")
    print(f"模型：{model} @ {base_url}（temperature={temperature}，reasoning_effort=max）\n")

    _bench(
        f"智谱 {model}",
        lambda: _stream_openai(
            base_url, api_key, model, system, user, args.timeout, extra, temperature
        ),
        args.rounds,
        args.timeout,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
