"""Leitura de NFS-e Nacional e eventos com XSD publicado e fixado por revisão."""

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from functools import cache
from hashlib import sha256
from importlib.resources import files
from io import BytesIO
from pathlib import PurePosixPath
import re
from zipfile import ZipFile

from lxml import etree

NFSE_SCHEMA_REVISION = "producao-20260209"
NFSE_SCHEMA_SOURCE = (
    "https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/"
    "documentacao-atual/esquemas-xsd-v1.01-20260209.zip"
)
NFSE_SCHEMA_HASH = "e7935cbd9470527c6cc32984c1b2263e614183bf0139ce2733eaaed2de9a8072"
NFSE_102_REVISION = "producao-20261208"
NFSE_102_HASH = "1674752917cda3f7d7ba318c4550e2dd9a1c5af93009680f24f42616db4529e3"
_REVISIONS = {"1.01": NFSE_SCHEMA_REVISION, "1.02": NFSE_102_REVISION}
MAX_XML_BYTES = 10 * 1024 * 1024

_NAMESPACE = "http://www.sped.fazenda.gov.br/nfse"
_NS = f"{{{_NAMESPACE}}}"
_SCHEMA_BASE = "file:///nfse-schema/"


class NfseError(ValueError):
    """O arquivo não pertence à matriz de aceitação da NFS-e Nacional."""


@dataclass(frozen=True, slots=True)
class NfseDocument:
    key: str
    number: str
    dps_series: str
    dps_number: str
    competence: date
    issued_at: datetime
    processed_at: datetime
    environment: str
    emitter_cnpj: str | None
    emitter_cpf: str | None
    provider_cnpj: str | None
    provider_cpf: str | None
    taker_cnpj: str | None
    taker_cpf: str | None
    service_value: Decimal
    iss_value: Decimal | None
    pis_value: Decimal | None
    cofins_value: Decimal | None
    declared: dict[str, str]
    observed: dict[str, Decimal | None]
    regimes: dict[str, str]
    rtc: dict[str, str]
    fields: dict[str, str]
    xsd_adjustment: str | None = None


@dataclass(frozen=True, slots=True)
class NfseEvent:
    key: str
    event_id: str
    code: str
    occurred_at: datetime
    processed_at: datetime
    environment: str
    fields: dict[str, str]


def nfse_schema_hash(revision: str) -> str:
    """Retorna o SHA-256 do ZIP oficial homologado para a revisão informada."""
    if revision == NFSE_102_REVISION:
        return NFSE_102_HASH
    if revision != NFSE_SCHEMA_REVISION:
        raise NfseError("Revisão do XSD da NFS-e Nacional não suportada.")
    return NFSE_SCHEMA_HASH


class _SchemaResolver(etree.Resolver):
    """Resolve inclusões somente entre membros da revisão publicada."""

    def __init__(self, members: dict[str, bytes]) -> None:
        self.members = members

    def resolve(self, url: str, public_id: str | None, context):
        if public_id is not None:
            raise OSError("Referência externa em schema NFS-e.")
        name = url.removeprefix(_SCHEMA_BASE)
        if name not in self.members:
            raise OSError("Inclusão fora do pacote oficial NFS-e.")
        return self.resolve_string(self.members[name], context, base_url=_SCHEMA_BASE + name)


def _xml_parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        load_dtd=False,
        no_network=True,
        # A árvore fiscal deve reunir o texto antes e depois de comentários e PIs.
        remove_comments=True,
        remove_pis=True,
        huge_tree=False,
        recover=False,
    )


@cache
def _schema_members(revision: str) -> dict[str, bytes]:
    expected_hash = nfse_schema_hash(revision)
    if revision == NFSE_102_REVISION:
        prefix, filename = "1.02/", "esquemas-xsd-v1.02-20261208.zip"
    else:
        prefix, filename = "Schemas/1.01/", "esquemas-xsd-v1.01-20260209.zip"
    resource = files(__package__).joinpath("nfse_schemas", filename)
    data = resource.read_bytes()
    if sha256(data).hexdigest() != expected_hash:
        raise RuntimeError("O pacote local de XSD da NFS-e diverge do SHA-256 homologado.")
    with ZipFile(BytesIO(data)) as archive:
        return {
            PurePosixPath(name).name: archive.read(name)
            for name in archive.namelist()
            if name.startswith(prefix) and name.endswith(".xsd")
        }


@cache
def _schema(revision: str, root_name: str) -> etree.XMLSchema:
    members = _schema_members(revision)
    layout = "1.02" if revision == NFSE_102_REVISION else "1.01"
    filename = f"{root_name}_v{layout}.xsd"
    parser = _xml_parser()
    parser.resolvers.add(_SchemaResolver(members))
    xsd = etree.fromstring(members[filename], parser=parser, base_url=_SCHEMA_BASE + filename)
    return etree.XMLSchema(xsd)


def _element(parent: etree._Element, path: str) -> etree._Element | None:
    return parent.find("/".join(_NS + part for part in path.split("/")))


def _text(parent: etree._Element, path: str) -> str | None:
    element = _element(parent, path)
    return element.text if element is not None else None


def _required_text(parent: etree._Element, path: str) -> str:
    value = _text(parent, path)
    if value is None:
        raise NfseError(f"Campo obrigatório da NFS-e ausente: {path}.")
    return value


def _instant(parent: etree._Element, field: str) -> datetime:
    value = datetime.fromisoformat(_required_text(parent, field))
    if value.utcoffset() is None:
        raise NfseError(f"Data sem fuso horário em {field}.")
    return value


def _only_legacy_series_pattern(root: etree._Element, errors: etree._ListErrorLog) -> bool:
    """Confere a série quando o libxml2 interpreta as âncoras do XSD como literais."""
    series = _element(root, "infNFSe/DPS/infDPS/serie")
    if series is None or not re.fullmatch(r"0{0,4}[0-9]{1,5}", series.text or ""):
        return False
    path = root.getroottree().getpath(series)
    return len(errors) == 1 and all(
        error.type_name == "SCHEMAV_CVC_PATTERN_VALID"
        and error.path == path
        and r"^0{0,4}\d{1,5}$" in error.message
        for error in errors
    )


def _decimal(parent: etree._Element, path: str) -> Decimal | None:
    value = _text(parent, path)
    return Decimal(value) if value is not None else None


def _leaves(element: etree._Element, prefix: str) -> dict[str, str]:
    """Retém o caminho XML e a ordem de elementos repetidos de um grupo."""
    result: dict[str, str] = {}
    counts: dict[str, int] = {}
    for child in element.iterchildren(tag=_NS + "*"):
        name = child.tag.removeprefix(_NS)
        counts[name] = counts.get(name, 0) + 1
        part = name if counts[name] == 1 else f"{name}[{counts[name]}]"
        path = f"{prefix}/{part}"
        if len(child):
            result.update(_leaves(child, path))
        elif child.text is not None:
            result[path] = child.text
    return result


def _groups(parent: etree._Element, paths: tuple[str, ...], prefix: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in paths:
        child = _element(parent, path)
        if child is not None:
            result.update(_leaves(child, f"{prefix}/{path}"))
    return result


def _selected(parent: etree._Element, paths: tuple[str, ...], prefix: str) -> dict[str, str]:
    return {
        f"{prefix}/{path}": value
        for path in paths
        if (value := _text(parent, path)) is not None
    }


def _check_102_identifiers(inf: etree._Element, dps: etree._Element) -> None:
    """Recorte 1.02 de NFS-e regular emitida pelo prestador pessoa jurídica."""
    if _text(inf, "cStat") != "100" or _text(dps, "tpEmit") != "1" or _text(dps, "indDest") != "0":
        raise NfseError("A NFS-e 1.02 requer nota regular emitida pelo prestador e tomador como destinatário.")
    issuer = _required_text(inf, "emit/CNPJ")
    if issuer != _text(dps, "prest/CNPJ") or not re.fullmatch(r"[0-9A-Z]{12}[0-9]{2}", issuer):
        raise NfseError("Chave 1.02 incompatível com o CNPJ do prestador.")
    city = _required_text(dps, "cLocEmi")
    series = _required_text(dps, "serie").zfill(5)
    number = _required_text(dps, "nDPS").zfill(15)
    if dps.attrib["Id"] != f"DPS{city}2{issuer}{series}{number}":
        raise NfseError("Chave 1.02 incompatível com a identificação da DPS.")
    key = inf.attrib["Id"].removeprefix("NFS")
    prefix = city + _required_text(inf, "ambGer") + "2" + issuer + _required_text(inf, "nNFSe").zfill(13)
    if key[:36] != prefix or key[40:45] != series:
        raise NfseError("Chave 1.02 incompatível com o município, ambiente, número, série DPS ou emitente.")


def _document(root: etree._Element) -> NfseDocument:
    inf = _element(root, "infNFSe")
    if inf is None:
        raise NfseError("Grupo infNFSe ausente.")
    dps = _element(inf, "DPS/infDPS")
    if dps is None:
        raise NfseError("Grupo infDPS ausente.")
    if _element(dps, "subst") is not None or _element(dps, "chNFSeRej") is not None:
        raise NfseError("NFS-e de substituição ou vinculada a rejeição fora do recorte. Revise a cadeia documental.")
    if _element(dps, "IBSCBS/gRefNFSe") is not None:
        raise NfseError("NFS-e com operações referenciadas fora do recorte. Revise os documentos vinculados.")
    if root.get("versao") == "1.02":
        _check_102_identifiers(inf, dps)

    note = "infNFSe"
    dps_path = "infNFSe/DPS/infDPS"
    observed = {
        "iss_value": _decimal(inf, "valores/vISSQN"),
        "iss_base": _decimal(inf, "valores/vBC"),
        "iss_rate": _decimal(inf, "valores/pAliqAplic"),
        "withholding_total": _decimal(inf, "valores/vTotalRet"),
        "net_value": _decimal(inf, "valores/vLiq"),
        "pis_value": _decimal(dps, "valores/trib/tribFed/piscofins/vPis"),
        "cofins_value": _decimal(dps, "valores/trib/tribFed/piscofins/vCofins"),
        "pis_cofins_base": _decimal(dps, "valores/trib/tribFed/piscofins/vBCPisCofins"),
        "pis_rate": _decimal(dps, "valores/trib/tribFed/piscofins/pAliqPis"),
        "cofins_rate": _decimal(dps, "valores/trib/tribFed/piscofins/pAliqCofins"),
        "irrf_withheld": _decimal(dps, "valores/trib/tribFed/vRetIRRF"),
        "csll_withheld": _decimal(dps, "valores/trib/tribFed/vRetCSLL"),
        "inss_withheld": _decimal(dps, "valores/trib/tribFed/vRetCP"),
        "rtc_base": _decimal(inf, "IBSCBS/valores/vBC"),
        "ibs_state_value": _decimal(inf, "IBSCBS/totCIBS/gIBS/gIBSUFTot/vIBSUF"),
        "ibs_municipal_value": _decimal(inf, "IBSCBS/totCIBS/gIBS/gIBSMunTot/vIBSMun"),
        "ibs_value": _decimal(inf, "IBSCBS/totCIBS/gIBS/vIBSTot"),
        "cbs_value": _decimal(inf, "IBSCBS/totCIBS/gCBS/vCBS"),
    }
    return NfseDocument(
        key=inf.attrib["Id"].removeprefix("NFS"),
        number=_required_text(inf, "nNFSe"),
        dps_series=_required_text(dps, "serie"),
        dps_number=_required_text(dps, "nDPS"),
        competence=date.fromisoformat(_required_text(dps, "dCompet")),
        issued_at=_instant(dps, "dhEmi"),
        processed_at=_instant(inf, "dhProc"),
        environment=_required_text(dps, "tpAmb"),
        emitter_cnpj=_text(inf, "emit/CNPJ"),
        emitter_cpf=_text(inf, "emit/CPF"),
        provider_cnpj=_text(dps, "prest/CNPJ"),
        provider_cpf=_text(dps, "prest/CPF"),
        taker_cnpj=_text(dps, "toma/CNPJ"),
        taker_cpf=_text(dps, "toma/CPF"),
        service_value=Decimal(_required_text(dps, "valores/vServPrest/vServ")),
        iss_value=observed["iss_value"],
        pis_value=observed["pis_value"],
        cofins_value=observed["cofins_value"],
        declared=_groups(dps, ("serv", "valores"), dps_path),
        observed=observed,
        regimes=_groups(dps, ("prest/regTrib",), dps_path),
        rtc={
            **_groups(inf, ("IBSCBS",), note),
            **_groups(dps, ("IBSCBS",), dps_path),
            **_selected(inf, ("verCalcIBSCBS",), note),
        },
        fields={
            "NFSe/@versao": root.attrib["versao"],
            f"{note}/@Id": inf.attrib["Id"],
            f"{dps_path}/@Id": dps.attrib["Id"],
            **_selected(dps, ("finNFSe", "indDest"), dps_path),
            **_selected(
                inf,
                ("ambGer", "cLocIncid", "cStat", "dhProc", "nDFSe", "emit/CNPJ", "emit/CPF"),
                note,
            ),
            **_selected(
                dps,
                (
                    "tpAmb", "tpEmit", "cLocEmi", "prest/CNPJ", "prest/CPF", "prest/NIF",
                    "toma/CNPJ", "toma/CPF", "toma/NIF", "toma/cNaoNIF", "toma/IM",
                ),
                dps_path,
            ),
        },
    )


def _event(root: etree._Element) -> NfseEvent:
    inf = _element(root, "infEvento")
    if inf is None:
        raise NfseError("Grupo infEvento ausente.")
    ped = _element(inf, "pedRegEvento/infPedReg")
    if ped is None:
        raise NfseError("Grupo infPedReg ausente.")
    cancellation = _element(ped, "e101101")
    if cancellation is None:
        raise NfseError("Somente o evento 101101 de cancelamento de NFS-e é suportado.")
    key = _required_text(ped, "chNFSe")
    event_id = inf.attrib["Id"]
    sequence = _required_text(inf, "nSeqEvento")
    if event_id != f"EVT{key}101101{sequence}" or ped.attrib["Id"] != f"PRE{key}101101":
        raise NfseError("Identificadores do evento divergem da chave ou sequência.")
    return NfseEvent(
        key=key,
        event_id=event_id,
        code="101101",
        occurred_at=_instant(ped, "dhEvento"),
        processed_at=_instant(inf, "dhProc"),
        environment=_required_text(ped, "tpAmb"),
        fields={
            "evento/@versao": root.attrib["versao"],
            "infEvento/@Id": event_id,
            **_selected(inf, ("ambGer", "nSeqEvento", "dhProc", "nDFSe"), "infEvento"),
            **_selected(
                ped,
                ("tpAmb", "CNPJAutor", "CPFAutor", "chNFSe"),
                "infEvento/pedRegEvento/infPedReg",
            ),
            **_leaves(cancellation, "infEvento/pedRegEvento/infPedReg/e101101"),
        },
    )


def parse_nfse(content: bytes, *, revision: str | None = None) -> NfseDocument | NfseEvent:
    """Valida uma nota ou evento contra o XSD da revisão selecionada, sem rede."""
    if revision is not None:
        nfse_schema_hash(revision)
    if len(content) > MAX_XML_BYTES:
        raise NfseError("O XML da NFS-e excede o limite de 10 MiB.")

    try:
        root = etree.fromstring(content, parser=_xml_parser())
    except etree.XMLSyntaxError as exc:
        raise NfseError(f"XML da NFS-e malformado na linha {exc.lineno}.") from None

    if root.getroottree().docinfo.doctype:
        raise NfseError("Declaração DOCTYPE não permitida no XML da NFS-e.")
    if not root.tag.startswith(_NS):
        raise NfseError("Namespace da NFS-e Nacional inválido.")

    root_name = root.tag.removeprefix(_NS)
    version = root.get("versao")
    if root_name not in ("NFSe", "evento") or version not in _REVISIONS:
        raise NfseError("Tipo ou versão do XML da NFS-e Nacional não suportado.")
    if revision is not None and revision != _REVISIONS[version]:
        raise NfseError("Revisão solicitada incompatível com a versão do XML.")
    revision = _REVISIONS[version]

    try:
        _schema(revision, root_name).assertValid(root)
    except etree.DocumentInvalid as exc:
        if revision == NFSE_SCHEMA_REVISION and root_name == "NFSe" and _only_legacy_series_pattern(root, exc.error_log):
            return replace(_document(root), xsd_adjustment="SERIE_DPS_XSD_20260209")
        error = exc.error_log.last_error
        suffix = f" (linha {error.line}, {error.type_name})" if error is not None else ""
        raise NfseError(f"XML incompatível com o XSD {revision}{suffix}.") from None

    record = _document(root) if root_name == "NFSe" else _event(root)
    if revision == NFSE_102_REVISION and record.processed_at.date() < date(2026, 12, 8):
        raise NfseError("Processamento anterior à disponibilização do leiaute nacional 1.02 em produção.")
    return record
