from pathlib import Path

import pytest


DATA = Path(__file__).resolve().parents[1] / "examples" / "data"


@pytest.fixture
def fiscal_inputs() -> tuple[bytes, dict[str, bytes]]:
    efd = (DATA / "efd_contribuicoes_reference.txt").read_bytes()
    documents = {path.name: path.read_bytes() for path in (DATA / "nfse_nacional").glob("*.xml")}
    return efd, documents
