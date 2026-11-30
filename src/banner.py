"""Scalable ASCII pixel banner supporting BOTH Latin and Cyrillic track titles."""

from __future__ import annotations

import re

# Clean 5-row ASCII bitmap glyphs (width varies 3..5 cols).
# `#` is rendered as dense ASCII/block foreground on transparent background.
GLYPHS_5: dict[str, tuple[str, ...]] = {
    " ": ("   ", "   ", "   ", "   ", "   "),
    "-": ("   ", "   ", "###", "   ", "   "),
    "_": ("   ", "   ", "   ", "   ", "###"),
    ".": (" ", " ", " ", " ", "#"),
    ",": (" ", " ", " ", "#", ","),
    ":": (" ", "#", " ", "#", " "),
    "!": ("#", "#", "#", " ", "#"),
    "?": ("###", "  #", " ##", "   ", " # "),
    "'": ("#", "#", " ", " ", " "),
    "+": ("   ", " # ", "###", " # ", "   "),
    "*": ("# #", " # ", "# #", "   ", "   "),
    "/": ("  #", "  #", " # ", "#  ", "#  "),
    "&": (" ## ", "#  #", " ## ", "#  #", " ## "),
    "(": (" #", "# ", "# ", "# ", " #"),
    ")": ("# ", " #", " #", " #", "# "),
    # Digits
    "0": (" ### ", "#  ##", "# # #", "##  #", " ### "),
    "1": (" # ", "## ", " # ", " # ", "###"),
    "2": (" ### ", "#   #", "  ## ", " #   ", "#####"),
    "3": ("#### ", "    #", " ### ", "    #", "#### "),
    "4": ("#  # ", "#  # ", "#####", "   # ", "   # "),
    "5": ("#####", "#    ", "#### ", "    #", "#### "),
    "6": (" ### ", "#    ", "#### ", "#   #", " ### "),
    "7": ("#####", "   # ", "  #  ", " #   ", " #   "),
    "8": (" ### ", "#   #", " ### ", "#   #", " ### "),
    "9": (" ### ", "#   #", " ####", "    #", " ### "),
    # Latin A-Z
    "A": (" ### ", "#   #", "#####", "#   #", "#   #"),
    "B": ("#### ", "#   #", "#### ", "#   #", "#### "),
    "C": (" ####", "#    ", "#    ", "#    ", " ####"),
    "D": ("#### ", "#   #", "#   #", "#   #", "#### "),
    "E": ("#####", "#    ", "#### ", "#    ", "#####"),
    "F": ("#####", "#    ", "#### ", "#    ", "#    "),
    "G": (" ####", "#    ", "#  ##", "#   #", " ####"),
    "H": ("#   #", "#   #", "#####", "#   #", "#   #"),
    "I": ("###", " # ", " # ", " # ", "###"),
    "J": ("  ###", "   # ", "   # ", "#  # ", " ##  "),
    "K": ("#   #", "#  # ", "###  ", "#  # ", "#   #"),
    "L": ("#    ", "#    ", "#    ", "#    ", "#####"),
    "M": ("#   #", "## ##", "# # #", "#   #", "#   #"),
    "N": ("#   #", "##  #", "# # #", "#  ##", "#   #"),
    "O": (" ### ", "#   #", "#   #", "#   #", " ### "),
    "P": ("#### ", "#   #", "#### ", "#    ", "#    "),
    "Q": (" ### ", "#   #", "# # #", "#  # ", " ## #"),
    "R": ("#### ", "#   #", "#### ", "#  # ", "#   #"),
    "S": (" ####", "#    ", " ### ", "    #", "#### "),
    "T": ("#####", "  #  ", "  #  ", "  #  ", "  #  "),
    "U": ("#   #", "#   #", "#   #", "#   #", " ### "),
    "V": ("#   #", "#   #", "#   #", " # # ", "  #  "),
    "W": ("#   #", "#   #", "# # #", "## ##", "#   #"),
    "X": ("#   #", " # # ", "  #  ", " # # ", "#   #"),
    "Y": ("#   #", " # # ", "  #  ", "  #  ", "  #  "),
    "Z": ("#####", "   # ", "  #  ", " #   ", "#####"),
    # Cyrillic А-Я + Ё
    "А": (" ### ", "#   #", "#####", "#   #", "#   #"),
    "Б": ("#####", "#    ", "#### ", "#   #", "#### "),
    "В": ("#### ", "#   #", "#### ", "#   #", "#### "),
    "Г": ("#####", "#    ", "#    ", "#    ", "#    "),
    "Д": ("  ## ", " #  #", " #  #", "#####", "#   #"),
    "Е": ("#####", "#    ", "#### ", "#    ", "#####"),
    "Ё": (" # # ", "#####", "#### ", "#    ", "#####"),
    "Ж": ("# # #", " ### ", "  #  ", " ### ", "# # #"),
    "З": ("#### ", "    #", " ### ", "    #", "#### "),
    "И": ("#   #", "#  ##", "# # #", "##  #", "#   #"),
    "Й": (" # # ", "#  ##", "# # #", "##  #", "#   #"),
    "К": ("#   #", "#  # ", "###  ", "#  # ", "#   #"),
    "Л": ("  ###", " #  #", " #  #", "#   #", "#   #"),
    "М": ("#   #", "## ##", "# # #", "#   #", "#   #"),
    "Н": ("#   #", "#   #", "#####", "#   #", "#   #"),
    "О": (" ### ", "#   #", "#   #", "#   #", " ### "),
    "П": ("#####", "#   #", "#   #", "#   #", "#   #"),
    "Р": ("#### ", "#   #", "#### ", "#    ", "#    "),
    "С": (" ####", "#    ", "#    ", "#    ", " ####"),
    "Т": ("#####", "  #  ", "  #  ", "  #  ", "  #  "),
    "У": ("#   #", " # # ", "  #  ", " #   ", "#    "),
    "Ф": (" ### ", "# # #", " ### ", "  #  ", "  #  "),
    "Х": ("#   #", " # # ", "  #  ", " # # ", "#   #"),
    "Ц": ("#  # ", "#  # ", "#  # ", "#### ", "    #"),
    "Ч": ("#   #", "#   #", " ####", "    #", "    #"),
    "Ш": ("# # #", "# # #", "# # #", "# # #", "#####"),
    "Щ": ("# # #", "# # #", "# # #", "#####", "    #"),
    "Ъ": ("##   ", " #   ", " ### ", " #  #", " ### "),
    "Ы": ("#   #", "#   #", "### #", "# # #", "### #"),
    "Ь": ("#    ", "#    ", "###  ", "#  # ", "###  "),
    "Э": ("#### ", "    #", " ####", "    #", "#### "),
    "Ю": ("#  ## ", "# #  #", "###  #", "# #  #", "#  ## "),
    "Я": (" ####", "#   #", " ####", " #  #", "#   #"),
}

_JUNK_RE = re.compile(
    r"\s*[\(\[](?:official\s*(?:music\s*)?(?:video|audio|lyric\w*|visualizer)|"
    r"lyrics?|prod\.?[^\)\]]*|hd|4k|hq|mv|clip)[\)\]]",
    re.IGNORECASE,
)


def clean_song_title(raw_title: str, artist: str = "") -> tuple[str, str]:
    """Extract clean `(song_name, display_artist)` for the big banner."""
    title = _JUNK_RE.sub("", raw_title or "").strip()
    for sep in (" — ", " – ", " - ", " // "):
        if sep in title:
            left, right = title.split(sep, 1)
            left, right = left.strip(), right.strip()
            if left and right:
                return right, left or artist
    return title or "UNKNOWN", artist


def build_banner_5(text: str, fill_top: str = "#", fill_mid: str = "#", fill_bot: str = "=") -> list[str]:
    """Rasterize `text` into 5 ASCII lines."""
    up = (text or "").upper()
    cols_per_row: list[list[str]] = [[], [], [], [], []]
    for ch in up:
        g = GLYPHS_5.get(ch)
        if g is None:
            if ch.isspace():
                g = GLYPHS_5[" "]
            else:
                continue
        for r in range(5):
            glyph_row = g[r]
            if r == 0:
                glyph_row = glyph_row.replace("#", fill_top)
            elif r == 4:
                glyph_row = glyph_row.replace("#", fill_bot)
            else:
                glyph_row = glyph_row.replace("#", fill_mid)
            cols_per_row[r].append(glyph_row)
    if not cols_per_row[0]:
        return [""] * 5
    return [" ".join(r) for r in cols_per_row]


def compress_5_to_3(lines5: list[str]) -> list[str]:
    """Scale a 5-row bitmap down into a crisp 3-row half-block/ASCII banner."""
    if len(lines5) < 5 or not lines5[0]:
        return ["", "", ""]
    w = len(lines5[0])
    pairs = [(lines5[0], lines5[1]), (lines5[2], lines5[3])]
    out: list[str] = []
    for top, bot in pairs:
        row = []
        for x in range(w):
            a = top[x] != " "
            b = bot[x] != " "
            row.append("█" if (a and b) else ("▀" if a else ("▄" if b else " ")))
        out.append("".join(row))
    bot_row = "".join("▀" if lines5[4][x] != " " else " " for x in range(w))
    out.append(bot_row)
    return out


def scale_5_to_10(lines5: list[str]) -> list[str]:
    """Scale a 5-row bitmap up 2x (10 rows tall, 2x wider) for micro-font HD grids."""
    if len(lines5) < 5 or not lines5[0]:
        return [""] * 10
    out: list[str] = []
    for row in lines5:
        doubled = "".join(ch * 2 for ch in row)
        out.append(doubled)
        out.append(doubled)
    return out

