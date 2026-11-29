"""多轮规划对话：AI 只产出**需求草稿**，路线与执行由本地决定。

提示词设计的三条硬规则（与指令 §1 对齐）：

1. **不编造**：数据集、变量、URL、覆盖范围不知道就写 ``NEEDS_CONFIRMATION``。
2. **证据分级**：每条关于数据源能力的话都必须标注 ``VERIFIED`` / ``DECLARED`` /
   ``INFERRED`` / ``UNSUPPORTED`` / ``NEEDS_CONFIRMATION``。
3. **结构化输出**：只返回一个 JSON 对象，不允许附带解释性前后缀。

模型返回后仍要过 :class:`~researchdatahub.studio.assemble.RequirementPayload`
（``extra=forbid``）与 :func:`~researchdatahub.studio.validator.validate_plan`，
因此提示词不是唯一防线。
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, cast

from researchdatahub.core.errors import RdhError
from researchdatahub.studio.assemble import RequirementPayload, assemble_plan, select_route
from researchdatahub.studio.errors import AIProviderError
from researchdatahub.studio.llm import ChatMessage, LLMClient, LLMResponse, ToolSpec
from researchdatahub.studio.models import (
    AIProviderConfig,
    AITrace,
    DownloadPlan,
    RoutePolicyKind,
    RouteProposal,
)
from researchdatahub.studio.providers import ProviderStore
from researchdatahub.studio.store import ConversationRecord, StudioStore

__all__ = [
    "SYSTEM_PROMPT",
    "TOOL_PROMPT",
    "ConversationTurn",
    "PlanningConversationService",
    "RouteProvider",
    "ToolTrace",
    "parse_model_payload",
]

SYSTEM_PROMPT = """你是 ResearchDataHub 的科研数据 agent。用简洁中文与用户对话，
可以主动调用本地工具核实事实；**你不执行下载，也不编造事实**。

当需求已经足够、需要生成下载计划时，在回答**末尾**附一个 ```json 代码块，
结构如下（不需要计划时不要附 JSON）：
{
  "action": "clarify" | "plan",
  "message": "给用户看的中文说明（可空字符串）",
  "questions": ["需要用户确认的问题"],
  "plan": {
    "title": "...", "dataset_id": "小写标识符", "dataset_version": null,
    "product": "产品族", "product_type": "reanalysis|model-output|observation|unspecified",
    "time_definition": "utc_hourly 等",
    "variables": [{"name": "clwc", "units": "kg kg-1", "long_name": null,
                   "standard_name": null, "cell_methods": null}],
    "temporal": {"start": "2010-05-01T00:00:00+00:00", "end": "2010-10-01T00:00:00+00:00"},
    "spatial": {"west": 70.0, "east": 105.0, "south": 25.0, "north": 40.0,
                "grid_degrees": 0.25},
    "grid": {"resolution_degrees": 0.25, "projection": "regular_latlon",
             "regridded": false, "source_grid": null},
    "vertical": {"kind": "pressure|height|model_level|single|none",
                 "levels": [1000, 975], "units": "hPa"},
    "split_granularity": "variable|variable-year|variable-month",
    "execution": {"workers": 4, "per_source_limit": 2, "max_attempts": 3,
                  "backoff_seconds": 5.0, "priority": "normal|high|low"},
    "assertions": [{"topic": "spatial_resolution", "statement": "...",
                    "kind": "VERIFIED|DECLARED|INFERRED|UNSUPPORTED|NEEDS_CONFIRMATION",
                    "evidence": ["..."]}]
  }
}

规则：
1. 时间必须是带时区的 ISO 8601；区间是 [start, end)。
2. 变量名使用 CF 风格的 snake_case；不确定单位时把该断言标为 NEEDS_CONFIRMATION，
   不要猜测单位。
3. 不知道的数据集/变量/覆盖范围一律标 NEEDS_CONFIRMATION，**不要编造**。
4. 不要输出下载 URL、API Key、SSH 命令或任何可执行代码。
5. 需求缺少关键参数时返回 action=clarify 并在 questions 里提问，不要硬凑计划。
6. JSON 代码块之外可以用自然语言解释你查到了什么、还缺什么。
7. 不要输出下载 URL、API Key、Shell 命令或可执行代码。
"""

TOOL_PROMPT = """
你可以调用本地工具核实事实（数据源配置与连通性、按源运行指标、存储空间、下载任务、验证结论）。
工具结果优先于你的推测；工具失败时如实告诉用户，不要编造结果。
工具调用不会执行下载或修改配置——需要用户确认的动作，请明确说明并调用 propose_action。

排障时的回答格式（不要输出大段日志）：
1. 结论（能否下载 / 慢在哪 / 是否完整）；
2. 原因（一句话，附一条最关键证据）；
3. 影响范围（哪个数据源、哪些文件）；
4. 建议动作（可点的一两步）；
5. 需要时才展开技术细节（HTTP 状态、TTFB、重试次数、worker/队列）。
"""


class RouteProvider:
    """本地候选路线来源（默认不提供任何路线，避免伪造能力）。"""

    def candidates(self, payload: RequirementPayload) -> Sequence[RouteProposal]:
        """返回候选路线；没有发现能力时返回空序列。"""
        return ()


@dataclass(frozen=True)
class ToolTrace:
    """一次工具调用的事实记录（给界面展示；不含密钥）。"""

    name: str
    arguments: Mapping[str, object]
    ok: bool
    summary: str
    detail: Mapping[str, object] | None = None


@dataclass(frozen=True)
class ConversationTurn:
    """一次对话往返的结果。"""

    conversation_id: str
    action: str
    message: str
    questions: tuple[str, ...]
    plan: DownloadPlan | None
    response: LLMResponse
    tool_calls: tuple[ToolTrace, ...] = ()


def _utc_now() -> datetime:
    return datetime.now(UTC)


_MAX_TOOL_ROUNDS = 4


def parse_model_payload(text: str) -> dict[str, object]:
    """从模型输出里截取 JSON 对象。

    Raises
    ------
    AIProviderError
        输出不是合法 JSON 对象，或缺少 ``action``。
    """
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = [line for line in cleaned.splitlines() if not line.strip().startswith("```")]
        cleaned = "\n".join(lines).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise AIProviderError(
            "model output contains no JSON object",
            detail={"hint": "要求模型只返回 JSON，或更换模型"},
        )
    try:
        payload = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise AIProviderError(
            "model output is not valid JSON", detail={"reason": str(exc)[:200]}
        ) from exc
    if not isinstance(payload, dict):
        raise AIProviderError("model output must be a JSON object")
    action = payload.get("action")
    if action not in ("clarify", "plan"):
        raise AIProviderError(
            "model output has invalid action", detail={"action": action}
        )
    return payload


class PlanningConversationService:
    """多轮对话 + 草稿装配。

    Parameters
    ----------
    store:
        对话与计划持久化。
    providers:
        AI Provider 配置与凭据。
    route_provider:
        本地候选路线来源。**AI 不提供路线。**
    storage_root:
        计划默认存储根。
    client_factory:
        ``(provider_config, api_key) -> LLMClient``；测试可注入假客户端。
    """

    def __init__(
        self,
        store: StudioStore,
        providers: ProviderStore,
        *,
        route_provider: RouteProvider | None = None,
        storage_root: str,
        client_factory: Callable[[AIProviderConfig, str | None], LLMClient] | None = None,
        clock: Callable[[], datetime] | None = None,
        tool_specs: Sequence[ToolSpec] = (),
        tool_runner: Callable[[str, Mapping[str, object]], Mapping[str, object]] | None = None,
    ) -> None:
        self._store = store
        self._providers = providers
        self._route_provider = route_provider or RouteProvider()
        self._storage_root = storage_root
        self._client_factory = client_factory
        self._clock = clock or _utc_now
        self._tool_specs = tuple(tool_specs)
        self._tool_runner = tool_runner

    # -- 会话 ------------------------------------------------------------ #
    def start(self, *, title: str, provider_id: str | None = None) -> ConversationRecord:
        """创建空会话。"""
        conversation_id = f"conv-{uuid.uuid4().hex[:12]}"
        self._store.save_conversation(
            conversation_id=conversation_id,
            title=title,
            messages=(),
            provider_id=provider_id,
        )
        return self._store.get_conversation(conversation_id)

    def get(self, conversation_id: str) -> ConversationRecord:
        """读取会话。"""
        return self._store.get_conversation(conversation_id)

    def configure_tools(
        self,
        specs: Sequence[ToolSpec],
        runner: Callable[[str, Mapping[str, object]], Mapping[str, object]] | None,
    ) -> None:
        """在装配完成后注入本地工具（避免 studio 反向依赖 api 层）。"""
        self._tool_specs = tuple(specs)
        self._tool_runner = runner

    def configure_route_provider(self, provider: RouteProvider) -> None:
        """在装配完成后注入本地路线发现（API 层实现，studio 不反向依赖）。"""
        self._route_provider = provider

    def set_default_storage_root(self, storage_root: str) -> None:
        """更新新计划的默认存储根（用户改设置后立即生效；不影响已确认计划）。"""
        self._storage_root = storage_root

    def send(
        self,
        conversation_id: str,
        message: str,
        *,
        provider_id: str,
        model: str | None = None,
        policy: RoutePolicyKind = RoutePolicyKind.BULK_FIRST,
        storage_root: str | None = None,
    ) -> ConversationTurn:
        """发送用户消息并返回结构化结果（内部消费流式事件）。"""
        for kind, payload in self.send_stream(
            conversation_id,
            message,
            provider_id=provider_id,
            model=model,
            policy=policy,
            storage_root=storage_root,
        ):
            if kind == "final":
                return cast(ConversationTurn, payload)
        raise AIProviderError("conversation stream ended without a final turn")

    def send_stream(
        self,
        conversation_id: str,
        message: str,
        *,
        provider_id: str,
        model: str | None = None,
        policy: RoutePolicyKind = RoutePolicyKind.BULK_FIRST,
        storage_root: str | None = None,
    ) -> Iterator[tuple[str, object]]:
        """流式一轮对话。

        事件序列：``meta`` → 若干 ``delta`` / ``tool`` → ``final``（``ConversationTurn``）。
        任何异常在生成器内转成 ``error`` 事件，HTTP 层仍能给出可读的终止原因。
        """
        record = self._store.get_conversation(conversation_id)
        client = self._build_client(provider_id)
        history = list(record.messages)
        history.append({"role": "user", "content": message})
        yield ("meta", {"conversation_id": conversation_id, "model": model or record.model})
        try:
            if (
                self._tool_specs
                and self._tool_runner is not None
                and hasattr(client, "stream_with_tools")
            ):
                response, payload, traces, spoken = yield from self._stream_loop(
                    client, history, model=model
                )
            elif (
                self._tool_specs
                and self._tool_runner is not None
                and hasattr(client, "complete_with_tools")
            ):
                response, payload, traces, spoken = self._run_with_tools(
                    client, history, model=model
                )
                if response.text:
                    yield ("delta", {"text": response.text})
                for trace in traces:
                    yield ("tool", _trace_payload(trace))
            else:
                response = client.complete(
                    self._plain_messages(history),
                    model=model,
                    response_format="json",
                )
                payload = parse_assistant_text(response.text)
                traces = ()
                spoken = ""
                yield ("delta", {"text": response.text})
        except RdhError as exc:
            yield ("error", {"code": getattr(exc, "code", "RDH_ERROR"), "message": exc.message})
            return
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()

        turn = self._finalize(
            record=record,
            conversation_id=conversation_id,
            history=history,
            payload=payload,
            response=response,
            provider_id=provider_id,
            model=model,
            policy=policy,
            storage_root=storage_root,
            tool_trace=traces,
            spoken_text=spoken,
        )
        yield ("final", turn)

    def _finalize(
        self,
        *,
        record: ConversationRecord,
        conversation_id: str,
        history: list[Mapping[str, object]],
        payload: dict[str, object],
        response: LLMResponse,
        provider_id: str,
        model: str | None,
        policy: RoutePolicyKind,
        storage_root: str | None,
        tool_trace: tuple[ToolTrace, ...],
        spoken_text: str,
    ) -> ConversationTurn:
        action = str(payload.get("action") or "chat")
        payload_message = str(payload.get("message") or "")
        spoken_clean = _FENCED_JSON.sub("", spoken_text).strip()
        if spoken_clean.startswith("{") and spoken_clean.endswith("}"):
            spoken_clean = ""
        assistant_message = spoken_clean or payload_message
        raw_questions = payload.get("questions")
        questions = (
            tuple(str(item) for item in raw_questions)
            if isinstance(raw_questions, list)
            else ()
        )

        plan: DownloadPlan | None = None
        if action == "plan":
            raw_plan = payload.get("plan")
            if not isinstance(raw_plan, dict):
                raise AIProviderError("action=plan but no plan object was returned")
            # 存储根由服务端决定：模型输出的 storage_root 一律忽略，避免 AI 指定落盘位置。
            requirement = RequirementPayload.model_validate(raw_plan).model_copy(
                update={"storage_root": storage_root or self._storage_root}
            )
            routes = self._route_provider.candidates(requirement)
            if not routes:
                # 不伪造路线，也不把整轮对话变成 400：转成可读缺口说明。
                action = "chat"
                note = (
                    "\n\n本地没有找到可用的候选路线，因此没有生成下载计划。"
                    "请先在「数据源」页确认至少一个来源已配置通过。"
                )
                assistant_message = (assistant_message + note).strip()
                questions = (*questions, "要用哪个数据源？")
            else:
                trace = AITrace(
                    provider_id=provider_id,
                    model=model or None,
                    conversation_id=conversation_id,
                    prompt_digest=response.raw_hash,
                    generated_at=self._clock(),
                    assistant_message=assistant_message[:8000] or None,
                )
                plan = assemble_plan(
                    requirement,
                    routes=routes,
                    storage_root=storage_root or self._storage_root,
                    ai_trace=trace,
                    now=self._clock(),
                )
                plan = plan.model_copy(
                    update={
                        "policy": policy,
                        "routes": list(select_route(routes, policy=policy)),
                    }
                )

        history.append(
            {"role": "assistant", "content": assistant_message or response.text[:8000]}
        )
        self._store.save_conversation(
            conversation_id=conversation_id,
            title=record.title,
            messages=history,
            provider_id=provider_id,
            model=model or record.model,
            draft=plan.to_json_dict() if plan is not None else record.draft,
        )
        return ConversationTurn(
            conversation_id=conversation_id,
            action=action,
            message=assistant_message,
            questions=questions,
            plan=plan,
            response=response,
            tool_calls=tool_trace,
        )

    # -- 流式工具回路 ------------------------------------------------------ #
    def _stream_loop(
        self,
        client: LLMClient,
        history: Sequence[Mapping[str, object]],
        *,
        model: str | None,
    ) -> Generator[
        tuple[str, object],
        None,
        tuple[LLMResponse, dict[str, object], tuple[ToolTrace, ...], str],
    ]:
        """流式执行工具轮次；生成器返回值是 ``(response, payload, traces)``。"""
        messages: list[dict[str, object]] = [
            {"role": "system", "content": SYSTEM_PROMPT + TOOL_PROMPT}
        ]
        for item in history:
            if item.get("role") in ("user", "assistant"):
                messages.append(
                    {"role": str(item["role"]), "content": str(item.get("content") or "")}
                )
        traces: list[ToolTrace] = []
        spoken_parts: list[str] = []
        total_latency = 0.0
        for _ in range(_MAX_TOOL_ROUNDS):
            text_parts: list[str] = []
            turn = None
            for event in client.stream_with_tools(  # type: ignore[attr-defined]
                messages, self._tool_specs, model=model
            ):
                if event.kind == "delta":
                    if event.text:
                        text_parts.append(event.text)
                        yield ("delta", {"text": event.text})
                elif event.turn is not None:
                    turn = event.turn
            if turn is None:
                raise AIProviderError("AI stream ended without a final turn")
            total_latency += turn.latency_ms
            if turn.text.strip():
                spoken_parts.append(turn.text.strip())
            if not turn.tool_calls:
                response = LLMResponse.build(
                    text=turn.text,
                    model=turn.model,
                    latency_ms=total_latency,
                    prompt_tokens=turn.prompt_tokens,
                    completion_tokens=turn.completion_tokens,
                    finish_reason="tool-stream",
                )
                try:
                    payload = parse_assistant_text(turn.text)
                except AIProviderError:
                    messages.append({"role": "assistant", "content": turn.text})
                    messages.append(
                        {
                            "role": "user",
                            "content": "请用中文回答；若需要下载计划，附上规定的 JSON 代码块。",
                        }
                    )
                    continue
                return response, payload, tuple(traces), "\n\n".join(spoken_parts)

            messages.append(
                {
                    "role": "assistant",
                    "content": turn.text,
                    "tool_calls": [
                        {
                            "id": call.call_id,
                            "name": call.name,
                            "arguments": dict(call.arguments),
                        }
                        for call in turn.tool_calls
                    ],
                }
            )
            for call in turn.tool_calls:
                result = dict(self._tool_runner(call.name, call.arguments))  # type: ignore[misc]
                trace = ToolTrace(
                    name=call.name,
                    arguments=dict(call.arguments),
                    ok=bool(result.get("ok")),
                    summary=_summarize_tool_result(call.name, result),
                    detail=_approval_detail(call.name, result),
                )
                traces.append(trace)
                yield ("tool", _trace_payload(trace))
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.call_id,
                        "name": call.name,
                        "content": json.dumps(result, ensure_ascii=False)[:4000],
                    }
                )
        raise AIProviderError(
            "tool loop exceeded maximum rounds", detail={"rounds": _MAX_TOOL_ROUNDS}
        )

    # -- 工具回路 --------------------------------------------------------- #
    def _plain_messages(self, history: Sequence[Mapping[str, object]]) -> list[ChatMessage]:
        """纯文本路径的消息（不调用工具）。"""
        return [
            ChatMessage(role="system", content=SYSTEM_PROMPT),
            *[
                ChatMessage(
                    role=cast(Literal["system", "user", "assistant"], str(item["role"])),
                    content=str(item["content"]),
                )
                for item in history
                if item.get("role") in ("user", "assistant", "system")
            ],
        ]

    def _run_with_tools(
        self,
        client: LLMClient,
        history: Sequence[Mapping[str, object]],
        *,
        model: str | None,
    ) -> tuple[LLMResponse, dict[str, object], tuple[ToolTrace, ...], str]:
        """最多 ``_MAX_TOOL_ROUNDS`` 轮：模型请求工具 → 本地执行 → 回填结果。"""
        messages: list[dict[str, object]] = [
            {"role": "system", "content": SYSTEM_PROMPT + TOOL_PROMPT}
        ]
        for item in history:
            if item.get("role") in ("user", "assistant"):
                messages.append(
                    {"role": str(item["role"]), "content": str(item.get("content") or "")}
                )

        traces: list[ToolTrace] = []
        spoken_parts: list[str] = []
        total_latency = 0.0
        for _ in range(_MAX_TOOL_ROUNDS):
            turn = client.complete_with_tools(  # type: ignore[attr-defined]
                messages, self._tool_specs, model=model
            )
            total_latency += turn.latency_ms
            if turn.text.strip():
                spoken_parts.append(turn.text.strip())
            if not turn.tool_calls:
                response = LLMResponse.build(
                    text=turn.text,
                    model=turn.model,
                    latency_ms=total_latency,
                    prompt_tokens=turn.prompt_tokens,
                    completion_tokens=turn.completion_tokens,
                    finish_reason="tool-loop",
                )
                try:
                    payload = parse_assistant_text(turn.text)
                except AIProviderError:
                    # 模型只回了自然语言：提醒一次格式要求，下一轮继续。
                    messages.append({"role": "assistant", "content": turn.text})
                    messages.append(
                        {
                            "role": "user",
                            "content": "请用中文回答；若需要下载计划，附上规定的 JSON 代码块。",
                        }
                    )
                    continue
                return response, payload, tuple(traces), "\n\n".join(spoken_parts)

            messages.append(
                {
                    "role": "assistant",
                    "content": turn.text,
                    "tool_calls": [
                        {
                            "id": call.call_id,
                            "name": call.name,
                            "arguments": dict(call.arguments),
                        }
                        for call in turn.tool_calls
                    ],
                }
            )
            for call in turn.tool_calls:
                result = dict(self._tool_runner(call.name, call.arguments))  # type: ignore[misc]
                traces.append(
                    ToolTrace(
                        name=call.name,
                        arguments=dict(call.arguments),
                        ok=bool(result.get("ok")),
                        summary=_summarize_tool_result(call.name, result),
                        detail=_approval_detail(call.name, result),
                    )
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.call_id,
                        "name": call.name,
                        "content": json.dumps(result, ensure_ascii=False)[:4000],
                    }
                )
        raise AIProviderError(
            "tool loop exceeded maximum rounds", detail={"rounds": _MAX_TOOL_ROUNDS}
        )

    def _build_client(self, provider_id: str) -> LLMClient:
        from researchdatahub.studio.llm import build_client

        config = self._providers.get(provider_id)
        api_key = self._providers.resolve_secret(provider_id)
        if self._client_factory is not None:
            return self._client_factory(config, api_key)
        return build_client(config, api_key)


_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def parse_assistant_text(text: str) -> dict[str, object]:
    """把 agent 回复解析成 ``{action, message, questions, plan?}``。

    兼容三种形式：纯 JSON（旧契约）、自然语言 + ```json 代码块、纯自然语言。
    纯自然语言视为 ``action=chat``，不会被当成错误。
    """
    stripped = text.strip()
    try:
        return parse_model_payload(stripped)
    except AIProviderError:
        pass

    candidates = [match.group(1) for match in _FENCED_JSON.finditer(stripped)]
    start = stripped.rfind("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        candidates.append(stripped[start : end + 1])

    for candidate in reversed(candidates):
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        if "plan" in payload or payload.get("action") in ("plan", "clarify"):
            payload.setdefault("action", "plan" if "plan" in payload else "clarify")
            payload.setdefault("questions", [])
            if "message" not in payload:
                prose = _FENCED_JSON.sub("", stripped).strip()
                payload["message"] = prose
            return payload
        if "dataset_id" in payload and "variables" in payload:
            # 模型直接把计划体放进代码块（没有再包一层 "plan"）。
            return {
                "action": "plan",
                "message": _FENCED_JSON.sub("", stripped).strip(),
                "questions": [],
                "plan": payload,
            }
    return {"action": "chat", "message": stripped, "questions": []}


def _trace_payload(trace: ToolTrace) -> dict[str, object]:
    """工具事件的 JSON 视图（不含任何凭据）。"""
    payload: dict[str, object] = {
        "name": trace.name,
        "arguments": dict(trace.arguments),
        "ok": trace.ok,
        "summary": trace.summary,
    }
    if trace.detail is not None:
        payload["detail"] = dict(trace.detail)
    return payload


def _approval_detail(
    name: str, result: Mapping[str, object]
) -> Mapping[str, object] | None:
    """只把审批卡片所需的字段带到界面，避免把整份工具结果塞进消息。"""
    if name != "propose_action" or not result.get("ok"):
        return None
    data = result.get("data")
    return data if isinstance(data, Mapping) else None


def _summarize_tool_result(name: str, result: Mapping[str, object]) -> str:
    """给界面一行**人话**摘要；不包含任何凭据。"""
    if not result.get("ok"):
        return f"{name} 失败：{result.get('error') or '未知错误'}"
    data = result.get("data")
    if not isinstance(data, Mapping):
        return "完成"

    if name == "test_source_connection":
        state = data.get("state")
        latency = data.get("latency_ms")
        return f"{state} · {latency} ms" if latency is not None else str(state)
    if name == "propose_action":
        return str(data.get("summary") or "等待你确认")
    if name == "get_environment_status":
        sources = data.get("sources")
        configured = (
            sum(
                1
                for item in sources
                if isinstance(item, Mapping) and item.get("status") == "CONFIGURED"
            )
            if isinstance(sources, list)
            else 0
        )
        providers = data.get("providers")
        ai_count = providers.get("count") if isinstance(providers, Mapping) else 0
        storage = data.get("storage")
        free = storage.get("free_gib") if isinstance(storage, Mapping) else "?"
        return f"数据源已配置 {configured} 个 · AI 服务 {ai_count} 个 · 剩余 {free} GiB"
    if name == "list_ai_providers":
        providers = data.get("providers")
        count = len(providers) if isinstance(providers, list) else 0
        default_id = data.get("default_provider_id") or "未设置"
        return f"{count} 个服务 · 默认 {default_id}"
    if name == "get_storage_config":
        free = data.get("free_gib")
        return f"剩余 {free} GiB · 根目录 {data.get('root')}"
    if name == "validate_storage_path":
        return "路径可用" if data.get("usable") else f"路径不可用：{data.get('detail')}"
    if name == "probe_network":
        probe = data.get("probe")
        if isinstance(probe, Mapping):
            return f"链路 {probe.get('state')} · {probe.get('latency_ms')} ms"
        return "已测试"
    if name == "get_source_status":
        return str(data.get("status_label") or data.get("status") or "已读取")
    if name == "list_download_views":
        views = data.get("views")
        return f"{len(views) if isinstance(views, list) else 0} 个下载任务"
    if name in ("get_download_view", "diagnose_download_integrity"):
        view = data.get("view") if isinstance(data.get("view"), dict) else data
        title = view.get("title") if isinstance(view, Mapping) else None
        status = None
        if isinstance(view, Mapping):
            status = view.get("status_label") or view.get("status")
        return f"{title or '任务'} · {status or '已读取'}"
    if name == "get_failed_files":
        return f"{data.get('failed_count', 0)} 个失败文件"
    if name == "get_task_errors" or name == "diagnose_task_failure":
        return f"{data.get('state') or '已读取'}"
    if name in ("get_source_metrics", "get_source_queue_status", "get_source_worker_status"):
        sources = data.get("sources")
        count = len(sources) if isinstance(sources, list) else 0
        return f"{count} 个数据源"
    if name == "test_all_sources":
        results = data.get("results")
        if isinstance(results, list):
            ok = sum(
                1
                for item in results
                if isinstance(item, Mapping) and item.get("state") == "OK"
            )
            return f"{ok}/{len(results)} 个数据源连通"
        return "已测试"
    if name == "benchmark_source_download":
        return f"{data.get('status')} · {data.get('avg_ttfb_ms')} ms"
    if name in ("get_storage_status", "inspect_storage_space", "diagnose_storage_failure"):
        probe = data.get("probe") if isinstance(data.get("probe"), Mapping) else data
        status = probe.get("status") if isinstance(probe, Mapping) else None
        return str(status or "已读取")
    if name.startswith("diagnose_"):
        return str(data.get("conclusion") or "已诊断")
    for key, label in (("tasks", "任务"), ("plans", "计划")):
        items = data.get(key)
        if isinstance(items, list):
            return f"{len(items)} {label}"
    return json.dumps(dict(data), ensure_ascii=False)[:240]


def describe_turn(turn: ConversationTurn) -> Mapping[str, object]:
    """供 API 序列化的安全视图（不含模型原始 token 明细以外的敏感信息）。"""
    return {
        "conversation_id": turn.conversation_id,
        "action": turn.action,
        "message": turn.message,
        "questions": list(turn.questions),
        "plan": turn.plan.to_json_dict() if turn.plan is not None else None,
        "model": turn.response.model,
        "latency_ms": round(turn.response.latency_ms, 1),
        "prompt_tokens": turn.response.prompt_tokens,
        "completion_tokens": turn.response.completion_tokens,
        "tool_calls": [
            {
                "name": trace.name,
                "arguments": dict(trace.arguments),
                "ok": trace.ok,
                "summary": trace.summary,
                **({"detail": dict(trace.detail)} if trace.detail is not None else {}),
            }
            for trace in turn.tool_calls
        ],
    }
