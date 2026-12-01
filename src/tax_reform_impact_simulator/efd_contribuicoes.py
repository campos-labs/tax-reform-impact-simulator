"""Leitura posicional do recorte EFD-Contribuições 006."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import cache
from hashlib import sha256
from importlib.resources import files
from io import StringIO
from typing import TypeAlias
import csv
import json
import re


Value: TypeAlias = str | date | Decimal | None
_RESOURCE = "data/efd_contribuicoes_006.csv"
_PARENTS = {
    "0110": "0001", "0140": "0001", "0150": "0140",
    "A010": "A001", "A100": "A010", "A170": "A100",
    "M200": "M001", "M600": "M001",
}


class EfdParseError(ValueError):
    def __init__(self, code: str, source_line: int, register: str, field: str = ""):
        self.code, self.source_line, self.register, self.field = code, source_line, register, field
        location = f"linha {source_line}, registro {register}" + (f", campo {field}" if field else "")
        super().__init__(f"{code}: {location}.")


@dataclass(frozen=True)
class EfdHeader:
    company_id: str
    cod_ver: str
    start_date: date
    end_date: date
    tax_regime_code: str | None


@dataclass(frozen=True)
class EfdRecord:
    register: str
    source_line: int
    record_id: str
    parent_record_id: str | None
    raw_line: str
    raw_values: tuple[str, ...]
    values: dict[str, Value]


@dataclass(frozen=True)
class EfdData:
    header: EfdHeader
    records: tuple[EfdRecord, ...]
    source_sha256: str
    encoding: str

    def by_register(self, code: str) -> tuple[EfdRecord, ...]:
        return tuple(record for record in self.records if record.register == code)

    @property
    def movement_blocks_outside_scope(self) -> tuple[str, ...]:
        """Identifica movimento ou dados complementares fora do recorte."""
        blocks = set()
        for record in self.records:
            block, code = record.register[0], record.register[1:]
            if block not in "CDFIP1" or code == "990":
                continue
            if code != "001" or record.raw_values[1:2] == ("0",):
                blocks.add(block)
        return tuple(sorted(blocks))


@dataclass(frozen=True)
class _Field:
    index: int
    name: str
    kind: str
    required: bool


@cache
def _catalog():
    content = files(__package__).joinpath(_RESOURCE).read_bytes()
    rows = StringIO(content.decode("utf-8"))
    hierarchy = {}
    for line in rows:
        if line.startswith("# Hierarchy: "):
            hierarchy = json.loads(line.removeprefix("# Hierarchy: "))
        elif line.rstrip() == "sep=,":
            break
    reader = csv.reader(rows)
    next(reader)
    by_register = defaultdict(list)
    for row in reader:
        by_register[row[12]].append(_Field(int(row[13]) - 1, row[14], row[15], row[16] == "True"))
    if set(by_register) != {"0000", *_PARENTS}:
        raise RuntimeError("Catálogo EFD incompleto.")
    return by_register, hierarchy, sha256(content).hexdigest()


def efd_layout_hash() -> str:
    return _catalog()[2]


def _typed_value(raw: str, field: _Field):
    if field.kind == "date":
        if not re.fullmatch(r"[0-9]{8}", raw):
            raise ValueError("Data inválida.")
        return datetime.strptime(raw, "%d%m%Y").date()
    if field.kind == "float":
        if not re.fullmatch(r"[0-9]+(?:,[0-9]+)?", raw):
            raise ValueError("Valor decimal inválido.")
        return Decimal(raw.replace(",", "."))
    return raw


def parse_efd(content: bytes) -> EfdData:
    """Lê os registros e preserva a linha e a posição dos campos de origem."""
    try:
        text, encoding = content.decode("utf-8-sig"), "utf-8-sig" if content.startswith(b"\xef\xbb\xbf") else "utf-8"
    except UnicodeDecodeError:
        text, encoding = content.decode("iso-8859-1"), "iso-8859-1"
    raw_lines = text.splitlines()
    if not raw_lines or not raw_lines[0].startswith("|0000|"):
        raise EfdParseError("CABECALHO_AUSENTE", 1, "0000")
    if raw_lines[0].split("|")[2] != "006":
        raise EfdParseError("LEIAUTE_NAO_SUPORTADO", 1, "0000", "COD_VER")

    specs, levels, _ = _catalog()
    digest = sha256(content).hexdigest()
    parents = {}
    item_numbers = set()
    records = []
    regime = None
    seen_0110 = False
    for line_number, raw_line in enumerate(raw_lines, 1):
        fields = raw_line.split("|")
        if len(fields) < 3 or fields[0] or fields[-1] or not re.fullmatch(r"[A-Z0-9]{4}", fields[1]):
            raise EfdParseError("LINHA_INVALIDA", line_number, "")
        raw = tuple(fields[1:-1])
        code = raw[0]
        if code == "0000" and line_number != 1:
            raise EfdParseError("CABECALHO_DUPLICADO", line_number, code)
        level = levels.get(code)
        if level is not None:
            for obsolete in [n for n in parents if n >= level]:
                del parents[obsolete]
        parent = parents.get(level - 1) if level else None
        if code in _PARENTS and (parent is None or parent.register != _PARENTS[code]):
            raise EfdParseError("HIERARQUIA_INVALIDA", line_number, code)
        values = {}
        fieldspec = specs.get(code)
        if fieldspec:
            if len(raw) > max(field.index for field in fieldspec) + 1:
                raise EfdParseError("CAMPOS_EXCEDENTES", line_number, code)
            cancelled = code == "A100" and len(raw) > 4 and raw[4] == "02"
            if code == "A100" and (len(raw) < 5 or raw[1] not in {"0", "1"} or raw[4] not in {"00", "02"}):
                raise EfdParseError("OPERACAO_OU_SITUACAO_NAO_SUPORTADA", line_number, code)
            for field in fieldspec:
                value = raw[field.index] if field.index < len(raw) else ""
                if not value and field.required and (not cancelled or field.name in {"IND_OPER", "IND_EMIT", "COD_SIT", "NUM_DOC"}):
                    raise EfdParseError("CAMPO_OBRIGATORIO_AUSENTE", line_number, code, field.name)
                try:
                    values[field.name] = _typed_value(value, field) if value else None
                except ValueError as exc:
                    raise EfdParseError("CAMPO_INVALIDO", line_number, code, field.name) from exc
        if code == "0110":
            if seen_0110:
                raise EfdParseError("REGIME_DUPLICADO", line_number, code)
            regime, seen_0110 = values["COD_INC_TRIB"], True
        if code == "A170":
            item = (parent.record_id, values["NUM_ITEM"])
            if item in item_numbers:
                raise EfdParseError("ITEM_DUPLICADO", line_number, code, "NUM_ITEM")
            item_numbers.add(item)
        record = EfdRecord(code, line_number, f"{digest}:{line_number}", parent.record_id if parent else None, raw_line, raw, values)
        records.append(record)
        if level is not None:
            parents[level] = record

    heading = records[0].values
    if records[-1].register != "9999" or records[-1].raw_values[1:] != (str(len(records)),):
        raise EfdParseError("ENCERRAMENTO_INVALIDO", len(records), records[-1].register)
    if not seen_0110 or heading["DT_INI"] > heading["DT_FIN"]:
        raise EfdParseError("CONTEXTO_INVALIDO", 1, "0000")
    if not re.fullmatch(r"[A-Z0-9]{12}[0-9]{2}", heading["CNPJ"]):
        raise EfdParseError("CNPJ_INVALIDO", 1, "0000", "CNPJ")
    return EfdData(
        EfdHeader(heading["CNPJ"], heading["COD_VER"], heading["DT_INI"], heading["DT_FIN"], regime),
        tuple(records), digest, encoding,
    )
