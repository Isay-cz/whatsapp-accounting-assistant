"""Un comprobante de ejemplo, sin datos reales (orden M4).

Lo usan la prueba de humo (`smoke_test.py`, en el servidor), la prueba `live` de
la lectura (por `api/tests/fixtures/sample_receipt.py`) y sirve para probar a
mano con el teléfono:

    python scripts/sample_receipt.py comprobante-ejemplo.pdf

Vive en `scripts/` y no en las pruebas porque la imagen ya no trae `tests/`
(orden B13) y al servidor solo se copia `scripts/`: así sigue siendo una sola
fuente.

Es un PDF mínimo escrito a mano (sin dependencias). Los datos son inventados:
el banco, los nombres, la cuenta y la clave de rastreo no existen.
"""

import sys

LINES = [
    "BANCO DE EJEMPLO, S.A.",
    "Comprobante de transferencia SPEI",
    "",
    "Fecha de operacion: 01/12/2026",
    "Monto: $1,234.50 MXN",
    "Concepto: Pago de honorarios noviembre",
    "Clave de rastreo: EJEMPLO123456789",
    "",
    "Ordenante: Empresa Ficticia S.A. de C.V.",
    "Beneficiario: Despacho de Prueba",
    "Banco beneficiario: Banco de Ejemplo",
    "Cuenta beneficiaria: ************4321",
    "",
    "Este documento es de prueba y no tiene validez.",
]

EXPECTED = {"amount": "1234.50", "date": "2026-12-01", "account_last4": "4321"}


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def sample_receipt_pdf() -> bytes:
    text_ops = ["BT", "/F1 12 Tf", "16 TL", "72 740 Td"]
    for line in LINES:
        text_ops.append(f"({_escape(line)}) Tj T*")
    text_ops.append("ET")
    stream = "\n".join(text_ops).encode("latin-1")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "comprobante-ejemplo.pdf"
    with open(path, "wb") as handle:
        handle.write(sample_receipt_pdf())
    print(f"Escrito {path}")
