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
                         tools: list[dict], model: str | None = None):
        """
        带工具调用的流式对话。先用快模型决定是否调用工具，
        再用强模型生成流式最终回复。
        """
        decision_model = model or config.LIGHT_MODEL
        streaming_model = config.CORE_MODEL

        api_messages = [{"role": "system", "content": system_prompt}]
        api_messages += messages

        # First call: fast model decides whether to use tools
        response = self.client.chat.completions.create(
            model=decision_model,
            max_tokens=512,
            messages=api_messages,
            tools=tools,
            tool_choice="auto",
            stream=False,
        )

        choice = response.choices[0]
        msg = choice.message

        # If LLM wants to call a tool
        if msg.tool_calls:
            from jarvis.tools import execute_tool
            import json

            # Add assistant's tool call to messages
            api_messages.append({
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        }
                    }
                    for tc in msg.tool_calls
                ]
            })

            # Execute tools and add results
            for tc in msg.tool_calls:
                try:
                    args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    args = {}
                result = execute_tool(tc.function.name, args)

                # Handle screenshot results with image data
                if tc.function.name == "take_screenshot" and result.get("image_base64"):
                    api_messages.append({
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "这是刚才截取的屏幕截图。请详细描述你看到的内容，包括正在运行的程序、窗口标题、文字内容等。"},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{result['image_base64']}"}},
                        ],
                    })
                else:
                    api_messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(result, ensure_ascii=False),
                    })

            # Second call: strong model generates streaming response
            yield ("__status__", "generating")
            final_response = self.client.chat.completions.create(
                model=streaming_model,
                max_tokens=1024,
                messages=api_messages,
                stream=True,
            )

            full_text = ""
            for chunk in final_response:
                delta = chunk.choices[0].delta
                if delta.content:
                    full_text += delta.content
                    yield delta.content
            yield ("__done__", full_text)
        else:
            # No tool call — LLM responded directly
            yield ("__status__", "generating")
            content = msg.content or ""
            api_messages.append({"role": "assistant", "content": content})
            yield content
            yield ("__done__", content)


# 懒初始化单例
_llm_instance: LLMClient | None = None


def get_llm() -> LLMClient:
    global _llm_instance
    if _llm_instance is None:
        _llm_instance = LLMClient()
    return _llm_instance
