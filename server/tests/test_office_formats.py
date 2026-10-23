"""P5-08: spreadsheets, presentations and CSV become text the knowledge base can cite."""

import base64
import io
import zipfile

import pytest

from mad_api.documents import PPTX, XLSX, DocumentError, decode, pptx_text, sniff, xlsx_text

S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'


def office(parts: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in parts.items():
            z.writestr(name, text)
    return buf.getvalue()


def workbook() -> bytes:
    return office(
        {
            "xl/workbook.xml": f'<workbook {S} {R}><sheets><sheet name="Ventas" sheetId="1" r:id="rId1"/>'
            f'<sheet name="Vacía" sheetId="2" r:id="rId2"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Target="worksheets/sheet2.xml"/>'
            "</Relationships>",
            "xl/sharedStrings.xml": f"<sst {S}><si><t>Producto</t></si><si><t>Precio</t></si><si><t>Café | molido</t></si></sst>",
            "xl/worksheets/sheet1.xml": f"<worksheet {S}><sheetData>"
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
            '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="C2"><v>12.5</v></c></row>'
            '<row r="3"><c r="A3" t="inlineStr"><is><t>Té</t></is></c></row>'
            "</sheetData></worksheet>",
            "xl/worksheets/sheet2.xml": f"<worksheet {S}><sheetData/></worksheet>",
        }
    )


def slide(*lines: str) -> str:
    paragraphs = "".join(f"<a:p><a:r><a:t>{line}</a:t></a:r></a:p>" for line in lines)
    return f"<p:sld {A} xmlns:p='p'>{paragraphs}</p:sld>"


def presentation() -> bytes:
    return office(
        {
            "ppt/presentation.xml": "<presentation/>",
            "ppt/slides/slide10.xml": slide("Cierre"),
            "ppt/slides/slide2.xml": slide("Plazos", "Diez días hábiles"),
            "ppt/slides/slide1.xml": slide("Permisos MADI"),
            "ppt/notesSlides/notesSlide2.xml": slide("Confirmar con legal"),
        }
    )


def test_spreadsheets_become_markdown_tables_per_sheet():
    data = workbook()
    assert sniff(data) == XLSX
    text = xlsx_text(data)
    assert text.startswith("## Hoja: Ventas")
    assert "| Producto | Precio |  |" in text and "| Café \\| molido |  | 12.5 |" in text and "| Té |  |  |" in text
    assert "Vacía" not in text  # an empty sheet adds nothing
    assert decode(base64.b64encode(data).decode()).text == text


def test_presentations_keep_slide_order_and_notes():
    data = presentation()
    assert sniff(data) == PPTX
    text = pptx_text(data)
    assert text.index("## Diapositiva 1") < text.index("Plazos") < text.index("Cierre")
    assert "Diez días hábiles\n\nNotas: Confirmar con legal" in text


def test_csv_and_broken_office_files():
    csv = base64.b64encode("nombre,precio\nCafé,12\n".encode()).decode()
    assert decode(csv, "text/csv").text.startswith("nombre,precio")
    empty_book = office({"xl/workbook.xml": f"<workbook {S}><sheets/></workbook>"})
    with pytest.raises(DocumentError, match="no values"):
        xlsx_text(empty_book)
    with pytest.raises(DocumentError, match="could not be read"):
        xlsx_text(office({"xl/workbook.xml": "<not xml"}))
    with pytest.raises(DocumentError, match="no text"):
        pptx_text(office({"ppt/presentation.xml": "<presentation/>"}))
