#!/usr/bin/env python3
"""
使用 Anthropic 官方 SDK 调用 MiniMax（Anthropic API 兼容）。
使用前请复制 .env.example 为 .env 并填入 ANTHROPIC_API_KEY，或直接在环境中 export。
"""

import os

from anthropic import Anthropic

# 与文档一致: https://platform.minimaxi.com/docs/api-reference/text-anthropic-api
DEFAULT_BASE_URL = "https://api.minimaxi.com/anthropic"


def load_dotenv_if_present():
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    if not os.path.isfile(env_path):
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v


def main():
    load_dotenv_if_present()

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise SystemExit(
            "请设置环境变量 ANTHROPIC_API_KEY（MiniMax 的 API Key）。"
        )

    base_url = os.environ.get("ANTHROPIC_BASE_URL", DEFAULT_BASE_URL)

    client = Anthropic(api_key=api_key, base_url=base_url)

    # 可选模型见文档，例如 MiniMax-M2.7、MiniMax-M2.7-highspeed 等
    model = os.environ.get("MINIMAX_MODEL", "MiniMax-M2.7")

    message = client.messages.create(
        model=model,
        max_tokens=1024,
        temperature=1.0,
        system="You are a helpful assistant.",
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "用一句话介绍你自己。"},
                ],
            }
        ],
    )

    for block in message.content:
        if block.type == "thinking":
            print("Thinking:\n", block.thinking, "\n", sep="")
        elif block.type == "text":
            print(block.text)


if __name__ == "__main__":
    main()
