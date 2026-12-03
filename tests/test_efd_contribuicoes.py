from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from tax_reform_impact_simulator.efd_contribuicoes import EfdParseError, parse_efd

REFERENCE = Path(__file__).resolve().parents[1] / "examples/data/efd_contribuicoes_reference.txt"


def test_parse_reference_layout():
    data = parse_efd(REFERENCE.read_bytes())
    assert data.header.cod_ver == "006"
    assert data.header.start_date == date(2026, 1, 1)
    assert data.header.tax_regime_code == "1"
    documents = data.by_register("A100")
    assert len(documents) == 5
    assert documents[0].values["VL_DOC"] == Decimal("100000.00")
    assert documents[-1].values["VL_DOC"] is None
    assert documents[-1].values["NUM_DOC"] == "1003"
    assert data.by_register("A170")[0].parent_record_id == documents[0].record_id
    assert data.by_register("M200")[0].values["VL_TOT_CONT_REC"] == Decimal("1815.00")
    assert data.by_register("9999")[0].raw_line.startswith("|9999|")


@pytest.mark.parametrize(("old", "new", "error"), [
    (b"|0000|006|", b"|0000|020|", "LEIAUTE_NAO_SUPORTADO"),
    (b"|01012026|", b"|32012026|", "CAMPO_INVALIDO"),
    (b"|A010|", b"|S010|", "HIERARQUIA_INVALIDA"),
    (b"|9999|96|", b"|9999|95|", "ENCERRAMENTO_INVALIDO"),
])
def test_reports_invalid_input(old, new, error):
    with pytest.raises(EfdParseError, match=error):
        parse_efd(REFERENCE.read_bytes().replace(old, new, 1))


def test_keeps_alphanumeric_identifiers():
    data = parse_efd(REFERENCE.read_bytes().replace(b"99999999000191", b"12ABC34501DE35"))
    assert data.header.company_id == data.by_register("A010")[0].values["CNPJ"] == "12ABC34501DE35"


@pytest.mark.parametrize("number", ["1", "2"])
def test_multiple_items_and_duplicate_item_number(number):
    original = REFERENCE.read_bytes()
    item = next(line for line in original.splitlines() if line.startswith(b"|A170|"))
    second = item.replace(b"|A170|1|", f"|A170|{number}|".encode(), 1)
    edited = original.replace(item, item + b"\n" + second, 1).replace(b"|9999|96|", b"|9999|97|")
    if number == "1":
        with pytest.raises(EfdParseError, match="ITEM_DUPLICADO"):
            parse_efd(edited)
    else:
        first, second_row, *_ = parse_efd(edited).by_register("A170")
        assert first.parent_record_id == second_row.parent_record_id
        assert [first.values["NUM_ITEM"], second_row.values["NUM_ITEM"]] == ["1", "2"]
