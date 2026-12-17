"""El comprobante de ejemplo vive en `scripts/sample_receipt.py`, para que la
prueba de humo lo use en el servidor sin que la imagen traiga `tests/` (B13).
Aquí solo se carga desde el repo."""

import importlib.util
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[3] / "scripts" / "sample_receipt.py"
_spec = importlib.util.spec_from_file_location("scripts_sample_receipt", _SOURCE)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

EXPECTED = _module.EXPECTED
LINES = _module.LINES
sample_receipt_pdf = _module.sample_receipt_pdf
