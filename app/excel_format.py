"""Оформление итоговой книги, включая ранее сохранённые отчёты."""
from copy import copy
from io import BytesIO

from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell


def minimum_font(book, size=14):
    changed = False
    fonts = {}
    for sheet in book.worksheets:
        for row in sheet.iter_rows():
            scale = 1
            for cell in row:
                if isinstance(cell, MergedCell) or (cell.value is None and not cell.has_style):
                    continue
                old_size = cell.font.sz or 11
                if old_size >= size:
                    continue
                key = cell.style_id
                if key not in fonts:
                    font = copy(cell.font)
                    font.sz = size
                    fonts[key] = font
                cell.font = fonts[key]
                scale = max(scale, size / old_size)
                changed = True
            if scale > 1 and row[0].row in sheet.row_dimensions:
                dim = sheet.row_dimensions[row[0].row]
                if dim.height:
                    dim.height = min(409, dim.height * scale)
    return changed


def formatted_download(path):
    book = load_workbook(path)
    if not minimum_font(book):
        return None
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()
