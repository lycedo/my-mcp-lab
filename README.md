# 스팀 게임 추천 MCP

내 게임 취향을 저장해 두고, 스팀에서 취향과 예산에 맞는 게임을 찾아 주는 MCP입니다. **할인 중인 게임만, 무료 게임만** 볼 수도 있습니다.

| 폴더 | 하는 일 |
|---|---|
| `mcp_server/` | **도구를 가진 쪽.** `server.py`에 도구 두 개, `steam.py`에 스팀에서 정보를 가져오는 코드 |
| `mcp_client/` | **도구를 쓰는 쪽.** 짓다 AI가 도구를 골라 쓰는 챗봇 |

```
나 → mcp_client/chat.py ⇄ 짓다 AI (어떤 도구를 쓸지 고름)
            ⇅ MCP
     mcp_server/server.py (도구를 실행함) → preferences.db (내 취향)
                                          → 스팀 상점 (게임, 가격, 할인)
```

## 도구

| 도구 | 하는 일 |
|---|---|
| `save_preference` | 좋아하는 게임, 좋아하거나 싫어하는 장르, 최대 예산을 저장하거나 지운다 |
| `find_games` | 게임을 취향에 많이 맞는 순서로 찾는다. 전체(`all`), 할인 중(`sale`), 무료(`free`) 중에서 고르고, 싱글(`single`), 멀티(`multi`), 협동(`coop`)으로 거를 수 있다 |

추천 순서는 이렇게 정합니다. 직접 말한 장르는 3점, 좋아하는 게임에 붙은 장르는 1점씩 더하고, 점수가 같으면 평가가 좋은 게임이 먼저 나옵니다. 출시 전 게임, 싫어하는 장르, 예산을 넘는 게임, 이미 좋아한다고 저장한 게임은 뺍니다.

좋아하는 게임이나 장르를 저장하지 않았으면 스팀의 인기 게임 중에서 평가가 좋은 순서로 추천합니다.

## 설치

파이썬 3.10 이상이 필요합니다. 이 폴더에서 실행합니다.

```powershell
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

macOS는 `python3 -m venv .venv`로 만들고, 아래에서도 `.venv\Scripts\python` 대신 `.venv/bin/python`을 씁니다.

## 1. 챗봇에서 쓰기

`.env.example`을 `.env`로 복사합니다.

```powershell
Copy-Item .env.example .env
```

`.env`를 열어 `=` 뒤에 짓다 AI 키를 붙여넣고 저장한 다음, 챗봇을 실행합니다.

```powershell
.venv\Scripts\python mcp_client\chat.py
```

`.env`에 키가 없으면 실행할 때 물어봅니다. `.env`는 `.gitignore`에 있어 GitHub에 올라가지 않습니다. 키를 `.env.example`에는 적지 마세요.

- "게임 추천해 줘" → 할인하지 않는 게임도 함께 찾습니다. 취향을 저장하지 않아도 바로 추천합니다
- "나 스타듀밸리 좋아하고 공포 게임은 싫어. 2만 원 이하로만 볼래"
- "지금 할인하는 것 중에 추천해 줘"
- "무료 게임 추천해 줘"
- "친구랑 같이 할 협동 게임 추천해 줘", "혼자 할 게임 추천해 줘"
- 챗봇을 **껐다 켜고** "할인 게임 추천해 줘" → 저장한 취향이 그대로 남아 있습니다

다른 AI를 쓰려면 `.env`에 `AI_BASE_URL`과 `AI_MODEL`을 적습니다. OpenAI 방식의 API여야 합니다.

## 2. Claude Code에서 쓰기

```powershell
claude mcp add --scope user steam-deals -- "$PWD\.venv\Scripts\python.exe" "$PWD\mcp_server\server.py"
```

Claude Code를 껐다 켜고 `/mcp`에서 `steam-deals`를 확인한 뒤 "스팀 할인 게임 추천해 줘"라고 물어봅니다. 챗봇에서 저장한 취향을 Claude Code도 씁니다. 이때는 짓다 AI 키가 필요 없습니다.

연결을 끊을 때는 `claude mcp remove --scope user steam-deals`를 씁니다.

## 알아둘 점

- 스팀이 문서로 안내하는 공식 API가 아니라 상점 페이지가 쓰는 주소를 씁니다. 스팀이 화면을 바꾸면 `mcp_server/steam.py`의 `parse_row`를 고쳐야 할 수 있습니다.
- 요청이 너무 많으면 막힐 수 있어서 같은 요청은 10분 동안 저장해 둔 결과를 씁니다. 그래서 가격이 최대 10분 늦을 수 있습니다.
- 할인이 시작될 때 먼저 알려 주지는 않습니다. 물어볼 때 찾아 줍니다.
- 취향은 `mcp_server/preferences.db`에만 저장되고, 이 파일은 `.gitignore`에 있어 GitHub에 올라가지 않습니다.

## 참고

구조와 챗봇 코드는 [my-mcp-lab](https://github.com/pekopekopekopayo/my-mcp-lab)을 참고했습니다.
