"""Структурний розбір документа на блоки (диплом, п. 2.1: H_block(p, y1, y2, t)).

Кожна сторінка PDF / аркуш Excel / файл CSV стає блоком з унікальною геометричною адресою —
SHA-256 від (номер сторінки, вертикальні межі, тип блока, вміст). Адреса потрапляє в кожне поле
і в журнал аудиту, тож для будь-якої цифри відомо, з якого саме блока її зчитано.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
from pathlib import Path
from typing import Literal

from .models import LayoutBlockComponent


class DocumentLayoutMap:
    def __init__(self) -> None:
        self.blocks: dict[str, LayoutBlockComponent] = {}

    @staticmethod
    def compute_block_hash(page: int, y1: float, y2: float, block_type: str, payload: bytes) -> str:
        h = hashlib.sha256(f"{page}|{y1:.1f}|{y2:.1f}|{block_type}|".encode() + payload)
        return h.hexdigest()

    def insert(self, b: LayoutBlockComponent) -> None:
        self.blocks[b.block_hash] = b

    def locate(self, value: object) -> str:
        """Адреса блока, у текстовому шарі якого надруковано значення; інакше — перший блок документа."""
        if value is not None and self.blocks:
            variants = {str(value)}
            if isinstance(value, float):
                variants |= {f"{value:.2f}", f"{value:,.2f}".replace(",", " ").replace(".", ","),
                             f"{value:,.2f}"}
            for h, b in self.blocks.items():
                if any(v and v in b.content for v in variants):
                    return h
        return next(iter(self.blocks), "")


class LayoutParsingSystem:
    RENDER_SCALE = 2.0  # ≈144 dpi — достатньо для читання цифр мультимодальною моделлю

    def __init__(self) -> None:
        self.layout_map = DocumentLayoutMap()

    def parse(self, path: Path) -> list[LayoutBlockComponent]:
        self.layout_map = DocumentLayoutMap()  # нова мапа на кожен документ
        path = Path(path)
        ext = path.suffix.lower()
        if ext in {".csv", ".tsv", ".txt"}:
            blocks = [self._table_block(0, path.read_text(encoding="utf-8-sig", errors="replace"))]
        elif ext in {".xlsx", ".xlsm"}:
            blocks = self._xlsx(path)
        elif ext == ".pdf":
            blocks = self._pdf(path)
        elif ext in {".png", ".jpg", ".jpeg"}:
            data = path.read_bytes()
            blocks = [self._image_block(0, 0, 1, data, "")]
        else:
            raise ValueError(f"непідтримуваний формат: {ext}")
        for b in blocks:
            self.layout_map.insert(b)
        return blocks

    def _table_block(self, page: int, text: str) -> LayoutBlockComponent:
        h = self.layout_map.compute_block_hash(page, 0, 1, "table", text.encode())
        return LayoutBlockComponent(block_id=f"p{page}-table", page_num=page, y1=0, y2=1,
                                    block_type="table", block_hash=h, content=text)

    def _image_block(self, page: int, y1: float, y2: float, png: bytes, text: str) -> LayoutBlockComponent:
        btype: Literal["text", "image"] = "text" if text.strip() else "image"
        h = self.layout_map.compute_block_hash(page, y1, y2, btype, png)
        return LayoutBlockComponent(block_id=f"p{page}-{btype}", page_num=page, y1=y1, y2=y2, block_type=btype,
                                    block_hash=h, content=text, image_png_b64=base64.b64encode(png).decode())

    def _xlsx(self, path: Path) -> list[LayoutBlockComponent]:
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True, read_only=True)
        out = []
        for i, ws in enumerate(wb.worksheets):
            buf = io.StringIO()
            w = csv.writer(buf)
            buf.write(f"# Аркуш: {ws.title}\n")
            for row in ws.iter_rows(values_only=True):
                if any(v is not None for v in row):
                    w.writerow(["" if v is None else v for v in row])
            out.append(self._table_block(i, buf.getvalue()))
        return out

    def _pdf(self, path: Path) -> list[LayoutBlockComponent]:
        import pypdfium2 as pdfium
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        pdf = pdfium.PdfDocument(str(path))
        out = []
        for i, page in enumerate(pdf):
            text = (reader.pages[i].extract_text() or "") if i < len(reader.pages) else ""
            img = page.render(scale=self.RENDER_SCALE).to_pil()
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            out.append(self._image_block(i, 0, 1, buf.getvalue(), text))
        return out
