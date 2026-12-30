"""스팀 JSON API에서 게임, 가격, 할인 정보를 가져온다. API 키는 필요 없다.

한 번 받은 정보는 cache.db에 저장해 두고, 유효 시간이 지날 때까지 다시 요청하지 않는다.
"""

import json
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

API = "https://api.steampowered.com"
CACHE = Path(__file__).resolve().parent / "cache.db"

HOUR = 3600
PRICE_SECONDS = HOUR  # 가격이 들어 있는 정보. 할인이 먼저 끝나면 그때까지만 쓴다
NAME_SECONDS = 7 * 24 * HOUR  # 장르 이름, 게임의 장르처럼 잘 바뀌지 않는 정보

POPULAR = 11  # 인기순 정렬
KOREAN = 4  # 스팀이 쓰는 한국어 번호
ADULT_ONLY = 3  # 성인 전용 게임 표시

# 한국 가격과 한국어로 받는다
CONTEXT = {"language": "koreana", "country_code": "KR", "steam_realm": 1}
# 게임마다 함께 받을 정보: 장르 20개, 평가, 지원 언어
DETAILS = {"include_tag_count": 20, "include_reviews": True, "include_supported_languages": True}


class SteamError(Exception):
    """스팀에서 정보를 받지 못했을 때."""


@dataclass
class Game:
    appid: int
    name: str
    tags: dict[int, float]  # 장르 번호와 대표성. 가장 대표적인 장르가 1.0
    players: list[int]  # 스팀이 공식으로 표시한 인원 정보. 2 싱글, 1 멀티, 9 협동
    free: bool
    price: int | None  # 지금 가격(원). 살 수 없는 게임은 None
    original_price: int | None  # 할인 전 가격(원)
    discount: int  # 할인율(%)
    discount_end: int | None  # 할인이 끝나는 시각(유닉스 시간)
    positive: int  # 긍정 평가 비율(%)
    reviews: int  # 평가 수
    review_label: str  # 예: "매우 긍정적"
    korean: bool
    adult_only: bool


def read_cache(key: str):
    """저장해 둔 정보를 꺼낸다. 없거나 유효 시간이 지났으면 None."""
    with closing(open_cache()) as conn:
        row = conn.execute("SELECT value FROM cache WHERE key = ? AND expires > ?", (key, time.time())).fetchone()
    return json.loads(row[0]) if row else None


def write_cache(key: str, value, expires: float) -> None:
    """정보를 저장하고, 유효 시간이 지난 것은 지운다."""
    with closing(open_cache()) as conn, conn:
        conn.execute("DELETE FROM cache WHERE expires <= ?", (time.time(),))
        conn.execute("INSERT OR REPLACE INTO cache VALUES (?, ?, ?)", (key, json.dumps(value), expires))


def open_cache() -> sqlite3.Connection:
    conn = sqlite3.connect(CACHE)
    conn.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT, expires REAL)")
    return conn


def fetch(method: str, body: dict) -> dict:
    """스팀 API에 요청하고 결과를 돌려준다."""
    url = f"{API}/{method}/v1/?{urllib.parse.urlencode({'input_json': json.dumps(body)})}"
    request = urllib.request.Request(url, headers={"User-Agent": "steam-deals-mcp/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)["response"]
    except urllib.error.HTTPError as error:
        reason = "요청이 너무 많음" if error.code in (403, 429) else f"HTTP {error.code}"
        raise SteamError(f"스팀이 요청을 거절함: {reason}") from error
    except (OSError, ValueError, KeyError) as error:
        raise SteamError(f"스팀에서 정보를 받지 못함: {error}") from error


def fetch_games(key: str, method: str, body: dict, seconds: int) -> list[Game]:
    """게임 목록을 캐시에서 꺼내고, 없으면 스팀에 요청해서 저장한다."""
    saved = read_cache(key)
    if saved is None:
        items = fetch(method, {**body, "context": CONTEXT, "data_request": DETAILS}).get("store_items", [])
        saved = [parse_item(item) for item in items if item.get("name")]
        # 할인이 끝나면 가격이 틀려지므로, 가장 먼저 끝나는 할인까지만 저장해 둔다
        now = time.time()
        ends = [game["discount_end"] for game in saved if game["discount_end"] and game["discount_end"] > now]
        write_cache(key, saved, min([now + seconds, *ends]))
    # JSON은 번호를 글자로 저장하므로 숫자로 되돌린다
    return [Game(**{**game, "tags": {int(tag): weight for tag, weight in game["tags"].items()}}) for game in saved]


def parse_item(item: dict) -> dict:
    """스팀이 준 게임 정보에서 필요한 것만 남긴다."""
    option = item.get("best_purchase_option") or {}
    review = (item.get("reviews") or {}).get("summary_filtered") or {}
    tags = {tag["tagid"]: tag.get("weight", 0) for tag in item.get("tags", [])}
    top = max(tags.values(), default=0) or 1
    price = int(option["final_price_in_cents"]) // 100 if "final_price_in_cents" in option else None
    ends = [sale["discount_end_date"] for sale in option.get("active_discounts", []) if sale.get("discount_end_date")]
    return {
        "appid": item["appid"],
        "name": item["name"],
        "tags": {tag: round(weight / top, 3) for tag, weight in tags.items()},
        "players": (item.get("categories") or {}).get("supported_player_categoryids", []),
        "free": bool(item.get("is_free")),
        "price": price,
        "original_price": int(option.get("original_price_in_cents", 0)) // 100 or price,
        "discount": option.get("discount_pct", 0),
        "discount_end": min(ends, default=None),
        "positive": review.get("percent_positive", 0),
        "reviews": review.get("review_count", 0),
        "review_label": review.get("review_score_label", "평가 없음"),
        "korean": any(
            language.get("elanguage") == KOREAN and language.get("supported")
            for language in item.get("supported_languages", [])
        ),
        "adult_only": ADULT_ONLY in item.get("content_descriptorids", []),
    }


def popular_games(tag: int | None, kind: str) -> list[Game]:
    """장르 하나에서 인기 게임 200개를 찾는다. kind는 all(전체), sale(할인 중), free(무료).

    예산이나 싫어하는 장르는 여기서 거르지 않는다. 그래야 조건이 바뀌어도 저장해 둔 목록을 다시 쓸 수 있다.
    """
    filters: dict = {"released_only": True, "type_filters": {"include_games": True}}
    if tag:
        filters["tagids_must_match"] = [{"tagids": [str(tag)]}]
    if kind == "sale":
        filters["price_filters"] = {"min_discount_percent": 1}
    elif kind == "free":
        filters["price_filters"] = {"only_free_items": True}
    query = {"start": 0, "count": 200, "sort": POPULAR, "filters": filters}
    return fetch_games(f"popular:{kind}:{tag}", "IStoreQueryService/Query", {"query": query}, PRICE_SECONDS)


def search_name(name: str) -> list[Game]:
    """이름으로 게임을 찾는다."""
    body = {
        "query_name": "search",
        "search_term": name,
        "max_results": 10,
        "filters": {"type_filters": {"include_games": True}},
    }
    return fetch_games(f"name:{name.casefold()}", "IStoreQueryService/SearchSuggestions", body, PRICE_SECONDS)


def games_by_id(appids: list[int]) -> list[Game]:
    """게임 번호로 지금 가격과 정보를 한꺼번에 찾는다."""
    if not appids:
        return []
    key = "games:" + ",".join(str(appid) for appid in sorted(appids))
    body = {"ids": [{"appid": appid} for appid in appids]}
    return fetch_games(key, "IStoreBrowseService/GetItems", body, PRICE_SECONDS)


def game_tags(appids: list[int]) -> list[dict[int, float]]:
    """게임 번호로 장르를 찾는다. 취향을 계산할 때 쓴다."""
    found = []
    for appid in appids:
        key = f"tags:{appid}"
        tags = read_cache(key)
        if tags is None:
            games = games_by_id([appid])
            tags = games[0].tags if games else {}
            if tags:
                write_cache(key, tags, time.time() + NAME_SECONDS)
        found.append({int(tag): weight for tag, weight in tags.items()})
    return found


def tag_names() -> dict[int, str]:
    """스팀 장르 번호와 한국어 이름. 예: {122: "RPG", ...}"""
    tags = read_cache("tag_names")
    if tags is None:
        tags = {tag["tagid"]: tag["name"] for tag in fetch("IStoreService/GetTagList", {"language": "koreana"})["tags"]}
        write_cache("tag_names", tags, time.time() + NAME_SECONDS)
    return {int(tag): name for tag, name in tags.items()}
