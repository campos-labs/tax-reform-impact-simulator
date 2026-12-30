"""Produz lotes sintéticos equivalentes em dezembro de 2026. Assinaturas sem validade."""

from argparse import ArgumentParser
import json
from pathlib import Path
import re

from lxml import etree


DATA = Path(__file__).resolve().parents[1] / "examples" / "data"
NS = "{http://www.sped.fazenda.gov.br/nfse}"


def _adapt(root):
    root.set("versao", "1.02")
    if root.tag == NS + "evento":
        root.find(".//" + NS + "pedRegEvento").set("versao", "1.02")
        return
    root.find(".//" + NS + "DPS").set("versao", "1.02")
    dps = root.find(".//" + NS + "infDPS")
    purpose = etree.Element(NS + "finNFSe")
    purpose.text = "0"
    dps.find(NS + "tpEmit").addnext(purpose)
    destination = etree.Element(NS + "indDest")
    destination.text = "0"
    dps.find(NS + "serv").addprevious(destination)
    service = dps.find(".//" + NS + "cServ")
    service.append(service.find(NS + "xDescServ"))
    rtc = dps.find(NS + "IBSCBS")
    if rtc is not None:
        rtc.remove(rtc.find(NS + "finNFSe"))
        rtc.remove(rtc.find(NS + "indDest"))
        group = rtc.find(".//" + NS + "gIBSCBS")
        group.getparent().extend(list(group))
        group.getparent().remove(group)


def generate(layout="1.02"):
    """Retorna EFD, mapa nome→XML e correspondência entre as chaves de janeiro e dezembro."""
    if layout not in ("1.01", "1.02"):
        raise ValueError("Leiaute desconhecido.")
    originals = {p.name: p.read_bytes() for p in sorted((DATA / "nfse_nacional").glob("*.xml"))}
    keys = {}
    for data in originals.values():
        match = re.search(rb'Id="NFS([0-9]{50})"', data)
        if match:
            old = match[1].decode()
            suffix = "00001AB12" if layout == "1.02" else "123456789"
            keys[old] = old[:36] + "2612" + suffix + old[-1]

    def rekey(data):
        for old, new in keys.items():
            data = data.replace(old.encode(), new.encode())
        return data

    efd = rekey((DATA / "efd_contribuicoes_reference.txt").read_bytes())
    efd = re.sub(rb"(?<=\|)(\d\d)012026(?=\|)", rb"\g<1>122026", efd)
    efd = efd.replace(b"|05122026|", b"|10122026|")
    documents = {}
    for name, data in originals.items():
        root = etree.fromstring(rekey(data).replace(b"2026-01-05", b"2026-12-10").replace(b"2026-01-", b"2026-12-"))
        if layout == "1.02":
            _adapt(root)
        documents[name] = etree.tostring(root, encoding="UTF-8", xml_declaration=True)
    return efd, documents, keys


def projection(keys, month):
    config = json.loads((DATA / f"scenarios_2027_{month}.json").read_text("utf8"))
    config["source"] = "Ensaio de dezembro de 2026 com preços líquidos preservados."
    for scenario in config["scenarios"]:
        scenario["operations"] = {keys[key]: value for key, value in scenario["operations"].items()}
    return config


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--layout", choices=["1.01", "1.02"], default="1.02")
    args = parser.parse_args()
    efd, documents, keys = generate(args.layout)
    output = args.destination
    (output / "nfse_nacional").mkdir(parents=True, exist_ok=False)
    (output / "efd_contribuicoes_reference.txt").write_bytes(efd)
    for name, data in documents.items():
        (output / "nfse_nacional" / name).write_bytes(data)
    (output / "keys.json").write_text(json.dumps(keys, indent=2), encoding="utf8")
    for month in ("feb", "mar"):
        (output / f"scenarios_2027_{month}.json").write_text(
            json.dumps(projection(keys, month), indent=2, ensure_ascii=False), encoding="utf8"
        )
