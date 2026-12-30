# 스팀 게임 추천 MCP

내 게임 취향을 저장해 두고, 취향과 얼마나 닮았는지 계산해서 예산에 맞는 스팀 게임을 추천하는 MCP입니다. **할인 중인 게임만, 무료 게임만** 볼 수도 있습니다.

| 폴더 | 하는 일 |
|---|---|
| `mcp_server/` | **도구를 가진 쪽.** `server.py`에 도구 두 개, `steam.py`에 스팀에서 정보를 가져오는 코드 |
| `mcp_client/` | **도구를 쓰는 쪽.** 짓다 AI가 도구를 골라 쓰는 챗봇 |

```
나 → mcp_client/chat.py ⇄ 짓다 AI (어떤 도구를 쓸지 고름)
            ⇅ MCP
     mcp_server/server.py (도구를 실행함) → preferences.db (내 취향)
                                          → cache.db (받아 둔 게임 정보)
                                          → 스팀 JSON API (cache.db에 없을 때만)
```

## 도구

| 도구 | 하는 일 |
|---|---|
| `save_preference` | 좋아하는 게임, 좋아하거나 싫어하는 장르, 최대 예산을 저장하거나 지운다 |
| `find_games` | 취향과 평가를 점수로 매겨 게임을 추천한다. 전체(`all`), 할인 중(`sale`), 무료(`free`) 중에서 고르고, 싱글(`single`), 멀티(`multi`), 협동(`coop`)으로 거를 수 있다 |

## 추천하는 방법

1. **취향 프로필을 만듭니다.** 스팀은 게임마다 장르 20개와 그 장르가 얼마나 대표적인지 점수를 줍니다. 좋아하는 게임들의 점수를 평균 내고, 직접 말한 장르를 더합니다.
2. **후보를 모읍니다.** 프로필에서 비중이 큰 장르 5개마다 인기 게임 200개를 가져옵니다.
3. **거릅니다.** 싫어하는 장르, 예산을 넘는 게임, 인원이 맞지 않는 게임, 이미 좋아한다고 저장한 게임, 성인 전용 게임을 뺍니다.
4. **순위를 매깁니다.** 취향 일치도 70%, 평가 점수 30%입니다. 평가가 몇 개뿐인 게임은 비율이 높아도 점수를 낮게 봅니다.

좋아하는 게임이나 장르를 저장하지 않았으면 인기 게임 200개를 평가 점수 순서로 추천합니다.

## 캐시

같은 정보를 여러 번 찾지 않도록 `mcp_server/cache.db`에 저장해 둡니다. 챗봇을 껐다 켜도 다시 씁니다.

| 정보 | 다시 쓰는 시간 |
|---|---|
| 가격, 할인, 게임 목록 | 1시간. 목록 안의 할인이 그 전에 끝나면 그때까지만 |
| 장르 이름, 좋아하는 게임의 장르 | 7일 |

예산, 인원, 싫어하는 장르는 저장해 둔 목록에서 거르므로, 조건을 바꿔 물어도 새로 요청하지 않습니다. 지금 가격을 바로 다시 받고 싶으면 `cache.db`를 지웁니다.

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

- 스팀이 운영하는 API 서버(`api.steampowered.com`)를 쓰지만, 여기서 쓰는 기능은 사용법이 자세히 공개되어 있지 않습니다. 스팀이 바꾸면 `mcp_server/steam.py`를 고쳐야 할 수 있습니다.
- 가격은 최대 1시간 늦을 수 있습니다. 사기 전에 상점 페이지에서 확인하세요.
- 할인이 시작될 때 먼저 알려 주지는 않습니다. 물어볼 때 찾아 줍니다.
- 취향은 `mcp_server/preferences.db`에만 저장되고, 이 파일은 `.gitignore`에 있어 GitHub에 올라가지 않습니다.

## 참고

구조와 챗봇 코드는 [my-mcp-lab](https://github.com/pekopekopekopayo/my-mcp-lab)을 참고했습니다.
