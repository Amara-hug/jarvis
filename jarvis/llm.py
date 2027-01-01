"""LLM client wrapper — DeepSeek API (OpenAI-compatible)."""

import json
import logging
from time import monotonic

from jarvis.config import ConfigError, config

logger = logging.getLogger(__name__)

BACKGROUND_TOKENS = 1024
# Thinking produces no text. Report progress well within the server's idle limit.
THINKING_NOTICE_SECONDS = 5

_CUT_SHORT = {
    "length": "\n\n（内容较长，先说到这里。回复“继续”可以接着往下说。）",
    "content_filter": "\n\n（这部分内容无法继续生成。）",
    "insufficient_system_resource": "\n\n（模型服务繁忙，回复提前中断，请稍后重试。）",
}
_NO_ANSWER = "思考内容用完了本次的长度上限，没有来得及回答。请把问题拆小一些，或调大 JARVIS_MAX_OUTPUT_TOKENS。"


def finish_notice(reason: str | None, has_text: bool) -> str:
    """Tell the user when a reply stopped early instead of ending mid-sentence."""
    if reason == "length" and not has_text:
        return _NO_ANSWER
    notice = _CUT_SHORT.get(reason or "", "")
    return notice if has_text else notice.strip()


def friendly_error(exc: Exception) -> str:
    """Explain a failed request. Provider messages may quote the prompt, so never repeat them."""
    if isinstance(exc, ConfigError):
        return str(exc)
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__
    if isinstance(status, int):
        logger.warning("Model request failed: %s status=%s", name, status)
        if status in {401, 403}:
            return "DeepSeek 密钥无效或没有权限，请检查 .env 里的 DEEPSEEK_API_KEY。"
        if status == 402:
            return "DeepSeek 账户余额不足，充值后即可继续使用。"
        if status == 404:
            return "没有找到配置的模型或接口，请检查 JARVIS_CORE_MODEL 和 DEEPSEEK_BASE_URL。"
        if status == 429:
            return "请求太频繁了，请稍等片刻再试。"
        if status >= 500:
            return "DeepSeek 服务暂时繁忙，请稍后重试。"
        return "模型服务拒绝了这次请求，内容可能过长或无法处理。请换个说法，或清空对话后重试。"
    if "Timeout" in name:
        logger.warning("Model request timed out: %s", name)
        return "模型响应超时，请稍后重试。"
    if any(word in name for word in ("Connect", "Network", "Protocol", "ReadError")):
        logger.warning("Model connection failed: %s", name)
        return "无法连接 DeepSeek，请检查网络后重试。"
    if name == "APIError":  # The service gave up after the reply had started.
        logger.warning("Model request ended with an error event")
        return "模型服务中断了这次回复，请稍后重试。"
    logger.error("Reply failed", exc_info=exc)
    return "处理请求时出错，详情已写入 jarvis.log。"


def _options(background: bool = False) -> dict:
    """Output limit and thinking mode. Background calls are short and never need to think."""
    mode = "off" if background else config.THINKING
    limit = BACKGROUND_TOKENS if background else config.MAX_OUTPUT_TOKENS
    # Thinking counts towards the same limit, so leave room for the answer itself.
    options = {"max_tokens": limit if mode == "off" else limit * 4}
    if config.OFFICIAL_API:
        extra = {"thinking": {"type": "disabled" if mode == "off" else "enabled"}}
        if mode != "off":
            extra["reasoning_effort"] = mode
        options["extra_body"] = extra
    return options


def _log_usage(model: str, usage):
    """Shows in jarvis.log how much of a request was billed at the lower price for repeats."""
    if usage:
        logger.info("tokens model=%s input=%s repeated=%s output=%s", model, usage.prompt_tokens,
                    getattr(usage, "prompt_cache_hit_tokens", None), usage.completion_tokens)


class LLMClient:
    """封装 DeepSeek API 调用, 支持流式输出."""

    def __init__(self):
        self._client = None

    @property
    def client(self):
        if self._client is None:
            from openai import OpenAI  # lazy import for fast server startup
            config.validate()
            self._client = OpenAI(
                api_key=config.DEEPSEEK_API_KEY,
                base_url=config.DEEPSEEK_BASE_URL,
                timeout=config.LLM_TIMEOUT_SECONDS,
                max_retries=2,
            )
        return self._client

    def _stream(self, cancel_event, **request):
        """Run one streaming request.

        Yields ("text", token) and, while the model is thinking, an occasional
        ("thinking",). Ends with ("result", text, tool_calls, reasoning, reason)
        or ("cancelled",).
        """
        response = self.client.chat.completions.create(stream=True, **request)
        text = reasoning = ""
        reason = usage = None
        parts: dict[int, dict] = {}
        noticed = monotonic()
        try:
            for chunk in response:
                if cancel_event and cancel_event.is_set():
                    yield ("cancelled",)
                    return
                usage = getattr(chunk, "usage", None) or usage
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                reason = getattr(choice, "finish_reason", None) or reason
                delta = choice.delta
                thought = getattr(delta, "reasoning_content", None)
                if thought:
                    reasoning += thought
                    if monotonic() - noticed >= THINKING_NOTICE_SECONDS:
                        noticed = monotonic()
                        yield ("thinking",)
                if delta.content:
                    text += delta.content
                    yield ("text", delta.content)
                for tool_delta in (getattr(delta, "tool_calls", None) or []):
                    index = getattr(tool_delta, "index", 0) or 0
                    part = parts.setdefault(index, {"id": "", "name": "", "arguments": ""})
                    if getattr(tool_delta, "id", None):
                        part["id"] = tool_delta.id
                    function = getattr(tool_delta, "function", None)
                    if function:
                        part["name"] += getattr(function, "name", None) or ""
                        part["arguments"] += getattr(function, "arguments", None) or ""
        finally:
            try:
                response.close()
            except Exception:
                pass
        _log_usage(request["model"], usage)
        yield ("result", text, parts, reasoning, reason)

    def chat(self, system_prompt: str, messages: list[dict],
             model: str | None = None, cancel_event=None):
        """
        发送无工具的对话请求 (流式生成器).

        Args:
            system_prompt: 系统提示词 (Persona 定义)
            messages: 对话历史 [{"role": "user"|"assistant", "content": "..."}]
            model: 模型名, 默认 CORE_MODEL
        """
        if cancel_event and cancel_event.is_set():
            yield ("__cancelled__", "")
            return
        text = ""
        for item in self._stream(
            cancel_event, model=model or config.CORE_MODEL,
            messages=[{"role": "system", "content": system_prompt}, *messages], **_options(),
        ):
            if item[0] == "text":
                text += item[1]
                yield item[1]
            elif item[0] == "thinking":
                yield ("__status__", "thinking")
            elif item[0] == "cancelled":
                yield ("__cancelled__", text)
                return
            else:
                notice = finish_notice(item[4], bool(text.strip()))
                if notice:
                    text += notice
                    yield notice
        yield ("__done__", text)

    def chat_sync(self, system_prompt: str, messages: list[dict],
                  model: str | None = None, *, json_reply: bool = False) -> str:
        """同步对话 (非流式), 用于记忆提取等简短的后台任务."""
        options = _options(background=True)
        if json_reply and config.OFFICIAL_API:
            options["response_format"] = {"type": "json_object"}
        model = model or config.LIGHT_MODEL
        response = self.client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system_prompt}, *messages],
            stream=False, **options,
        )
        _log_usage(model, getattr(response, "usage", None))
        return response.choices[0].message.content or ""

    def chat_with_tools(self, system_prompt: str, messages: list[dict],
                         tools: list[dict], model: str | None = None,
                         cancel_event=None, request_id: str | None = None,
                         conversation_id: str = "default"):
        """Agent loop: stream an answer while letting the model call tools.

        The model may call tools repeatedly (up to config.MAX_TOOL_ROUNDS).
        Each round executes the requested tools, appends their results to the
        message history, and lets the model decide whether to call more tools
        or answer directly. When the loop exits — no tool requested, max rounds
        hit, repeated calls, token budget, or cancellation — a forced text-only
        request produces the final answer.

        After a result that may contain a stranger's text, such as a web page or
        the clipboard, every further action needs the user's confirmation.
        """
        from jarvis.memory.long_term import estimate_token_count
        from jarvis.tools import (
            SIDE_EFFECT_TOOLS,
            UNTRUSTED_TOOLS,
            create_tool_approval,
            execute_tool,
            tool_requires_approval,
            wait_for_tool_approval,
        )

        request = {"model": model or config.CORE_MODEL, **_options()}
        api_messages = [{"role": "system", "content": system_prompt}, *messages]

        def cancelled() -> bool:
            return bool(cancel_event and cancel_event.is_set())

        all_text = ""

        def first(token) -> str:
            """Put the answer on a new line after "我查一下" from an earlier round."""
            return "\n" + token if all_text and not all_text.endswith("\n") else token

        seen_calls: set[tuple] = set()
        previous_results: dict[tuple, dict] = {}
        untrusted = False
        max_rounds = config.MAX_TOOL_ROUNDS
        tool_tokens = 0

        for round_num in range(1, max_rounds + 1):
            if cancelled():
                yield ("__cancelled__", all_text)
                return
            # The history was already fitted to the context budget. Only stop
            # early when tool output, such as a long clipboard, keeps growing.
            if tool_tokens > config.MAX_CONTEXT_TOKENS * 0.85:
                break
            if round_num > 1:
                yield ("__round__", {"round": round_num, "max": max_rounds})
            yield ("__status__", "thinking")

            round_text = reasoning = ""
            reason = None
            started = False
            tool_call_parts: dict[int, dict] = {}
            for item in self._stream(cancel_event, messages=api_messages, tools=tools,
                                     tool_choice="auto", **request):
                if item[0] == "cancelled":
                    yield ("__cancelled__", all_text)
                    return
                if item[0] == "text":
                    token = item[1] if started else first(item[1])
                    started = True
                    all_text += token
                    yield token
                elif item[0] == "thinking":
                    yield ("__status__", "thinking")
                else:
                    _, round_text, tool_call_parts, reasoning, reason = item

            if cancelled():
                yield ("__cancelled__", all_text)
                return

            if not tool_call_parts:
                notice = finish_notice(reason, bool(all_text.strip()))
                if notice:
                    all_text += notice
                    yield notice
                yield ("__done__", all_text)
                return

            tool_calls = []
            for index in sorted(tool_call_parts):
                part = tool_call_parts[index]
                call_id = part["id"] or f"tool_{request_id or 'request'}_{round_num}_{index}"
                tool_calls.append({
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": part["name"],
                        "arguments": part["arguments"] or "{}",
                    },
                })

            assistant = {"role": "assistant", "content": round_text, "tool_calls": tool_calls}
            if reasoning:
                # DeepSeek requires the reasoning behind a tool call to be sent back.
                assistant["reasoning_content"] = reasoning
            api_messages.append(assistant)

            # Never feed screen data back into a tool-enabled request. A screen
            # call owns the rest of the turn, even if the model requested other tools.
            if any(call["function"]["name"] == "take_screenshot" for call in tool_calls):
                from jarvis.vision import ScreenTask, screen_reply
                yield from screen_reply(ScreenTask(), cancel_event, request_id or "chat", all_text)
                return

            all_repeated = True
            sources: list[dict] = []
            # The calls of this round were chosen before any of its results were read.
            confirm_actions = untrusted
            for tool_call in tool_calls:
                if cancelled():
                    yield ("__cancelled__", all_text)
                    return
                function = tool_call["function"]
                try:
                    args = json.loads(function["arguments"])
                    if not isinstance(args, dict):
                        args = {}
                except json.JSONDecodeError:
                    args = {}

                fingerprint = (
                    function["name"],
                    json.dumps(args, sort_keys=True, ensure_ascii=False),
                )
                if fingerprint not in seen_calls:
                    all_repeated = False
                    seen_calls.add(fingerprint)

                name = function["name"]
                if fingerprint in previous_results:
                    result = previous_results[fingerprint]
                else:
                    yield ("__status__", f"tool:{name}")
                    needs_approval = tool_requires_approval(name, confirm_actions)
                    approved = False
                    if needs_approval:
                        approval = create_tool_approval(name, args, request_id or "unknown")
                        yield ("__approval__", approval)
                        approved = wait_for_tool_approval(
                            approval["approval_id"], cancel_event=cancel_event
                        )
                    if cancelled():
                        yield ("__cancelled__", all_text)
                        return
                    if needs_approval and not approved:
                        result = {"success": False, "message": "用户拒绝或确认已超时"}
                        previous_results[fingerprint] = result
                    else:
                        result = execute_tool(
                            name, args, request_id=request_id, tool_call_id=tool_call["id"],
                            approval_granted=approved, conversation_id=conversation_id,
                            cancel_event=cancel_event,
                        )
                        if name in SIDE_EFFECT_TOOLS:
                            previous_results[fingerprint] = result
                tool_result = dict(result) if isinstance(result, dict) else {"result": result}
                tool_result.pop("image_base64", None)
                if name in UNTRUSTED_TOOLS and tool_result.get("success"):
                    untrusted = True
                    sources += tool_result.pop("sources", [])
                content = json.dumps(tool_result, ensure_ascii=False)
                tool_tokens += estimate_token_count(content)
                api_messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": content,
                })

            if sources:
                yield ("__sources__", sources)
            # Loop guard: every tool this round was already executed before.
            if all_repeated:
                break

        # Forced final text-only response after the loop exits.
        if cancelled():
            yield ("__cancelled__", all_text)
            return
        yield ("__status__", "generating")
        started = False
        for item in self._stream(cancel_event, messages=api_messages, **request):
            if item[0] == "cancelled":
                yield ("__cancelled__", all_text)
                return
            if item[0] == "text":
                token = item[1] if started else first(item[1])
                started = True
                all_text += token
                yield token
            elif item[0] == "thinking":
                yield ("__status__", "thinking")
            else:
                notice = finish_notice(item[4], bool(item[1].strip()))
                if notice:
                    all_text += notice
                    yield notice
        yield ("__done__", all_text)


# 懒初始化单例
_llm_instance: LLMClient | None = None


def get_llm() -> LLMClient:
    global _llm_instance
    if _llm_instance is None:
        _llm_instance = LLMClient()
    return _llm_instance
