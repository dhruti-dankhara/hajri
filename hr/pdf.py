from functools import cache
from io import BytesIO
from itertools import groupby
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A5, landscape
from reportlab.pdfbase.pdfmetrics import registerFont, stringWidth
from reportlab.pdfbase.ttfonts import TTFont, shapeStr
from reportlab.pdfgen.canvas import Canvas

from .money import rupees

INK, LINE = HexColor("#29143f"), HexColor("#d3c1ec")
FONTS = Path(__file__).parent / "pdf_fonts"
# Unicode gives each Indian script a block of 128 letters. Hindi and Marathi are Devanagari, Punjabi is Gurmukhi.
SCRIPTS = dict(enumerate(
    ["Devanagari", "Bengali", "Gurmukhi", "Gujarati", "Oriya", "Tamil", "Telugu", "Kannada", "Malayalam"],
    start=0x0900 // 128,
))


@cache
def noto(name):
    """Loads a bundled font the first time it is needed."""
    registerFont(TTFont(name, FONTS / f"{name}.ttf"))
    return name


def font_for(letter, plain):
    """Helvetica is built into every PDF reader but has only Western letters. Noto covers the rest."""
    if script := SCRIPTS.get(ord(letter) // 128):
        return noto(f"NotoSans{script}-Bold")
    try:
        letter.encode("cp1252")
        return plain
    except UnicodeEncodeError:
        return noto("NotoSans-Bold")


def runs(text, plain):
    """Splits text into (font, piece). Spaces and joiners stay with the letters before them."""
    fonts, font = [], None
    for letter in text:
        if font is None or letter not in " \u200c\u200d":
            font = font_for(letter, plain)
        fonts.append((font, letter))
    return [(font, "".join(letter for _, letter in group)) for font, group in groupby(fonts, key=lambda pair: pair[0])]


def join_letters(font, piece, size):
    """The letters of Indian scripts join and change shape. drawString(shaping=True) does nothing without
    the rlbidi package, so the text is shaped here. Returns (text to draw, width)."""
    if not font.startswith("Noto"):
        return piece, stringWidth(piece, font, size)
    shaped = shapeStr(piece, font, size, force=True)
    return shaped, sum(letter.x_advance for letter in shaped.__shapeData__) * size / 1000


def text_width(text, plain, size):
    return sum(join_letters(font, piece, size)[1] for font, piece in runs(text, plain))


def wrap(text, plain, size, width):
    lines = [""]
    for word in text.split():
        longer = f"{lines[-1]} {word}".strip()
        if lines[-1] and text_width(longer, plain, size) > width:
            lines.append(word)
        else:
            lines[-1] = longer
    return lines


def draw_name(page, x, y, text, plain, size, width):
    """Draws a name in the space it has: smaller when it is long, and on two lines at most. Returns the last y."""
    while size > 4:
        lines = wrap(text, plain, size, width)
        if len(lines) <= 2 and all(text_width(line, plain, size) <= width for line in lines):
            break
        size -= 0.5
    for number, line in enumerate(lines):
        if number:
            y -= size * 1.25
        at = x
        for font, piece in runs(line, plain):
            page.setFont(font, size)
            shaped, wide = join_letters(font, piece, size)
            page.drawString(at, y, shaped)
            at += wide
    return y


def payslip_pdf(slip):
    """One payslip on half an A4 page, as bytes."""
    person = slip.employee
    file = BytesIO()
    width, height = landscape(A5)
    page = Canvas(file, pagesize=(width, height))
    page.setTitle(f"Payslip {person.code} {slip.month:%B %Y}")
    page.setFillColor(INK)
    page.setStrokeColor(LINE)
    left, right, y = 45, width - 45, height - 50

    title = f"Payslip, {slip.month:%B %Y}"
    page.setFont("Helvetica", 12)
    page.drawRightString(right, y, title)
    room = right - left - stringWidth(title, "Helvetica", 12) - 25
    y = draw_name(page, left, y, person.company.name, "Helvetica-Bold", 18, room) - 32
    y = draw_name(page, left, y, person.name, "Helvetica-Bold", 13, right - left) - 17
    y = draw_name(page, left, y, f"Employee code: {person.code}", "Helvetica", 11, right - left) - 27

    rows = [
        ("Monthly salary", f"Rs. {rupees(slip.salary)}"),
        ("Days in the month", str(slip.days_in_month)),
        ("Unpaid leave days", str(slip.unpaid_days)),
        ("Paid days", str(slip.paid_days)),
        ("Deduction for days not paid", f"Rs. {rupees(slip.cut)}"),
        ("Net pay", f"Rs. {rupees(slip.net)}"),
    ]
    if slip.days_not_employed:
        rows.insert(2, ("Days before joining or after leaving", str(slip.days_not_employed)))
    for label, value in rows:
        page.line(left, y + 17, right, y + 17)
        page.setFont("Helvetica-Bold" if label == "Net pay" else "Helvetica", 12)
        page.drawString(left, y, label)
        page.drawRightString(right, y, value)
        y -= 27
    page.setFont("Helvetica", 9)
    page.drawString(left, 34, "Created by a demo HR app. Tax, PF and other deductions are not included.")
    page.save()
    return file.getvalue()
