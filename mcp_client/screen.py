"""AI의 답을 검은 창(cmd, PowerShell)에서 읽기 좋게 바꾼다."""

import os
import re
import shutil
import sys
import unicodedata

COLOR = sys.stdout.isatty()  # 화면에 바로 보여 줄 때만 색을 쓴다
if COLOR and os.name == "nt":
    os.system("")  # cmd에서 색이 나오게 켠다

NAME, PRICE, DIM = "1;96", "93", "90"  # 굵은 하늘색, 노란색, 회색
GOOD, MIXED, BAD, TAGS = "92", "33", "91", "35"  # 초록색, 어두운 노란색, 빨간색, 보라색


def paint(text: str, color: str) -> str:
    return f"\033[{color}m{text}\033[0m" if COLOR else text


def tidy(text: str) -> str:
    """검은 창에서는 기호 그대로 보이는 마크다운을 없앤다."""
    text = re.sub(r"[ \t]*\[[^\]\n]*\]\((https?://[^)\s]+)\)", r"\n   \1", text)  # [글자](주소) → 다음 줄에 주소
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)  # **굵게** → 굵게
    text = re.sub(r"^#+[ \t]+", "", text, flags=re.MULTILINE)  # 제목 표시
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def width(text: str) -> int:
    """화면에서 차지하는 칸 수. 한글은 두 칸이다."""
    return sum(2 if unicodedata.east_asian_width(letter) in "WF" else 1 for letter in text)


def wrap(line: str, limit: int) -> list[str]:
    """낱말 중간이 잘리지 않게 줄을 바꾼다. 이어지는 줄은 첫 줄과 같은 만큼 들여 쓴다."""
    indent = " " * (len(line) - len(line.lstrip()))
    lines, now = [], indent
    for word in line.split():
        if now.strip() and width(now) + 1 + width(word) > limit:
            lines.append(now)
            now = indent
        now += word if not now.strip() else f" {word}"
    return [*lines, now]


def show(text: str) -> str:
    """정리한 답에 줄바꿈과 색을 넣는다. 게임 이름은 하늘색, 가격은 노란색, 주소는 회색이다.

    평가는 긍정적이면 초록색, 복합적이면 어두운 노란색, 부정적이면 빨간색이다. 한국어 미지원도 빨간색이다.
    """
    limit = min(shutil.get_terminal_size().columns - 1, 90)
    result: list[str] = []
    after_name = False
    for line in text.splitlines():
        is_name = bool(re.match(r"\d+\. ", line))
        if is_name and result and result[-1]:
            result.append("")  # 게임 사이를 한 줄 띄운다
        if is_name:
            color = NAME
        elif line.strip().startswith("http"):
            color = DIM
        elif after_name and re.search(r"\d원|무료", line):
            color = PRICE
        elif review := re.match(r"\s+.*(긍정적|복합적|부정적) \(\d+%", line):
            color = {"긍정적": GOOD, "복합적": MIXED, "부정적": BAD}[review.group(1)]
        elif line.strip().startswith(("태그:", "인원:")):
            color = TAGS
        else:
            color = ""
        for part in wrap(line, limit):
            head, missing, tail = part.partition("한국어: 미지원")
            pieces = ((head, color), (missing, BAD), (tail, color))
            result.append("".join(paint(piece, hue) if piece and hue else piece for piece, hue in pieces))
        after_name = is_name
    return "\n".join(result)
