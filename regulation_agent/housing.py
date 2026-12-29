"""Resolve housing allowance limits from country and grade cells."""
import re
import unicodedata


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", text)).lower()


def housing_limit_question(question):
    text = compact(question)
    if any(word in text for word in ("임시임차", "임시체재", "사무소임차", "사무실임차",
                                     "보증금", "소개료", "이사비", "현지직원")):
        return False
    return any(word in text for word in ("상한", "한도", "얼마", "최대", "지원액", "지원금")) and (
        any(word in text for word in ("주거비", "주택임차", "주택임대", "숙소임차"))
        or ("임차료" in text and bool(re.search(r"\d급", text)))
    )


def table_entries(chunk):
    if not any("직원주택임차료상한" in compact(block["text"])
               for block in chunk["blocks"][:3] if block["type"] == "paragraph"):
        return
    unit = None
    for block in chunk["blocks"]:
        if block["type"] == "paragraph" and re.search(r"단위\s*:", block["text"]):
            unit = block["text"]
        if block["type"] != "table" or not unit:
            continue
        country = ""
        last_country_row = -1
        for index, row in enumerate(block["rows"]):
            cells = {cell["address"].get("colAddr"): cell for cell in row}
            if "0" in cells:
                country_cell = cells["0"]
                country = country_cell["text"].strip()
                last_country_row = index + int(country_cell["span"].get("rowSpan", 1)) - 1
            if not country or index > last_country_row or not {"1", "2"} <= cells.keys():
                continue
            grade_label = cells["1"]["text"].strip()
            match = re.fullmatch(r"(\d+)\s*급?(?:\s*[-–~∼]\s*(\d+)\s*급?)?", grade_label)
            if not match:
                continue
            low = int(match[1])
            high = int(match[2] or match[1])
            yield country, low, high, grade_label, cells["2"]["text"].strip(), unit, block["source"]


def resolve_housing_limit(question, versions):
    grades = {int(grade) for grade in re.findall(r"(?<!\d)(\d{1,2})\s*급", question)}
    if len(grades) != 1 or re.search(r"\d\s*[-–~∼]\s*\d+\s*급", question):
        return None, "주택임차료 상한을 확인할 국가와 직원 직급 한 가지를 알려주세요."
    grade = next(iter(grades))
    query = compact(question)
    matches = []
    countries = set()
    for doc, chunks, effective in versions:
        for chunk in chunks:
            for country, low, high, label, amount, unit, location in table_entries(chunk):
                if compact(country) not in query:
                    continue
                countries.add(country)
                if low <= grade <= high and amount:
                    matches.append((country, label, amount, unit, location, doc, chunk, effective))

    # Prefer specific names when a shorter country label is part of a matched longer one.
    countries = {country for country in countries if not any(
        country != other and compact(country) in compact(other) for other in countries
    )}
    matches = [entry for entry in matches if entry[0] in countries]
    if len(countries) > 1:
        return None, "여러 국가가 확인됩니다. 적용할 국가를 하나 지정해 주세요."
    if len(matches) != 1:
        return None, "기준일에 적용되는 기준표에서 해당 국가와 직급의 상한을 하나로 확인할 수 없습니다. 국가와 직급을 확인해 주세요."

    country, label, amount, unit, location, doc, chunk, effective = matches[0]
    if not re.fullmatch(r"\d{1,3}(?:,\d{3})*|\d+", amount):
        return None, "해당 국가와 직급의 기준표가 정액 상한을 제시하지 않아 금액을 자동으로 확정할 수 없습니다."
    if re.search(r"US\s*\$\s*/\s*월", unit, re.I):
        monthly = f"월 미화 {amount}달러"
    elif "현지화/월" in compact(unit):
        monthly = f"월 {amount} (현지 통화)"
    else:
        return None, "기준표의 통화 또는 지급 단위를 확인할 수 없어 금액을 확정할 수 없습니다."
    answer = (f"{country} {grade}급의 주택임차료 기준표상 상한은 {monthly}입니다. "
              "실제 지원액은 실임차료와 동반가족 인원 등 별도 적용 조건을 확인해야 합니다.")
    excerpt = f"{chunk['metadata']['heading']}\n{unit}\n국가 | 직급 | 임차료 상한선\n{country} | {label} | {amount}"
    source = {
        "chunk_id": chunk["chunk_id"], "doc_id": doc["doc_id"], "version_id": doc["version_id"],
        "title": doc["title"], "revision_date": doc["revision_date"], "effective_date": effective,
        "article_no": chunk["logical_key"], "paragraph": None, "source_file": doc["source_file"],
        "page_start": chunk["metadata"].get("page_start"), "page_end": chunk["metadata"].get("page_end"),
        "locations": [location], "excerpt": excerpt, "excerpt_truncated": False,
    }
    return source, answer
