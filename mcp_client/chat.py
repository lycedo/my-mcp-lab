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

from screen import DIM, paint, show, tidy

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "mcp_server" / "server.py"
HISTORY = Path(__file__).resolve().parent / "history.json"  # 지난 대화를 저장하는 파일

# .env 파일에 적은 키를 읽는다. 메모장이 앞에 붙이는 표시(BOM)가 있어도 읽히게 utf-8-sig를 쓴다
load_dotenv(ROOT / ".env", encoding="utf-8-sig")
BASE_URL = os.getenv("AI_BASE_URL", "https://hackathon.jitda.io/llm/v1")
MODEL = os.getenv("AI_MODEL", "jitda-chat")
REMEMBER = 20  # 기억할 질문과 답의 개수
FULL = 3  # 이 중 최근 몇 개를 도구 결과까지 통째로 기억할지. 나머지는 질문과 답만 남긴다
RULES = (
    "너는 스팀 게임을 추천해 주는 친구다. 사용자가 취향이나 예산을 말하면 도구로 저장한다. "
    "게임과 가격은 반드시 도구로 찾아보고, 도구 결과에 없는 게임이나 가격은 지어내지 않는다. "
    "저장된 취향이 없어도 되묻지 말고 바로 find_games로 찾아 추천한다. "
    "사용자가 개수를 말하면 그만큼, 말하지 않으면 도구가 찾아 준 게임을 줄이지 말고 모두 추천한다. "
    "멀티나 협동이 된다는 말은 도구 결과의 '인원'에 있을 때만 한다. "
    "이미 해 봤다거나 관심 없다고 한 게임은 save_preference의 exclude_games에 넣어 다시 추천하지 않는다. "
    "사고 싶다거나 찜해 달라고 하면 wishlist에 넣고, 무엇을 찜했는지와 지금 할인 중인지를 짧게 답한다. "
    "앞의 대화에 나온 가격과 할인은 지금과 다를 수 있으니, 다시 물으면 도구로 새로 찾는다. 한국어로 짧게 답한다.\n"
    "답은 검은 명령 창에 나오므로 **, #, [글자](주소) 같은 마크다운을 쓰지 않는다. 게임은 반드시 아래 모양으로 쓴다.\n"
    "1. 게임 이름\n"
    "   12,600원 (70% 할인, 1월 5일까지)\n"
    "   압도적으로 긍정적 (96%, 리뷰 360,531개)\n"
    "   태그: 공포, 생존, 1인칭\n"
    "   인원: 싱글, 협동 | 한국어: 지원\n"
    "   추천하는 이유 한 문장.\n"
    "   https://store.steampowered.com/app/번호\n"
    "찜 목록을 보여 줄 때도 이 모양으로 쓴다. 할인이 아니면 가격만, 무료면 '무료'라고 쓴다. 평가, 태그, 인원, 한국어 지원 여부는 도구 결과를 그대로 옮기고 빠뜨리지 않는다. "
    "앞의 대화에 다른 모양으로 쓴 답이 있어도 따라 하지 않고 위 모양을 지킨다."
)


def load_turns() -> list[list[dict]]:
    """지난번에 저장한 대화를 불러온다. 파일이 없거나 망가졌으면 처음부터 시작한다."""
    try:
        return json.loads(HISTORY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def shorten(turn: list[dict]) -> list[dict]:
    """질문 하나를 처리한 기록에서 질문과 마지막 답만 남긴다."""
    return [turn[0], {"role": "assistant", "content": tidy(turn[-1].get("content") or "")}]


def save_turns(turns: list[list[dict]]) -> None:
    """질문과 답만 파일에 저장한다."""
    text = json.dumps([shorten(turn) for turn in turns], ensure_ascii=False, indent=1)
    HISTORY.write_text(text, encoding="utf-8")


def recall(turns: list[list[dict]]) -> list[dict]:
    """AI에게 보낼 지난 대화를 만든다. 오래된 것은 질문과 답만 보내서 너무 길어지지 않게 한다."""
    kept = [shorten(turn) for turn in turns[:-FULL]] + turns[-FULL:]
    return [message for turn in kept for message in turn]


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
            print(paint(f"  [도구] {call.function.name} {call.function.arguments}", DIM))
            try:
                result = await mcp.call_tool(call.function.name, json.loads(call.function.arguments or "{}"))
                text = "\n".join(part.text for part in result.content if part.type == "text")
            except json.JSONDecodeError:
                text = "도구에 넣은 값이 올바른 JSON이 아님. 고쳐서 다시 시도."
            messages.append({"role": "tool", "tool_call_id": call.id, "content": text or "결과 없음"})
    stopped = "도구를 다섯 번 넘게 불러서 멈췄습니다."
    messages.append({"role": "assistant", "content": stopped})
    return stopped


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
        turns = load_turns()
        if turns:
            print(f"지난 대화 {len(turns)}개를 기억하고 있습니다. 잊게 하려면 '새 대화'를 입력하세요.")
        print("질문을 입력하세요. 그냥 Enter를 누르면 끝납니다.\n")

        # 3. 질문을 받아 지난 대화와 함께 AI에게 보내고, 답을 받으면 저장한다
        while question := input("나: ").strip():
            if question == "새 대화":
                turns = []
                save_turns(turns)
                print("지난 대화를 지웠습니다. 저장한 취향은 그대로입니다.\n")
                continue
            messages = [{"role": "system", "content": RULES}, *recall(turns), {"role": "user", "content": question}]
            start = len(messages) - 1
            try:
                answer = tidy(await ask(ai, mcp, tools, messages))
                print(f"\nAI:\n{show(answer)}\n")
            except AuthenticationError:
                print("AI 키가 올바르지 않습니다. .env 파일의 AI_API_KEY를 확인하고 다시 실행하세요.")
                return
            except APIError as error:
                print(f"AI에 연결하지 못했습니다: {error}\n")  # 실패한 질문은 기억하지 않고 이어 간다
                continue
            turns = [*turns, messages[start:]][-REMEMBER:]
            save_turns(turns)


if __name__ == "__main__":
    asyncio.run(main())
