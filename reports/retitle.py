"""Новый титульный лист для отчёта ЛР N по образцу титула ЛР1.

Берёт первую страницу reports/lr1/report_новый_титул.pdf, заменяет номер работы и тему, ставит её вместо первой
страницы reports/lrN/report.pdf и пишет reports/lrN/report_новый_титул.pdf.

Запуск (pymupdf в проект не входит):
    uv run --no-project --with pymupdf python reports/retitle.py 2
"""

import sys
import unicodedata
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent
# Liberation Serif совпадает с Times New Roman по метрикам и содержит кириллицу (лицензия SIL OFL).
FONT = ROOT / "fonts" / "LiberationSerif-Bold.ttf"
OUT_NAME = "report_новый_титул.pdf"

TOPICS = {
    2: ["Механизмы распределения задач и координации", "в многоагентной системе"],
    3: ["Разрешение конфликтов интересов и дефицита", "ресурсов в многоагентной системе"],
    4: ["Устойчивость многоагентной системы", "к неблагоприятным сценариям"],
}


def find_pdf(folder: Path, name: str) -> Path:
    """Имя файла на диске может быть в другой нормализации Unicode."""
    want = unicodedata.normalize("NFC", name)
    for p in folder.iterdir():
        if unicodedata.normalize("NFC", p.name) == want:
            return p
    raise FileNotFoundError(folder / name)


def main(n: int) -> None:
    template = pymupdf.open(find_pdf(ROOT / "lr1", OUT_NAME))
    report = pymupdf.open(ROOT / f"lr{n}" / "report.pdf")

    out = pymupdf.open()
    out.insert_pdf(template, from_page=0, to_page=0)
    page = out[0]

    # Жирные строки заголовка в образце: «ОТЧЕТ ПО ЛАБОРАТОРНОЙ РАБОТЕ №1» и две строки темы.
    spans = [
        s
        for b in page.get_text("dict")["blocks"]
        for line in b.get("lines", [])
        for s in line["spans"]
        if "Bold" in s["font"] and s["text"].strip()
    ]
    assert len(spans) == 3, [s["text"] for s in spans]
    size = spans[0]["size"]
    baselines = [s["origin"][1] for s in spans]
    center = (spans[0]["bbox"][0] + spans[0]["bbox"][2]) / 2

    for s in spans:
        page.add_redact_annot(pymupdf.Rect(s["bbox"]))
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)

    font = pymupdf.Font(fontfile=str(FONT))
    lines = [f"ОТЧЕТ ПО ЛАБОРАТОРНОЙ РАБОТЕ №{n}", *TOPICS[n]]
    for text, y in zip(lines, baselines):
        w = font.text_length(text, fontsize=size)
        page.insert_text((center - w / 2, y), text, fontsize=size, fontname="libserb", fontfile=str(FONT))

    out.insert_pdf(report, from_page=1)
    dst = ROOT / f"lr{n}" / OUT_NAME
    out.save(dst, garbage=3, deflate=True)
    print(f"{dst}: {out.page_count} стр.")


if __name__ == "__main__":
    main(int(sys.argv[1]))
