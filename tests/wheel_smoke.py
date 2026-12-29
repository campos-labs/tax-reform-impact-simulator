"""Verifica a distribuição instalada com as entradas sintéticas copiadas."""

from argparse import ArgumentParser
from decimal import Decimal
from hashlib import sha256
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
import sys
from sysconfig import get_path

import tax_reform_impact_simulator
from tax_reform_impact_simulator import normalization
from tax_reform_impact_simulator.nfse_nacional import NFSE_102_REVISION, nfse_schema_hash


EXPECTED_BATCH_ID = "01de49908f6eaa92ce2683c0cde6a9d981493a74729c9b3f618961ff9c5baecc"


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("input_dir", type=Path)
    parser.add_argument("--december", type=Path)
    args = parser.parse_args()
    input_dir = args.input_dir

    if sys.prefix == sys.base_prefix:
        raise SystemExit("Use o Python do ambiente virtual isolado.")
    site_packages = Path(get_path("purelib")).resolve()
    print(f"Distribuição: {version('tax-reform-impact-simulator')}")
    print(f"lxml: {version('lxml')}")
    for module in (tax_reform_impact_simulator, normalization):
        origin = Path(module.__file__).resolve()
        if not origin.is_relative_to(site_packages):
            raise SystemExit(f"Importação fora do venv: {module.__name__} em {origin}")
        print(f"{module.__name__}: {origin}")

    package = files(tax_reform_impact_simulator)
    for resource in (
        "data/efd_contribuicoes_006.csv",
        "nfse_schemas/esquemas-xsd-v1.01-20260209.zip",
        "nfse_schemas/esquemas-xsd-v1.02-20261208.zip",
        "data/rtc_rules_v1.json",
    ):
        if not package.joinpath(resource).is_file():
            raise SystemExit(f"Recurso ausente: {resource}")
        print(f"Recurso: {resource}")

    new_schema = package.joinpath("nfse_schemas/esquemas-xsd-v1.02-20261208.zip")
    if sha256(new_schema.read_bytes()).hexdigest() != nfse_schema_hash(NFSE_102_REVISION):
        raise SystemExit("Pacote oficial da NFS-e 1.02 divergente.")
    efd = (input_dir / "efd_contribuicoes_reference.txt").read_bytes()
    documents = {
        path.name: path.read_bytes() for path in (input_dir / "nfse_nacional").glob("*.xml")
    }
    result = normalization.ingest_fiscal_batch(
        efd, documents, company_cnpj="99999999000191", competence="2026-01"
    )
    if not result.publishable:
        raise SystemExit(f"Lote não publicável: {result.issues}")
    if result.batch_id != EXPECTED_BATCH_ID:
        raise SystemExit(f"Identidade do lote: esperado {EXPECTED_BATCH_ID}, obtido {result.batch_id}.")

    if args.december:
        modern = normalization.ingest_fiscal_batch(
            (args.december / "efd_contribuicoes_reference.txt").read_bytes(),
            {p.name: p.read_bytes() for p in (args.december / "nfse_nacional").glob("*.xml")},
            company_cnpj="99999999000191", competence="2026-12",
        )
        if (not modern.publishable or modern.schema_revision != NFSE_102_REVISION
                or modern.coverage != result.coverage):
            raise SystemExit(f"Lote sintético 1.02 divergente: {modern.issues}")
        print(f"Lote 1.02: {modern.batch_id} (parser {modern.parser_version})")

    coverage = result.coverage
    for label, actual, expected in (
        ("Fontes", len(result.sources), 7),
        ("Documentos", len(result.documents), 5),
        ("Eventos", len(result.events), 1),
        ("Vínculos exatos", coverage.exact_links, 4),
        ("Vínculos alternativos", coverage.alternate_links, 1),
        ("Receita ativa", coverage.active_revenue, Decimal("150000.00")),
        ("Compras ativas", coverage.active_purchases, Decimal("60000.00")),
        ("Receita cancelada", coverage.cancelled_revenue, Decimal("25000.00")),
    ):
        if actual != expected:
            raise SystemExit(f"{label}: esperado {expected}, obtido {actual}.")

    print(f"Lote publicável: {result.batch_id} (parser {result.parser_version})")
    print(f"Fontes={len(result.sources)}, documentos={len(result.documents)}, eventos={len(result.events)}")
    print(f"Vínculos exatos={coverage.exact_links}, alternativos={coverage.alternate_links}")
    print(
        f"Receita ativa={coverage.active_revenue}, compras ativas={coverage.active_purchases}, "
        f"receita cancelada={coverage.cancelled_revenue}"
    )


if __name__ == "__main__":
    main()
