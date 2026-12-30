"""스팀 게임 추천 MCP 서버. 내 게임 취향을 저장해 두고, 스팀에서 취향에 맞는 게임을 찾아 준다."""

import re
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from difflib import SequenceMatcher, get_close_matches
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer

import steam

DB = Path(__file__).resolve().parent / "preferences.db"

PLAYERS = {"single": "싱글", "multi": "멀티", "coop": "협동"}
# 인원을 뜻하는 태그. 이용자가 붙인 것이라 틀릴 때가 많다(예: Outlast 2는 싱글 게임인데 멀티플레이어 태그가 있다).
# 그래서 장르로 쓰지 않고, 스팀의 공식 인원 정보로 거르는 조건으로 바꾼다.
PLAYER_TAGS = {
    4182: "single",  # 싱글 플레이어
    3859: "multi",  # 멀티플레이어
    7368: "multi",  # 로컬 멀티플레이어
    1685: "coop",  # 협동
    3843: "coop",  # 온라인 협동
    3841: "coop",  # 로컬 협동
    4508: "coop",  # 협동 캠페인
}
# 여럿이 하는 게임이라는 공식 표시: 멀티, 협동, 대결, 화면 분할, 온라인, LAN
TOGETHER = {1, 9, 24, 36, 37, 38, 39, 47, 48, 49}

server = MCPServer("steam-deals")


def connect() -> sqlite3.Connection:
    """취향 파일을 연다. kind는 liked_game, excluded_game, liked_tag, disliked_tag, players, max_price 중 하나다."""
    conn = sqlite3.connect(DB)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS preferences"
        " (kind TEXT, id INTEGER, name TEXT, PRIMARY KEY (kind, id))"
    )
    # 찜한 게임. price는 찜할 때의 가격이고, 그 뒤로 내렸는지 비교할 때 쓴다
    conn.execute("CREATE TABLE IF NOT EXISTS wishlist (appid INTEGER PRIMARY KEY, name TEXT, price INTEGER, added TEXT)")
    # 예전에 장르로 저장한 '멀티플레이어' 같은 것을 인원 조건으로 옮긴다
    for tag, mode in PLAYER_TAGS.items():
        with conn:
            if conn.execute("DELETE FROM preferences WHERE kind = 'liked_tag' AND id = ?", (tag,)).rowcount:
                save_players(conn, mode)
    return conn


def save_players(conn: sqlite3.Connection, mode: str) -> None:
    """원하는 인원을 저장한다. any면 지운다."""
    conn.execute("DELETE FROM preferences WHERE kind = 'players'")
    if mode != "any":
        conn.execute("INSERT INTO preferences (kind, id, name) VALUES ('players', 0, ?)", (PLAYERS[mode],))


def plain(text: str) -> str:
    """띄어쓰기, 기호, 대소문자 차이를 없앤다. 'ELDEN RING®' → 'eldenring'"""
    return re.sub(r"[\W_]+", "", text).casefold()


def read_preferences(conn: sqlite3.Connection) -> dict:
    """저장된 취향을 AI가 읽기 쉬운 모양으로 바꾼다."""
    rows = conn.execute("SELECT kind, id, name FROM preferences ORDER BY rowid").fetchall()
    return {
        "좋아하는 게임": [name for kind, _, name in rows if kind == "liked_game"],
        "추천에서 뺄 게임": [name for kind, _, name in rows if kind == "excluded_game"],
        "좋아하는 장르": [name for kind, _, name in rows if kind == "liked_tag"],
        "싫어하는 장르": [name for kind, _, name in rows if kind == "disliked_tag"],
        "인원": next((name for kind, _, name in rows if kind == "players"), None),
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


ROMAN = {"ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10, "xi": 11, "xii": 12}


def numbers(name: str) -> list[int]:
    """이름에 든 숫자를 꺼낸다. 'Grand Theft Auto VI' → [6]. 시리즈의 다른 편을 같은 게임으로 보지 않으려고 쓴다."""
    words = re.findall(r"\d+|[a-z]+", name.casefold())
    return [int(word) if word.isdigit() else ROMAN[word] for word in words if word.isdigit() or word in ROMAN]


def appid_in(word: str) -> int | None:
    """스팀 상점 주소에서 게임 번호를 꺼낸다."""
    match = re.search(r"/app/(\d+)", word)
    return int(match.group(1)) if match else None


def find_game(word: str) -> steam.Game | str:
    """이름이나 상점 주소로 스팀 게임을 찾는다. 엉뚱한 게임이면 저장하지 않도록 이름이 비슷한지 확인한다."""
    if appid := appid_in(word):
        found = steam.games_by_id([appid])
        return found[0] if found else f"'{word}' 주소의 게임을 스팀에서 못 찾음."
    key = plain(word)
    games = steam.search_name(word) if key else []
    for game in games:
        if plain(game.name) == key:
            return game
    for game in games:
        title = plain(game.name)
        similar = title.startswith(key) or SequenceMatcher(None, key, title).ratio() >= 0.8
        if similar and numbers(game.name) == numbers(word):
            return game
        if similar and not numbers(word):
            break  # 'Cyberpunk'처럼 숫자를 빼고 말했으면, 덜 알려진 게임으로 넘어가지 않고 이름을 다시 확인한다
    hint = f" 비슷한 이름: {', '.join(game.name for game in games[:5])}. 이 중에 같은 게임이 있을 때만" if games else ""
    return f"'{word}' 게임을 스팀에서 못 찾음.{hint} 스팀의 공식 이름으로 다시 시도."


@server.tool()
def save_preference(
    liked_games: list[str] | None = None,
    exclude_games: list[str] | None = None,
    liked_genres: list[str] | None = None,
    disliked_genres: list[str] | None = None,
    players: Literal["single", "multi", "coop", "any"] | None = None,
    max_price: int | None = None,
    remove: list[str] | None = None,
) -> dict:
    """사용자의 스팀 게임 취향을 저장한다. 좋아하는 게임, 좋아하거나 싫어하는 장르, 예산을 말하면 쓴다.
    사고 싶거나 나중에 하고 싶은 게임은 취향이 아니므로 wishlist에 넣는다.

    이미 해 봤거나 관심 없는 게임을 추천에서 빼 달라고 할 때도 쓴다.
    "좋아해", "싫어해", "해 봤어", "앞으로는"처럼 취향을 직접 말했을 때만 쓴다. "농장 게임 추천해 줘", "만 원 이하로 찾아 줘"는
    이번에만 찾는 조건이므로 저장하지 않고 find_games에만 넣는다.
    말한 것만 넣고 나머지는 비워 둔다. 이미 저장된 취향은 그대로 남는다.
    liked_games: 스팀의 공식 이름으로 넣는다. 대부분 영어다. 예: 스타듀밸리 → "Stardew Valley"
    exclude_games: 해 봤거나, 별로였거나, 관심 없거나, 그만 추천하라고 한 게임. 앞으로 추천에 나오지 않는다.
        해 봤는데 재미있었다고 하면 여기 말고 liked_games에 넣는다. 좋아하는 게임도 추천에서는 빠진다.
        앞에서 추천한 게임이면 상점 주소를 넣는다. 예: "https://store.steampowered.com/app/620"
    liked_genres, disliked_genres: 한국어 스팀 태그 한 낱말씩. 예: ["RPG", "공포", "농장 시뮬레이션"]
        싱글, 멀티, 협동은 장르가 아니므로 players에 넣는다.
    players: 혼자 하는 게임이 좋으면 "single", 여럿이 하는 게임이 좋으면 "multi", 협동이 좋으면 "coop", 상관없어졌으면 "any".
    max_price: 원 단위 최대 예산. 2만 원이면 20000, 예산 제한을 없애려면 0.
    remove: 취향에서 지울 게임이나 장르 이름. 저장된 이름 그대로 넣는다. 뺀 게임을 다시 추천받고 싶다고 할 때도 쓴다.
    결과의 "저장 못 함"에 내용이 있으면 이름을 바꿔 한 번 더 시도하고, 그래도 안 되면 사용자에게 알린다.
    """
    failed: list[str] = []
    rows: list[tuple[str, int, str]] = []

    # 1. 이름을 스팀의 번호로 바꾼다
    try:
        for kind, words in (("liked_game", liked_games), ("excluded_game", exclude_games)):
            for word in words or []:
                game = find_game(word)
                if isinstance(game, str):
                    failed.append(game)
                else:
                    rows.append((kind, game.appid, game.name))
        for kind, words in (("liked_tag", liked_genres), ("disliked_tag", disliked_genres)):
            for word in words or []:
                tag = find_tag(word)
                if isinstance(tag, str):
                    failed.append(tag)
                elif tag[0] not in PLAYER_TAGS:
                    rows.append((kind, tag[0], tag[1]))
                elif kind == "liked_tag":
                    players = players or PLAYER_TAGS[tag[0]]
                else:
                    failed.append(f"'{word}'은(는) 장르가 아니라 인원이라 싫어하는 장르로 저장하지 않음. players로 저장.")
    except steam.SteamError as error:
        return {"오류": str(error), "안내": "아무것도 저장하지 않음. 잠시 뒤 다시 시도."}

    # 2. 저장한다
    conn = connect()
    with conn:
        for word in remove or []:
            saved = conn.execute("SELECT kind, id, name FROM preferences WHERE kind != 'max_price'").fetchall()
            matched = [
                (kind, id_)
                for kind, id_, name in saved
                if plain(name) == plain(word)
                or (kind == "players" and plain(word).startswith(plain(name)))
                or (kind in ("liked_game", "excluded_game") and id_ == appid_in(word))
            ]
            conn.executemany("DELETE FROM preferences WHERE kind = ? AND id = ?", matched)
            if not matched:
                failed.append(f"'{word}'은(는) 저장된 취향에 없어서 지우지 못함.")
        for kind, id_, name in rows:
            # 싫어하던 장르가 좋아졌다면(또는 반대라면) 예전 것은 지운다. 게임도 마찬가지다
            opposite = {
                "liked_tag": "disliked_tag",
                "disliked_tag": "liked_tag",
                "liked_game": "excluded_game",
                "excluded_game": "liked_game",
            }[kind]
            conn.execute("DELETE FROM preferences WHERE kind = ? AND id = ?", (opposite, id_))
            conn.execute("INSERT OR REPLACE INTO preferences (kind, id, name) VALUES (?, ?, ?)", (kind, id_, name))
        if players:
            save_players(conn, players)
        if max_price is not None:
            conn.execute("DELETE FROM preferences WHERE kind = 'max_price'")
            if max_price > 0:
                conn.execute("INSERT INTO preferences (kind, id, name) VALUES ('max_price', ?, '')", (max_price,))
    result = {"저장된 취향": read_preferences(conn), "저장 못 함": failed}
    conn.close()
    return result


def taste_profile(liked_games: list[int], liked_tags: list[int], disliked: set[int]) -> dict[int, float]:
    """좋아하는 게임과 장르로 취향 프로필을 만든다. 예: {농장 시뮬레이션: 1.0, 픽셀 그래픽: 0.9, ...}"""
    profile: Counter[int] = Counter()
    # 좋아하는 게임들의 장르 점수를 평균 낸다. 여러 게임에 겹치는 장르일수록 높아진다
    for tags in steam.game_tags(liked_games):
        for tag, weight in tags.items():
            if tag not in PLAYER_TAGS:
                profile[tag] += weight / len(liked_games)
    # 직접 말한 장르는 가장 대표적인 장르만큼 더한다
    for tag in liked_tags:
        profile[tag] += 1.0
    for tag in disliked:
        profile.pop(tag, None)
    return dict(profile)


def match_rate(game: steam.Game, profile: dict[int, float]) -> int:
    """게임이 취향 프로필을 얼마나 채우는지 0~100으로 계산한다."""
    if not profile:
        return 0
    return round(100 * sum(profile[tag] * game.tags.get(tag, 0) for tag in profile) / sum(profile.values()))


def quality(game: steam.Game) -> float:
    """평가 수까지 생각한 평가 점수. 평가가 몇 개뿐이면 비율이 높아도 70점에 가깝게 본다."""
    return (game.positive * game.reviews + 70 * 200) / (game.reviews + 200)


def plays(game: steam.Game, players: str | None) -> bool:
    """스팀의 공식 인원 정보로 원하는 인원에 맞는지 본다. single은 여럿이 하는 기능이 없는 게임만 맞는 것으로 친다."""
    together = bool(TOGETHER & set(game.players))
    if players == "single":
        return 2 in game.players and not together
    if players == "multi":
        return together
    if players == "coop":
        return bool({9, 38, 39, 48} & set(game.players))
    return True


@server.tool()
def find_games(
    kind: Literal["all", "sale", "free"] = "all",
    players: Literal["single", "multi", "coop", "any"] | None = None,
    genres: list[str] | None = None,
    max_price: int | None = None,
    count: int = 10,
    skip: int = 0,
) -> dict:
    """스팀에서 저장된 취향에 맞는 게임을 찾는다. 게임 추천, 할인, 세일, 무료 게임을 물으면 쓴다.

    저장된 취향이 무엇인지 물을 때도 쓴다. 결과의 "저장된 취향"에 들어 있다.
    저장된 취향이 없어도 쓴다. 그때는 인기 게임을 평가 좋은 순서로 찾아 주니, 취향을 되묻지 말고 바로 추천한다.
    kind: 할인이나 세일을 말하면 "sale", 무료 게임을 말하면 "free", 그냥 추천해 달라고 하면 "all"(할인하지 않는 게임도 포함).
    players: 혼자 할 게임이면 "single", 여럿이 할 게임이면 "multi", 친구와 힘을 합치는 게임이면 "coop". 말하지 않으면 비운다.
        비우면 저장된 인원을 쓴다. 이번에만 인원을 상관하지 않으려면 "any".
        "single"은 멀티가 없는 게임만 찾고, "multi"와 "coop"에는 혼자서도 할 수 있는 게임이 섞여 있다.
    genres: 이번에만 특정 장르를 보고 싶을 때 넣는다. 예: ["공포"]. 인원은 여기 말고 players에 넣는다. 비우면 저장된 취향으로 찾는다.
    max_price: 이번에만 쓸 원 단위 예산. 비우면 저장된 예산을 쓴다.
    count: 찾을 개수. 사용자가 개수를 말했을 때만 넣는다. 최대 20.
    skip: 더 보여 달라고 하면 같은 조건에서 이미 보여 준 게임 수를 넣는다. 그다음 순위부터 찾는다.
        보여 준 뒤에 취향으로 저장해서 빠진 게임은 세지 않는다. 예: 3개를 보여 주고 그중 2개를 뺐으면 1
    결과는 추천할 만한 순서다. 멀티나 협동이 되는지는 결과의 "인원"만 보고 말한다. 결과에 있는 게임만 추천하고, 가격과 할인율은 바꾸지 않고 그대로 전한다.
    """
    conn = connect()
    preferences = read_preferences(conn)
    rows = conn.execute("SELECT kind, id FROM preferences").fetchall()
    wished = {appid for (appid,) in conn.execute("SELECT appid FROM wishlist")}
    conn.close()

    liked_games = [id_ for saved, id_ in rows if saved == "liked_game"]
    liked_tags = [id_ for saved, id_ in rows if saved == "liked_tag"]
    disliked = {id_ for saved, id_ in rows if saved == "disliked_tag"}
    known = {id_ for saved, id_ in rows if saved in ("liked_game", "excluded_game")}  # 추천할 필요가 없는 게임
    budget = max_price or preferences["최대 예산(원)"]
    failed: list[str] = []

    try:
        # 1. 취향 프로필을 만든다. 이번에만 볼 장르를 말했으면 그 장르만 본다
        if genres:
            wanted = [find_tag(word) for word in genres]
            failed = [tag for tag in wanted if isinstance(tag, str)]
            profile = {tag[0]: 1.0 for tag in wanted if not isinstance(tag, str)}
            if not profile:
                return {"안내": "장르 이름을 바꿔 다시 시도.", "못 찾은 장르": failed}
            # 장르에 '멀티플레이어' 같은 것을 넣었으면 인원 조건으로 바꾼다
            modes = [PLAYER_TAGS[tag] for tag in profile if tag in PLAYER_TAGS]
            players = players or next(iter(modes), None)
            profile = {tag: weight for tag, weight in profile.items() if tag not in PLAYER_TAGS}
            disliked -= set(profile)
        if not genres or not profile:
            profile = taste_profile(liked_games, liked_tags, disliked)
        if players is None:
            players = next((mode for mode, name in PLAYERS.items() if name == preferences["인원"]), "any")

        # 2. 취향에서 비중이 큰 장르 5개마다 인기 게임을 모은다. 취향을 모르면 전체 인기 게임을 모은다
        tags = sorted(profile, key=profile.get, reverse=True)[:5] or [None]
        with ThreadPoolExecutor(max_workers=3) as pool:
            lists = pool.map(lambda tag: steam.popular_games(tag, kind), tags)
            found = {game.appid: game for games in lists for game in games}
        names = steam.tag_names()
    except steam.SteamError as error:
        return {"오류": str(error), "안내": "스팀에서 게임 정보를 못 받음. 잠시 뒤 다시 시도."}

    # 3. 조건에 맞지 않는 게임을 뺀다
    picks = [
        game
        for game in found.values()
        if (game.free or game.price)
        and (not budget or game.free or game.price <= budget)
        and plays(game, players)
        and game.appid not in known
        and not disliked & set(game.tags)
        and not game.adult_only
    ]

    # 4. 취향 일치도 70%, 평가 점수 30%로 순서를 정한다. 취향을 모르면 평가 점수만 본다
    def score(game: steam.Game) -> float:
        return 0.7 * match_rate(game, profile) + 0.3 * quality(game) if profile else quality(game)

    picks.sort(key=score, reverse=True)
    result = {
        "저장된 취향": preferences,
        "이번에 쓴 조건": {"인원": PLAYERS.get(players, "상관없음"), "최대 예산(원)": budget},
        "게임": [describe(game, profile, names, wished) for game in picks[max(0, skip) :][: max(1, min(count, 20))]],
        "조건에 맞는 게임 수": len(picks),
    }
    if not profile:
        result["안내"] = (
            "좋아하는 게임이나 장르가 저장되어 있지 않아 인기 게임을 평가 좋은 순서로 찾음. "
            "이 중에서 바로 추천하고, 취향을 알려 주면 더 잘 맞게 찾을 수 있다고 덧붙인다."
        )
    if failed:
        result["못 찾은 장르"] = failed
    return result


@server.tool()
def wishlist(add: list[str] | None = None, remove: list[str] | None = None) -> dict:
    """사고 싶은 게임을 찜하거나 빼고, 찜한 게임의 지금 가격과 할인을 보여 준다.

    "찜해 줘", "나중에 살래", "찜 목록 보여 줘", "찜한 게임 할인해?"라고 하면 쓴다.
    목록만 볼 때는 아무것도 넣지 않는다. 찜을 원한다고 직접 말한 게임만 넣고, 추천한 게임을 마음대로 찜하지 않는다.
    add, remove: 앞에서 추천한 게임이면 상점 주소를 넣는다. 예: "https://store.steampowered.com/app/620"
        주소를 모르면 스팀의 공식 이름을 넣는다. 대부분 영어다. 예: 스타듀밸리 → "Stardew Valley"
    결과의 "찜 목록"은 할인율이 높은 순서다. "처리 못 함"에 내용이 있으면 이름을 바꿔 한 번 더 시도하고, 그래도 안 되면 알린다.
    """
    failed: list[str] = []
    added: list[str] = []
    removed: list[str] = []

    # 1. 넣을 게임을 스팀에서 찾는다
    found: list[steam.Game] = []
    try:
        for word in add or []:
            game = find_game(word)
            if isinstance(game, str):
                failed.append(game)
            else:
                found.append(game)
    except steam.SteamError as error:
        return {"오류": str(error), "안내": "찜 목록을 바꾸지 않음. 잠시 뒤 다시 시도."}

    # 2. 찜 목록에 넣고 뺀다
    conn = connect()
    with conn:
        for word in remove or []:
            saved = conn.execute("SELECT appid, name FROM wishlist").fetchall()
            matched = [(appid, name) for appid, name in saved if appid == appid_in(word) or plain(name) == plain(word)]
            conn.executemany("DELETE FROM wishlist WHERE appid = ?", [(appid,) for appid, _ in matched])
            removed += [name for _, name in matched]
            if not matched:
                failed.append(f"'{word}'은(는) 찜 목록에 없어서 빼지 못함.")
        for game in found:
            # 이미 찜한 게임이면 처음 찜할 때의 가격을 그대로 둔다
            row = (game.appid, game.name, 0 if game.free else game.price, date.today().isoformat())
            if conn.execute("INSERT OR IGNORE INTO wishlist VALUES (?, ?, ?, ?)", row).rowcount:
                added.append(game.name)
            else:
                failed.append(f"'{game.name}'은(는) 이미 찜한 게임.")
    saved = conn.execute("SELECT appid, name, price, added FROM wishlist ORDER BY rowid").fetchall()
    conn.close()
    result: dict = {"새로 찜함": added, "찜에서 뺌": removed, "처리 못 함": failed}

    # 3. 찜한 게임의 지금 가격을 찾아서 할인율이 높은 순서로 보여 준다
    try:
        now = {game.appid: game for game in steam.games_by_id([appid for appid, *_ in saved])}
        tags = steam.tag_names()
    except steam.SteamError as error:
        names = [name for _, name, *_ in saved]
        return {**result, "찜 목록": names, "오류": f"{error}. 목록은 저장되어 있지만 지금 가격은 알 수 없음."}
    saved.sort(key=lambda row: now[row[0]].discount if row[0] in now else 0, reverse=True)
    games = []
    for appid, name, price, day in saved:
        info = describe(now[appid], {}, tags) if appid in now else {"이름": name, "가격(원)": "스팀에서 정보를 못 찾음"}
        info["찜한 날"] = day
        if price is not None:
            info["찜할 때 가격(원)"] = price or "무료"
        games.append(info)
    result["할인 중인 게임 수"] = sum("할인율(%)" in info for info in games)
    result["찜 목록"] = games
    return result


def describe(
    game: steam.Game, profile: dict[int, float], names: dict[int, str], wished: set[int] = frozenset()
) -> dict:
    """게임 정보를 AI가 읽기 쉬운 모양으로 바꾼다."""
    # 대표적인 태그 5개. 멀티플레이어 같은 태그는 틀릴 수 있어서 빼고, 공식 정보인 '인원'으로 보여 준다
    top_tags = [tag for tag in sorted(game.tags, key=game.tags.get, reverse=True) if tag not in PLAYER_TAGS]
    info = {
        "이름": game.name,
        "가격(원)": "무료" if game.free else game.price or "아직 안 팜(출시 전이거나 판매 중지)",
        "평가": f"{game.review_label} ({game.positive}%, 리뷰 {game.reviews:,}개)",
        "태그": [names[tag] for tag in top_tags if tag in names][:5],
        "인원": [name for mode, name in PLAYERS.items() if (2 in game.players if mode == "single" else plays(game, mode))],
        "한국어": "지원" if game.korean else "미지원",
        "주소": f"https://store.steampowered.com/app/{game.appid}",
    }
    if game.discount and not game.free:
        info["정가(원)"] = game.original_price
        info["할인율(%)"] = game.discount
        if game.discount_end:
            info["할인 종료"] = datetime.fromtimestamp(game.discount_end).strftime("%Y-%m-%d %H:%M")
    if game.appid in wished:
        info["찜한 게임"] = True
    if profile:
        shared = sorted(set(game.tags) & set(profile), key=lambda tag: profile[tag] * game.tags[tag], reverse=True)
        info["취향 일치도(%)"] = match_rate(game, profile)
        info["취향과 맞는 장르"] = [names[tag] for tag in shared[:5] if tag in names]
    return info


if __name__ == "__main__":
    server.run()
