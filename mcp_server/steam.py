"""스팀 상점에서 게임과 할인 정보를 가져온다. API 키는 필요 없다.

상점 페이지가 쓰는 주소라서 공식 문서가 없다. 스팀이 화면을 바꾸면 parse_row를 고쳐야 할 수 있다.
"""

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

STORE = "https://store.steampowered.com"
CACHE_SECONDS = 600  # 같은 요청은 10분 동안 다시 보내지 않는다

# 스팀이 게임마다 표시한 인원 정보의 번호
PLAYERS = {"single": 2, "multi": 1, "coop": 9}
# 멀티플레이어, 협동, 온라인 협동, 대규모 멀티플레이어 태그. 싱글 게임을 찾을 때 뺀다
MULTI_TAGS = {3859, 1685, 3843, 128}

_cache: dict[str, tuple[float, object]] = {}


class SteamError(Exception):
    """스팀에서 정보를 받지 못했을 때."""


@dataclass
class Game:
    appid: int
    name: str
    tags: list[int]
    price: int  # 지금 가격(원)
    original_price: int  # 할인 전 가격(원)
    discount: int  # 할인율(%)
    free: bool  # 무료 게임인지. 출시 전 게임도 가격이 0이라서 따로 확인한다
    review: str  # 예: "매우 긍정적 (91%)"
    positive: int | None  # 긍정 평가 비율(%)


def fetch(path: str, params: dict | None = None):
    """스팀에 요청하고 JSON을 돌려준다. 최근에 받은 것이 있으면 그것을 쓴다."""
    url = f"{STORE}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
    saved = _cache.get(url)
    if saved and time.monotonic() - saved[0] < CACHE_SECONDS:
        return saved[1]
    request = urllib.request.Request(url, headers={"User-Agent": "steam-deals-mcp/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        reason = "요청이 너무 많음" if error.code in (403, 429) else f"HTTP {error.code}"
        raise SteamError(f"스팀이 요청을 거절함: {reason}") from error
    except (OSError, ValueError) as error:
        raise SteamError(f"스팀에 연결하지 못함: {error}") from error
    _cache[url] = (time.monotonic(), data)
    return data


def tag_names() -> dict[int, str]:
    """스팀 태그 번호와 한국어 이름. 예: {122: "RPG", ...}"""
    return {tag["tagid"]: tag["name"] for tag in fetch("/tagdata/populartags/koreana")}


def search(
    term: str = "",
    on_sale: bool = False,
    tag: int | None = None,
    without: set[int] = frozenset(),
    max_price: int | None = None,
    only_free: bool = False,
    players: str | None = None,
) -> list[Game]:
    """스팀 상점에서 게임을 최대 50개 검색한다. 한국 가격(원)으로 나온다."""
    params = {"query": "", "start": 0, "count": 50, "infinite": 1, "cc": "KR", "l": "koreana"}
    params["category1"] = 998  # 게임만 (사운드트랙, DLC 제외)
    if term:
        params["term"] = term
    if on_sale:
        params["specials"] = 1
    if tag:
        params["tags"] = tag
    if players:
        params["category3"] = PLAYERS[players]
        if players == "single":
            without = without | MULTI_TAGS  # 싱글도 되는 멀티 게임이 많아서 뺀다
    if without:
        params["untags"] = ",".join(str(tag_id) for tag_id in sorted(without))
    if only_free:
        params["maxprice"] = "free"
    elif max_price:
        params["maxprice"] = max_price  # 스팀은 이때 무료 게임을 빼고 보여 준다
    page = fetch("/search/results/", params).get("results_html", "")
    games = [parse_row(row) for row in page.split("<a ")[1:]]
    return [game for game in games if game]


def parse_row(row: str) -> Game | None:
    """검색 결과 한 줄(HTML)에서 게임 정보를 꺼낸다. 묶음 상품처럼 게임 하나가 아닌 것은 건너뛴다."""

    def pick(pattern: str) -> str:
        match = re.search(pattern, row, re.DOTALL)
        return html.unescape(match.group(1)).strip() if match else ""

    appid, name = pick(r'data-ds-appid="(\d+)"'), pick(r'class="title">(.*?)</span>')
    if not appid or not name:
        return None
    price = int(pick(r'data-price-final="(\d+)"') or 0) // 100
    original = re.sub(r"\D", "", pick(r'class="discount_original_price">(.*?)</div>'))
    review = pick(r'class="search_review_summary[^"]*" data-tooltip-html="(.*?)"')
    percent = re.search(r"(\d+)%", review)
    label = review.split("<br>")[0]
    return Game(
        appid=int(appid),
        name=name,
        tags=json.loads(pick(r'data-ds-tagids="(\[.*?\])"') or "[]"),
        price=price,
        original_price=int(original) if original else price,
        discount=int(pick(r'data-discount="(\d+)"') or 0),
        free='class="discount_final_price free"' in row,
        review=(f"{label} ({percent.group(1)}%)" if percent else label) or "평가 없음",
        positive=int(percent.group(1)) if percent else None,
    )
