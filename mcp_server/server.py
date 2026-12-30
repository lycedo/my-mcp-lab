"""스팀 게임 추천 MCP 서버. 내 게임 취향을 저장해 두고, 스팀에서 취향에 맞는 게임을 찾아 준다."""

import json
import re
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher, get_close_matches
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer

import steam

DB = Path(__file__).resolve().parent / "preferences.db"

# 거의 모든 게임에 붙어 있어서 취향을 알려 주지 못하는 태그 (싱글 플레이어, 멀티플레이어)
COMMON_TAGS = {4182, 3859}

server = MCPServer("steam-deals")


def connect() -> sqlite3.Connection:
    """취향 파일을 연다. kind는 liked_game, liked_tag, disliked_tag, max_price 중 하나다."""
    conn = sqlite3.connect(DB)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS preferences"
        " (kind TEXT, id INTEGER, name TEXT, tags TEXT DEFAULT '[]', PRIMARY KEY (kind, id))"
    )
    return conn


def plain(text: str) -> str:
    """띄어쓰기, 기호, 대소문자 차이를 없앤다. 'ELDEN RING®' → 'eldenring'"""
    return re.sub(r"[\W_]+", "", text).casefold()


def read_preferences(conn: sqlite3.Connection) -> dict:
    """저장된 취향을 AI가 읽기 쉬운 모양으로 바꾼다."""
    rows = conn.execute("SELECT kind, id, name FROM preferences ORDER BY rowid").fetchall()
    return {
        "좋아하는 게임": [name for kind, _, name in rows if kind == "liked_game"],
        "좋아하는 장르": [name for kind, _, name in rows if kind == "liked_tag"],
        "싫어하는 장르": [name for kind, _, name in rows if kind == "disliked_tag"],
        "최대 예산(원)": next((price for kind, price, _ in rows if kind == "max_price"), None),
    }


def find_tag(word: str) -> tuple[int, str] | str:
    """장르 이름으로 스팀 태그를 찾는다. 없으면 비슷한 이름을 알려 주는 글을 돌려준다."""
    tags = {plain(name): (tag_id, name) for tag_id, name in steam.tag_names().items()}
    key = plain(word)
    if key in tags:
        return tags[key]
    similar = [tag for tag in tags if key and key in tag] + get_close_matches(key, tags, n=5, cutoff=0.5)
    names = list(dict.fromkeys(tags[tag][1] for tag in similar))[:5]
    hint = f" 비슷한 장르: {', '.join(names)}" if names else ""
    return f"'{word}' 장르가 스팀에 없음.{hint}"


def find_game(word: str) -> steam.Game | str:
    """게임 이름으로 스팀 게임을 찾는다. 엉뚱한 게임이면 저장하지 않도록 이름이 비슷한지 확인한다."""
    key = plain(word)
    games = steam.search(term=word)[:10] if key else []
    for game in games:
        if plain(game.name) == key:
            return game
    for game in games:
        title = plain(game.name)
        if title.startswith(key) or SequenceMatcher(None, key, title).ratio() >= 0.8:
            return game
    return f"'{word}' 게임을 스팀에서 못 찾음. 영어 공식 이름으로 다시 시도."


@server.tool()
def save_preference(
    liked_games: list[str] | None = None,
    liked_genres: list[str] | None = None,
    disliked_genres: list[str] | None = None,
    max_price: int | None = None,
    remove: list[str] | None = None,
) -> dict:
    """사용자의 스팀 게임 취향을 저장한다. 좋아하는 게임, 좋아하거나 싫어하는 장르, 예산을 말하면 쓴다.

    말한 것만 넣고 나머지는 비워 둔다. 이미 저장된 취향은 그대로 남는다.
    liked_games: 스팀의 영어 공식 이름으로 바꿔 넣는다. 예: 스타듀밸리 → "Stardew Valley"
    liked_genres, disliked_genres: 한국어 스팀 태그 한 낱말씩. 예: ["RPG", "공포", "농장 시뮬레이션"]
    max_price: 원 단위 최대 예산. 2만 원이면 20000, 예산 제한을 없애려면 0.
    remove: 취향에서 지울 게임이나 장르 이름. 저장된 이름 그대로 넣는다.
    결과의 "저장 못 함"에 내용이 있으면 이름을 바꿔 한 번 더 시도하고, 그래도 안 되면 사용자에게 알린다.
    """
    failed: list[str] = []
    rows: list[tuple[str, int, str, str]] = []

    # 1. 이름을 스팀의 번호로 바꾼다
    try:
        for word in liked_games or []:
            game = find_game(word)
            if isinstance(game, str):
                failed.append(game)
            else:
                rows.append(("liked_game", game.appid, game.name, json.dumps(game.tags)))
        for kind, words in (("liked_tag", liked_genres), ("disliked_tag", disliked_genres)):
            for word in words or []:
                tag = find_tag(word)
                if isinstance(tag, str):
                    failed.append(tag)
                else:
                    rows.append((kind, tag[0], tag[1], "[]"))
    except steam.SteamError as error:
        return {"오류": str(error), "안내": "아무것도 저장하지 않음. 잠시 뒤 다시 시도."}

    # 2. 저장한다
    conn = connect()
    with conn:
        for word in remove or []:
            saved = conn.execute("SELECT kind, id, name FROM preferences WHERE kind != 'max_price'").fetchall()
            matched = [(kind, id_) for kind, id_, name in saved if plain(name) == plain(word)]
            conn.executemany("DELETE FROM preferences WHERE kind = ? AND id = ?", matched)
            if not matched:
                failed.append(f"'{word}'은(는) 저장된 취향에 없어서 지우지 못함.")
        for kind, id_, name, tags in rows:
            # 싫어하던 장르가 좋아졌다면(또는 반대라면) 예전 것은 지운다
            opposite = {"liked_tag": "disliked_tag", "disliked_tag": "liked_tag"}.get(kind)
            conn.execute("DELETE FROM preferences WHERE kind = ? AND id = ?", (opposite, id_))
            conn.execute("INSERT OR REPLACE INTO preferences VALUES (?, ?, ?, ?)", (kind, id_, name, tags))
        if max_price is not None:
            conn.execute("DELETE FROM preferences WHERE kind = 'max_price'")
            if max_price > 0:
                conn.execute("INSERT INTO preferences VALUES ('max_price', ?, '', '[]')", (max_price,))
    result = {"저장된 취향": read_preferences(conn), "저장 못 함": failed}
    conn.close()
    return result


@server.tool()
def find_games(
    kind: Literal["all", "sale", "free"] = "all",
    players: Literal["single", "multi", "coop"] | None = None,
    genres: list[str] | None = None,
    max_price: int | None = None,
    count: int = 8,
) -> dict:
    """스팀에서 저장된 취향에 맞는 게임을 찾는다. 게임 추천, 할인, 세일, 무료 게임을 물으면 쓴다.

    저장된 취향이 무엇인지 물을 때도 쓴다. 결과의 "저장된 취향"에 들어 있다.
    저장된 취향이 없어도 쓴다. 그때는 인기 게임을 평가 좋은 순서로 찾아 주니, 취향을 되묻지 말고 바로 추천한다.
    kind: 할인이나 세일을 말하면 "sale", 무료 게임을 말하면 "free", 그냥 추천해 달라고 하면 "all"(할인하지 않는 게임도 포함).
    players: 혼자 할 게임이면 "single", 여럿이 할 게임이면 "multi", 친구와 힘을 합치는 게임이면 "coop". 말하지 않으면 비운다.
        "single"은 멀티 위주 게임을 뺀 결과이고, "multi"와 "coop"에는 혼자서도 할 수 있는 게임이 섞여 있다.
    genres: 이번에만 특정 장르를 보고 싶을 때 넣는다. 예: ["공포"]. 인원은 여기 말고 players에 넣는다. 비우면 저장된 취향으로 찾는다.
    max_price: 이번에만 쓸 원 단위 예산. 비우면 저장된 예산을 쓴다.
    결과는 취향에 많이 맞는 순서다. 결과에 있는 게임만 추천하고, 가격과 할인율은 바꾸지 않고 그대로 전한다.
    """
    conn = connect()
    preferences = read_preferences(conn)
    rows = conn.execute("SELECT kind, id, tags FROM preferences").fetchall()
    conn.close()

    disliked = {id_ for saved, id_, _ in rows if saved == "disliked_tag"}
    owned = {id_ for saved, id_, _ in rows if saved == "liked_game"}
    budget = max_price or preferences["최대 예산(원)"]
    failed: list[str] = []

    try:
        # 1. 장르마다 점수를 매긴다. 직접 말한 장르는 3점, 좋아하는 게임에 붙은 장르는 1점씩
        weights: Counter[int] = Counter()
        if genres:
            for word in genres:
                tag = find_tag(word)
                if isinstance(tag, str):
                    failed.append(tag)
                else:
                    weights[tag[0]] = 3
            if not weights:
                return {"안내": "장르 이름을 바꿔 다시 시도.", "못 찾은 장르": failed}
            disliked -= set(weights)
        else:
            for saved, id_, game_tags in rows:
                if saved == "liked_tag":
                    weights[id_] += 3
                elif saved == "liked_game":
                    weights.update(set(json.loads(game_tags)) - COMMON_TAGS)
            for tag_id in disliked:
                weights.pop(tag_id, None)

        # 2. 점수가 높은 장르 5개로 게임을 검색한다. 좋아하는 장르를 모르면 장르 없이 인기 게임을 찾는다
        tags = [tag_id for tag_id, _ in weights.most_common(5)] or [None]
        searches = [(tag_id, kind == "free") for tag_id in tags]
        if kind == "all" and budget:
            searches.append((tags[0], True))  # 예산을 정하면 스팀이 무료 게임을 빼므로 따로 찾는다
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = pool.map(
                lambda search: steam.search(
                    on_sale=kind == "sale",
                    tag=search[0],
                    without=disliked,
                    max_price=budget,
                    only_free=search[1],
                    players=players,
                ),
                searches,
            )
            found: dict[int, steam.Game] = {}
            matched: dict[int, set[int]] = {}
            for (tag_id, _), games in zip(searches, results):
                for game in games:
                    found[game.appid] = game
                    # 검색 결과에는 태그가 7개까지만 나오므로, 검색에 쓴 태그도 맞은 것으로 친다
                    matched.setdefault(game.appid, set(game.tags) & set(weights)).update({tag_id} - {None})
        names = steam.tag_names()
    except steam.SteamError as error:
        return {"오류": str(error), "안내": "스팀에서 게임 정보를 못 받음. 잠시 뒤 다시 시도."}

    # 3. 출시 전 게임, 이미 좋아하는 게임, 예산을 넘는 게임, 싫어하는 장르를 빼고 점수순으로 줄 세운다
    picks = [
        game
        for game in found.values()
        if (game.free or game.price > 0)
        and (kind != "sale" or game.discount > 0)
        and (kind != "free" or game.free)
        and game.appid not in owned
        and not disliked & set(game.tags)
        and (not budget or game.price <= budget)
    ]
    picks.sort(
        key=lambda game: (sum(weights[tag] for tag in matched[game.appid]), game.positive or 0, game.discount),
        reverse=True,
    )
    result = {
        "저장된 취향": preferences,
        "게임": [
            {
                "이름": game.name,
                "가격(원)": "무료" if game.free else game.price,
                "정가(원)": game.original_price,
                "할인율(%)": game.discount,
                "평가": game.review,
                "취향과 맞는 장르": [
                    names[tag] for tag in sorted(matched[game.appid], key=lambda t: -weights[t]) if tag in names
                ],
                "주소": f"https://store.steampowered.com/app/{game.appid}",
            }
            for game in picks[: max(1, min(count, 20))]
        ],
    }
    if not weights:
        result["안내"] = (
            "좋아하는 게임이나 장르가 저장되어 있지 않아 인기 게임을 평가 좋은 순서로 찾음. "
            "이 중에서 바로 추천하고, 취향을 알려 주면 더 잘 맞게 찾을 수 있다고 덧붙인다."
        )
    if failed:
        result["못 찾은 장르"] = failed
    return result


if __name__ == "__main__":
    server.run()
