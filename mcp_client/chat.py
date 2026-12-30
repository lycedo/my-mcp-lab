"""스팀 게임 추천 챗봇. MCP 서버에 연결해 도구 목록을 받고, AI가 고른 도구를 서버에서 실행한다."""

import asyncio
import getpass
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from mcp import Client, StdioServerParameters
from openai import APIError, AsyncOpenAI, AuthenticationError

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "mcp_server" / "server.py"

# .env 파일에 적은 키를 읽는다. 메모장이 앞에 붙이는 표시(BOM)가 있어도 읽히게 utf-8-sig를 쓴다
load_dotenv(ROOT / ".env", encoding="utf-8-sig")
BASE_URL = os.getenv("AI_BASE_URL", "https://hackathon.jitda.io/llm/v1")
MODEL = os.getenv("AI_MODEL", "jitda-chat")
RULES = (
    "너는 스팀 게임을 추천해 주는 친구다. 사용자가 취향이나 예산을 말하면 도구로 저장한다. "
    "게임과 가격은 반드시 도구로 찾아보고, 도구 결과에 없는 게임이나 가격은 지어내지 않는다. "
    "저장된 취향이 없어도 되묻지 말고 바로 find_games로 찾아 추천한다. "
    "추천할 때는 3개 정도만 골라 가격, 할인 중이면 할인율과 종료일, 취향에 맞는 이유, 주소를 함께 알려 준다. 한국어로 짧게 답한다."
)


async def ask(ai: AsyncOpenAI, mcp: Client, tools: list[dict], messages: list[dict]) -> str:
    """AI에게 대화와 도구 목록을 보낸다. AI가 도구를 고르면 MCP 서버에서 실행하고 다시 묻는다."""
    for _ in range(5):
        response = await ai.chat.completions.create(
            model=MODEL, messages=messages, tools=tools, reasoning_effort="none"
        )
        message = response.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        if not message.tool_calls:
            return message.content or ""
        for call in message.tool_calls:
            print(f"  [도구] {call.function.name} {call.function.arguments}")
            try:
                result = await mcp.call_tool(call.function.name, json.loads(call.function.arguments or "{}"))
                text = "\n".join(part.text for part in result.content if part.type == "text")
            except json.JSONDecodeError:
                text = "도구에 넣은 값이 올바른 JSON이 아님. 고쳐서 다시 시도."
            messages.append({"role": "tool", "tool_call_id": call.id, "content": text or "결과 없음"})
    return "도구를 다섯 번 넘게 불러서 멈췄습니다."


async def main() -> None:
    key = os.getenv("AI_API_KEY", "").strip() or getpass.getpass("짓다 AI 키 (화면에 안 보임): ").strip()
    if not key:
        print("키가 없어서 끝냅니다.")
        return
    ai = AsyncOpenAI(base_url=BASE_URL, api_key=key)

    # 1. MCP 서버를 켜고 연결한다
    async with Client(StdioServerParameters(command=sys.executable, args=[str(SERVER)])) as mcp:
        # 2. 서버에 어떤 도구가 있는지 물어보고, AI가 읽는 모양으로 바꾼다
        listed = await mcp.list_tools()
        tools = [
            {
                "type": "function",
                "function": {"name": tool.name, "description": tool.description, "parameters": tool.input_schema},
            }
            for tool in listed.tools
        ]
        print("연결된 도구:", ", ".join(tool.name for tool in listed.tools))
        print("질문을 입력하세요. 그냥 Enter를 누르면 끝납니다.\n")

        # 3. 질문을 받아 AI에게 묻는다
        messages: list[dict] = [{"role": "system", "content": RULES}]
        while question := input("나: ").strip():
            before = len(messages)
            messages.append({"role": "user", "content": question})
            try:
                print(f"AI: {await ask(ai, mcp, tools, messages)}\n")
            except AuthenticationError:
                print("AI 키가 올바르지 않습니다. .env 파일의 AI_API_KEY를 확인하고 다시 실행하세요.")
                return
            except APIError as error:
                del messages[before:]  # 실패한 질문은 대화에서 빼고 이어 간다
                print(f"AI에 연결하지 못했습니다: {error}\n")


if __name__ == "__main__":
    asyncio.run(main())
