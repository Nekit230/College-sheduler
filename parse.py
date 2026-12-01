import io
import re
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import pdfplumber
import requests

# --- НАСТРОЙКИ ---
PAGE_URL = "https://sustec.ru/raspisanie-ptk-ul-gagarina-7/"
GROUP_NAME = "ПР-255/б"
OUTPUT_FILE = "schedule.txt"
CHELYABINSK_TZ = timezone(timedelta(hours=5))

SWITCH_HOUR = 17

BELLS_MON = {"1": "09:25", "2": "11:10", "3": "13:15", "4": "15:00"}
BELLS_WEEKDAY = {
    "1": "08:30",
    "2": "10:15",
    "3": "12:30",
    "4": "14:15",
    "5": "16:00",
    "6": "17:45",
}
BELLS_SAT = {
    "1": "08:30",
    "2": "10:15",
    "3": "12:10",
    "4": "13:55",
    "5": "15:40",
    "6": "17:25",
}

DAYS_SHORT = {
    "ПОНЕДЕЛЬНИК": "ПН",
    "ВТОРНИК": "ВТ",
    "СРЕДА": "СР",
    "ЧЕТВЕРГ": "ЧТ",
    "ПЯТНИЦА": "ПТ",
    "СУББОТА": "СБ",
}

MONTHS_RU = {
    "янв": 1,
    "фев": 2,
    "мар": 3,
    "апр": 4,
    "май": 5,
    "мая": 5,
    "июн": 6,
    "июл": 7,
    "авг": 8,
    "сен": 9,
    "окт": 10,
    "ноя": 11,
    "дек": 12,
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
    ),
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
}


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text.replace("\n", " ")).strip()


def extract_date_from_text(text: str, now: datetime) -> date | None:
    # Заменяем "_" и "-" на пробелы, чтобы корректно ловить даты вида "_2 декаб_"
    normalized = re.sub(r"[_\-]+", " ", text.lower())
    m = re.search(r"(?<!\d)(\d{1,2})\s+([а-яё]{3,})", normalized)
    if not m:
        return None
    day = int(m.group(1))
    mon_prefix = m.group(2)[:3]
    month = MONTHS_RU.get(mon_prefix)
    if not month:
        return None

    year = now.year
    if now.month == 12 and month == 1:
        year += 1
    elif now.month == 1 and month == 12:
        year -= 1

    try:
        return datetime(year, month, day).date()
    except ValueError:
        return None


def format_header(raw_header: str) -> tuple[str, str]:
    upper = raw_header.upper()
    date_match = re.search(r"\d{1,2}\s+[А-ЯЁ]+", upper)
    date_str = date_match.group(0) if date_match else "РАСПИСАНИЕ"

    day_key = ""
    day_str = ""
    for full_day, short_day in DAYS_SHORT.items():
        if full_day in upper:
            day_key = full_day
            day_str = f" • {short_day}"
            break

    return f"{date_str}{day_str}", day_key


def clean_subject(text: str) -> str:
    text = re.sub(r"\.?\s+[А-ЯЁ][а-яё\-]+\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.?", "", text)
    text = re.sub(r"\s*\(1,2\)", "", text)
    return text.strip(" .")


def find_pdf_url() -> str:
    now = datetime.now(CHELYABINSK_TZ)
    fresh_url = f"{PAGE_URL}?nocache={int(time.time())}"
    resp = requests.get(fresh_url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    candidates = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = a.get_text(" ", strip=True)
        if ".pdf" in href.lower() and (
            "1-2" in text.lower() or "1-2" in href.lower()
        ):
            full_url = urljoin(PAGE_URL, href)
            parsed_date = extract_date_from_text(
                text, now
            ) or extract_date_from_text(href, now)
            candidates.append((parsed_date, text, full_url))
            print(
                f"Кандидат: [{text}] | дата={parsed_date} -> {full_url}"
            )

    if not candidates:
        raise RuntimeError("Ссылки на PDF для 1-2 курсов не найдены.")

    if len(candidates) == 1:
        return candidates[0][2]

    target_date = (
        now.date() + timedelta(days=1)
        if now.hour >= SWITCH_HOUR
        else now.date()
    )

    dated = [c for c in candidates if c[0] is not None]
    upcoming = sorted([c for c in dated if c[0] >= target_date], key=lambda x: x[0])

    if upcoming:
        chosen = upcoming[0]
        print(f"Выбран актуальный файл: [{chosen[1]}]")
        return chosen[2]

    if dated:
        chosen = sorted(dated, key=lambda x: x[0])[-1]
        return chosen[2]

    return candidates[-1][2]


def extract_pair_num(row: list) -> str | None:
    if not row:
        return None
    val = clean_text(row[0])
    m = re.match(r"^([1-6])(?:\D|$)", val)
    return m.group(1) if m else None


def is_new_group_header(row: list, group_col: int) -> bool:
    row_text = " ".join(clean_text(c) for c in row if c).lower()
    if "ауд" in row_text:
        return True
    start = max(1, group_col - 1)
    end = min(len(row), group_col + 2)
    for idx in range(start, end):
        cell_val = clean_text(row[idx])
        if re.match(r"^[А-ЯЁ]{2,4}-\d{2,3}", cell_val):
            return True
    return False


def parse_schedule(pdf_bytes: bytes) -> str:
    header_line = "РАСПИСАНИЕ"
    day_key = ""
    lessons = []

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        if pdf.pages:
            first_text = pdf.pages[0].extract_text() or ""
            for line in first_text.splitlines():
                if "РАСПИСАНИЕ" in line.upper():
                    header_line, day_key = format_header(clean_text(line))
                    break

        for page in pdf.pages:
            tables = page.extract_tables() or []
            if not tables:
                tables = page.extract_tables(
                    {"vertical_strategy": "text", "horizontal_strategy": "text"}
                ) or []

            for table in tables:
                for r_idx, row in enumerate(table):
                    if not row:
                        continue
                    for c_idx, cell in enumerate(row):
                        if cell and GROUP_NAME.lower() in clean_text(cell).lower():
                            for sub_row in table[r_idx + 1 :]:
                                if not sub_row:
                                    continue
                                if is_new_group_header(sub_row, c_idx):
                                    break

                                pair_num = extract_pair_num(sub_row)
                                if not pair_num:
                                    continue

                                # Ищем предмет в столбце группы или на 1 ячейку левее/правее (из-за объединённых ячеек)
                                subject_raw = ""
                                subj_col = c_idx
                                for offset in (0, -1, 1):
                                    idx = c_idx + offset
                                    if 1 <= idx < len(sub_row):
                                        val = clean_text(sub_row[idx])
                                        if val and not re.fullmatch(r"\d{1,3}|с/з", val.lower()):
                                            subject_raw = val
                                            subj_col = idx
                                            break

                                subject = clean_subject(subject_raw)

                                room = ""
                                for next_cell in sub_row[subj_col + 1 : subj_col + 5]:
                                    val = clean_text(next_cell)
                                    if val:
                                        room = val
                                        break

                                if subject:
                                    lessons.append((pair_num, subject, room))
                            break
                    if lessons:
                        break
                if lessons:
                    break
            if lessons:
                break

    if day_key == "ПОНЕДЕЛЬНИК":
        bells = BELLS_MON
    elif day_key == "СУББОТА":
        bells = BELLS_SAT
    else:
        bells = BELLS_WEEKDAY

    lines = [f"[b][c=#C4B5FD]{header_line}[/c][/b]"]

    if day_key == "ПОНЕДЕЛЬНИК":
        lines.append(
            "[b][c=#A78BFA]•[/c][/b] [c=#94A3B8]08:30[/c]"
            " [c=#F8FAFC]Классный час[/c]"
        )

    if not lessons:
        lines.append("[c=#94A3B8]Пар нет[/c]")
    else:
        for num, subj, room in lessons:
            time_str = bells.get(num, "")
            room_str = f"  [c=#67E8F9]{room}[/c]" if room else ""
            lines.append(
                f"[b][c=#A78BFA]{num}[/c][/b]"
                f" [c=#94A3B8]{time_str}[/c]{room_str}"
            )
            lines.append(f"[c=#F8FAFC]{subj}[/c]")

    return "\n".join(lines)


def main():
    pdf_url = find_pdf_url()
    print(f"Скачиваю PDF: {pdf_url}")
    pdf_resp = requests.get(
        f"{pdf_url}?nocache={int(time.time())}", headers=HEADERS, timeout=30
    )
    pdf_resp.raise_for_status()

    result = parse_schedule(pdf_resp.content)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(result + "\n")

    print("Результат:\n" + result)


if __name__ == "__main__":
    main()
