import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

from zoneinfo import ZoneInfo

# httpx / bs4 는 크롤링 경로에서만 쓴다. 웹훅은 JSON 만 읽으므로
# 콜드 스타트 비용을 아끼려고 모듈 최상단에서 불러오지 않는다.

logger = logging.getLogger(__name__)

KST = ZoneInfo("Asia/Seoul")
# 서버리스에서는 작업 디렉터리가 프로젝트 루트가 아닐 수 있어 파일 기준 절대경로를 쓴다.
DATA_PATH = Path(__file__).resolve().parent / "data" / "meditation.json"
CRAWL_URL = "https://www.woorichurch.org/modu/ov/ov_meditation.asp?ov_date={date}&Page=1"

# 원본 사이트는 며칠 뒤 묵상까지 미리 올려 둔다. 오늘 것만 받으면 GitHub Actions
# 예약 실행이 몇 시간씩 밀릴 때마다 그동안 어제 날짜가 나가므로, 오늘부터
# PREFETCH_DAYS 일 뒤까지 미리 받아 둔다. 그러면 자정에 이미 오늘 데이터가 배포돼 있다.
PREFETCH_DAYS = 2
# 미리 받은 날짜(오늘~모레) + 대체용 과거 날짜 2개
MAX_ENTRIES = PREFETCH_DAYS + 3


def load_json() -> dict:
    if not DATA_PATH.exists():
        return {}
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def save_to_json(date_str: str, data: dict) -> None:
    contents = load_json()
    contents[date_str] = data

    # 최신 MAX_ENTRIES 일치만 유지
    sorted_keys = sorted(contents.keys(), reverse=True)
    contents = {k: contents[k] for k in sorted_keys[:MAX_ENTRIES]}

    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    DATA_PATH.write_text(json.dumps(contents, ensure_ascii=False, indent=2), encoding="utf-8")


def _extract_text_with_br(tag) -> str:
    """Replace <br> tags with newlines and return the resulting text."""
    import re
    for br in tag.find_all("br"):
        br.replace_with("\n")
    text = tag.get_text(separator="")
    # 연속 빈 줄을 하나로 정리
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def _find_section_by_h4(soup, title: str):
    """Find a qt_cont_sec section whose h4.tit text matches title."""
    for section in soup.find_all("section", class_="qt_cont_sec"):
        h4 = section.find("h4", class_="tit")
        if h4 and h4.get_text(strip=True) == title:
            return section
    return None


def parse_meditation(html: str) -> dict:
    """Parse meditation HTML and return a dict with 6 keys."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")

    # title
    meditation_section = soup.find("section", class_="qt_meditation")
    if not meditation_section:
        raise ValueError("Missing qt_meditation section")
    sbj = meditation_section.find("p", class_="sbj")
    if not sbj:
        raise ValueError("Missing title (p.sbj)")
    title = sbj.get_text(strip=True)

    # bible_book + bible_ref: two p.word elements
    words = meditation_section.find_all("p", class_="word")
    if not words:
        raise ValueError("Missing bible_book (p.word)")
    word_text = words[0].get_text(strip=True)
    if ":" not in word_text:
        raise ValueError("Unexpected bible_book format")
    bible_book = word_text.split(":", 1)[1].strip()
    # bible_ref: 두 번째 p.word에서 절 정보 추출 (예: "창세기 14장 20절")
    bible_ref = ""
    if len(words) > 1:
        ref_text = words[1].get_text(strip=True)
        if ":" in ref_text:
            bible_ref = ref_text.split(":", 1)[1].strip()

    # summary: section with h4="본문 개요"
    summary = ""
    summary_section = _find_section_by_h4(soup, "본문 개요")
    if summary_section:
        summary_div = summary_section.find("div", class_="cont")
        if summary_div:
            summary = _extract_text_with_br(summary_div).strip()

    # bible_verse: section with h4="오늘의 한 구절", [개역개정] portion only
    verse_section = _find_section_by_h4(soup, "오늘의 한 구절")
    if not verse_section:
        raise ValueError("Missing section '오늘의 한 구절'")
    verse_div = verse_section.find("div", class_="cont")
    if not verse_div:
        raise ValueError("Missing div.cont in '오늘의 한 구절'")
    verse_raw = _extract_text_with_br(verse_div)
    # 개역개정과 새번역 모두 포함, 레이블을 깔끔하게 포맷팅
    lines = [line.strip() for line in verse_raw.strip().split("\n") if line.strip()]
    formatted = []
    for line in lines:
        if line == "[개역개정]":
            formatted.append("[개역개정]")
        elif line == "[새번역]":
            formatted.append("\n[새번역]")
        else:
            formatted.append(line)
    bible_verse = "\n".join(formatted).strip()

    # meditation: section with h4="한 구절 묵상"
    med_section = _find_section_by_h4(soup, "한 구절 묵상")
    if not med_section:
        raise ValueError("Missing section '한 구절 묵상'")
    med_div = med_section.find("div", class_="cont")
    if not med_div:
        raise ValueError("Missing div.cont in '한 구절 묵상'")
    meditation = _extract_text_with_br(med_div).strip()

    # question: section with h4="묵상질문"
    q_section = _find_section_by_h4(soup, "묵상질문")
    if not q_section:
        raise ValueError("Missing section '묵상질문'")
    q_div = q_section.find("div", class_="cont")
    if not q_div:
        raise ValueError("Missing div.cont in '묵상질문'")
    question = _extract_text_with_br(q_div).strip()

    # prayer: section with h4="심정이 통하는 기도", exclude "함께 기도" and after
    prayer_section = _find_section_by_h4(soup, "심정이 통하는 기도")
    if not prayer_section:
        raise ValueError("Missing section '심정이 통하는 기도'")
    prayer_div = prayer_section.find("div", class_="cont")
    if not prayer_div:
        raise ValueError("Missing div.cont in '심정이 통하는 기도'")
    prayer_raw = _extract_text_with_br(prayer_div)
    # "함께 기도" 부분도 포함, 줄바꿈 정리
    lines = [line.strip() for line in prayer_raw.strip().split("\n") if line.strip()]
    formatted = []
    for line in lines:
        if line.startswith("함께 기도"):
            formatted.append("\n" + line)
        else:
            formatted.append(line)
    prayer = "\n".join(formatted).strip()

    # 아직 안 올라온 날짜는 "등록된 성경 구절이 없습니다" 라는 빈 페이지가 온다.
    # 구조는 같아서 파싱은 되므로, 본문이 비었으면 저장하지 않도록 실패 처리한다.
    if not bible_verse or not meditation:
        raise ValueError(f"No meditation published yet ({title})")

    return {
        "title": title,
        "bible_book": bible_book,
        "bible_ref": bible_ref,
        "summary": summary,
        "bible_verse": bible_verse,
        "meditation": meditation,
        "question": question,
        "prayer": prayer,
    }


async def crawl_today(date_str: str) -> dict:
    """Fetch and parse meditation for the given date string (YYYY-MM-DD)."""
    import httpx

    url = CRAWL_URL.format(date=date_str)
    async with httpx.AsyncClient() as client:
        response = await client.get(url)
        response.raise_for_status()
    return parse_meditation(response.text)


async def crawl_and_save() -> bool:
    """오늘(KST)부터 PREFETCH_DAYS 일 뒤까지 묵상을 받아 저장한다.

    이미 있는 날짜는 건너뛴다. 오늘 데이터가 결국 없으면 False 를 돌려준다
    (워크플로를 실패로 표시해 알아챌 수 있게). 미래 날짜는 아직 안 올라왔을 수
    있으므로 실패해도 경고만 남긴다.
    """
    today = datetime.now(KST).date()
    dates = [(today + timedelta(days=i)).isoformat() for i in range(PREFETCH_DAYS + 1)]
    contents = load_json()

    for date_str in dates:
        if date_str in contents:
            logger.info("Data for %s already exists, skipping crawl.", date_str)
            continue
        try:
            data = await crawl_today(date_str)
        except Exception:
            if date_str == dates[0]:
                logger.exception("Failed to crawl meditation for today (%s).", date_str)
            else:
                logger.warning("Meditation for %s not available yet.", date_str, exc_info=True)
            continue
        save_to_json(date_str, data)
        logger.info("Saved meditation for %s.", date_str)

    return dates[0] in load_json()


if __name__ == "__main__":
    # GitHub Actions 가 이걸 실행해서 data/meditation.json 을 갱신하고 커밋한다.
    import asyncio
    import sys

    logging.basicConfig(level=logging.INFO)
    sys.exit(0 if asyncio.run(crawl_and_save()) else 1)
