"""LLM client wrapper — DeepSeek API (OpenAI-compatible)."""

from jarvis.config import config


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

    def chat(self, system_prompt: str, messages: list[dict],
             model: str | None = None, stream: bool = True, cancel_event=None):
        """
        发送对话请求 (流式生成器).

        Args:
            system_prompt: 系统提示词 (Persona 定义)
            messages: 对话历史 [{"role": "user"|"assistant", "content": "..."}]
            model: 模型名, 默认 CORE_MODEL
            stream: 是否流式输出
        """
        model = model or config.CORE_MODEL

        api_messages = [{"role": "system", "content": system_prompt}]
        api_messages += messages

        if cancel_event and cancel_event.is_set():
            yield ("__cancelled__", "")
            return
        response = self.client.chat.completions.create(
            model=model,
            max_tokens=1024,
            messages=api_messages,
            stream=stream,
        )

        if stream:
            full_text = ""
            try:
                for chunk in response:
                    if cancel_event and cancel_event.is_set():
                        yield ("__cancelled__", full_text)
                        return
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    if delta.content:
                        full_text += delta.content
                        yield delta.content
            finally:
                response.close()
            yield ("__done__", full_text)
        else:
            text = response.choices[0].message.content
            yield ("__done__", text)

    def chat_sync(self, system_prompt: str, messages: list[dict],
                  model: str | None = None) -> str:
        """同步对话 (非流式), 用于记忆提取等后台任务."""
        model = model or config.LIGHT_MODEL

        api_messages = [{"role": "system", "content": system_prompt}]
        api_messages += messages

        response = self.client.chat.completions.create(
            model=model,
            max_tokens=512,
            messages=api_messages,
            stream=False,
        )
        return response.choices[0].message.content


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
        """
        import json

        from jarvis.tools import (
            SIDE_EFFECT_TOOLS,
            create_tool_approval,
            execute_tool,
            tool_requires_approval,
            wait_for_tool_approval,
        )

        selected_model = model or config.CORE_MODEL
        api_messages = [{"role": "system", "content": system_prompt}, *messages]

        def cancelled() -> bool:
            return bool(cancel_event and cancel_event.is_set())

        def close_stream(stream):
            try:
                stream.close()
            except Exception:
                pass

        def stream_tool_request():
            """Stream one model request with tools.

            Yields ("text", token) for each text token, then a final
            ("result", text, tool_call_parts). On cancellation yields
            ("cancelled",) instead.
            """
            response = self.client.chat.completions.create(
                model=selected_model,
                max_tokens=1024,
                messages=api_messages,
                tools=tools,
                tool_choice="auto",
                stream=True,
            )
            text = ""
            parts: dict[int, dict] = {}
            try:
                for chunk in response:
                    if cancelled():
                        yield ("cancelled",)
                        return
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    if delta.content:
                        text += delta.content
                        yield ("text", delta.content)
                    for tool_delta in (getattr(delta, "tool_calls", None) or []):
                        index = getattr(tool_delta, "index", 0) or 0
                        part = parts.setdefault(index, {
                            "id": "",
                            "name": "",
                            "arguments": "",
                        })
                        if getattr(tool_delta, "id", None):
                            part["id"] = tool_delta.id
                        function = getattr(tool_delta, "function", None)
                        if function:
                            if getattr(function, "name", None):
                                part["name"] += function.name
                            if getattr(function, "arguments", None):
                                part["arguments"] += function.arguments
            finally:
                close_stream(response)
            yield ("result", text, parts)

        all_text = ""
        seen_calls: set[tuple] = set()
        previous_results: dict[tuple, dict] = {}
        max_rounds = config.MAX_TOOL_ROUNDS

        for round_num in range(1, max_rounds + 1):
            if cancelled():
                yield ("__cancelled__", all_text)
                return
            if round_num > 1:
                yield ("__round__", {"round": round_num, "max": max_rounds})
            yield ("__status__", "thinking")

            # Token budget guard before growing the context any further.
            estimated = sum(len(json.dumps(m, ensure_ascii=False))
                            for m in api_messages) // 3
            if estimated > config.MAX_CONTEXT_TOKENS * 0.85:
                break

            round_text = ""
            tool_call_parts: dict[int, dict] = {}
            for item in stream_tool_request():
                if item[0] == "cancelled":
                    yield ("__cancelled__", all_text)
                    return
                if item[0] == "text":
                    token = item[1]
                    round_text += token
                    all_text += token
                    yield token
                else:
                    tool_call_parts = item[2]

            if cancelled():
                yield ("__cancelled__", all_text)
                return

            if not tool_call_parts:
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

            api_messages.append({
                "role": "assistant",
                "content": round_text,
                "tool_calls": tool_calls,
            })

            # Execute tools (approval flow unchanged).
            screenshot_messages = []
            all_repeated = True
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
                    needs_approval = tool_requires_approval(name)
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
                        )
                        if name in SIDE_EFFECT_TOOLS:
                            previous_results[fingerprint] = result
                image_base64 = result.get("image_base64") if isinstance(result, dict) else None
                tool_result = dict(result) if isinstance(result, dict) else {"result": result}
                tool_result.pop("image_base64", None)
                api_messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": json.dumps(tool_result, ensure_ascii=False),
                })
                if image_base64:
                    screenshot_messages.append({
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "这是工具刚截取的屏幕。请结合工具结果回答用户。"},
                            {"type": "image_url", "image_url": {
                                "url": f"data:image/png;base64,{image_base64}"
                            }},
                        ],
                    })

            api_messages.extend(screenshot_messages)

            # Loop guard: every tool this round was already executed before.
            if all_repeated:
                break

        # Forced final text-only response after the loop exits.
        if cancelled():
            yield ("__cancelled__", all_text)
            return
        yield ("__status__", "generating")
        final_response = self.client.chat.completions.create(
            model=selected_model,
            max_tokens=1024,
            messages=api_messages,
            stream=True,
        )
        final_text = ""
        try:
            for chunk in final_response:
                if cancelled():
                    yield ("__cancelled__", all_text + final_text)
                    return
                if not chunk.choices:
                    continue
                content = chunk.choices[0].delta.content
                if content:
                    final_text += content
                    yield content
        finally:
            close_stream(final_response)
        all_text += final_text
        yield ("__done__", all_text)


# 懒初始化单例
_llm_instance: LLMClient | None = None


def get_llm() -> LLMClient:
    global _llm_instance
    if _llm_instance is None:
        _llm_instance = LLMClient()
    return _llm_instance
