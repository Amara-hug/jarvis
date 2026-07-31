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
            )
        return self._client

    def chat(self, system_prompt: str, messages: list[dict],
             model: str | None = None, stream: bool = True):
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

        response = self.client.chat.completions.create(
            model=model,
            max_tokens=1024,
            messages=api_messages,
            stream=stream,
        )

        if stream:
            full_text = ""
            for chunk in response:
                delta = chunk.choices[0].delta
                if delta.content:
                    full_text += delta.content
                    yield delta.content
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
                         cancel_event=None, request_id: str | None = None):
        """Stream a direct answer or tool call in one initial model request.

        Ordinary conversation now reaches the user on the first model round
        trip. A second request is made only when a tool actually ran and the
        model needs to explain its result.
        """
        import json

        from jarvis.tools import (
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

        response = self.client.chat.completions.create(
            model=selected_model,
            max_tokens=1024,
            messages=api_messages,
            tools=tools,
            tool_choice="auto",
            stream=True,
        )

        full_text = ""
        tool_call_parts: dict[int, dict] = {}
        try:
            for chunk in response:
                if cancelled():
                    close_stream(response)
                    yield ("__cancelled__", full_text)
                    return
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    full_text += delta.content
                    yield delta.content
                for tool_delta in (getattr(delta, "tool_calls", None) or []):
                    index = getattr(tool_delta, "index", 0) or 0
                    part = tool_call_parts.setdefault(index, {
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

        if cancelled():
            yield ("__cancelled__", full_text)
            return

        if not tool_call_parts:
            yield ("__done__", full_text)
            return

        tool_calls = []
        for index in sorted(tool_call_parts):
            part = tool_call_parts[index]
            call_id = part["id"] or f"tool_{request_id or 'request'}_{index}"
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
            "content": full_text,
            "tool_calls": tool_calls,
        })

        screenshot_messages = []
        for tool_call in tool_calls:
            if cancelled():
                yield ("__cancelled__", full_text)
                return
            function = tool_call["function"]
            try:
                args = json.loads(function["arguments"])
                if not isinstance(args, dict):
                    args = {}
            except json.JSONDecodeError:
                args = {}

            yield ("__status__", f"tool:{function['name']}")
            approval_granted = False
            if tool_requires_approval(function["name"]):
                approval = create_tool_approval(
                    function["name"], args, request_id or "unknown"
                )
                yield ("__approval__", approval)
                approval_granted = wait_for_tool_approval(
                    approval["approval_id"], cancel_event=cancel_event
                )
                if cancelled():
                    yield ("__cancelled__", full_text)
                    return
                if not approval_granted:
                    result = {"success": False, "message": "用户拒绝或确认已超时"}
                else:
                    result = execute_tool(
                        function["name"], args, request_id=request_id,
                        tool_call_id=tool_call["id"], approval_granted=True,
                    )
            else:
                result = execute_tool(
                    function["name"], args, request_id=request_id,
                    tool_call_id=tool_call["id"], approval_granted=False,
                )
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
                    close_stream(final_response)
                    yield ("__cancelled__", final_text)
                    return
                if not chunk.choices:
                    continue
                content = chunk.choices[0].delta.content
                if content:
                    final_text += content
                    yield content
        finally:
            close_stream(final_response)
        yield ("__done__", final_text)


# 懒初始化单例
_llm_instance: LLMClient | None = None


def get_llm() -> LLMClient:
    global _llm_instance
    if _llm_instance is None:
        _llm_instance = LLMClient()
    return _llm_instance
