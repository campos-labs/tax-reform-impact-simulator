"""Exclusão mútua dos escritores suportados em um Lakehouse Fabric."""

from base64 import b64encode
from contextlib import contextmanager
from email.utils import formatdate
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4


LOCK_FILE = "Files/.fiscal-publication.lock"


class PublicationBusy(RuntimeError):
    """Outra execução detém a autorização de escrita do Lakehouse."""


@contextmanager
def one_lake_writer(context, get_token, *, attempt_id=None):
    workspace = UUID(context.get("defaultLakehouseWorkspaceId") or context["currentWorkspaceId"])
    lakehouse = UUID(context["defaultLakehouseId"])
    owner = UUID(attempt_id) if attempt_id else uuid4()
    url = f"https://onelake.dfs.fabric.microsoft.com/{workspace}/{lakehouse}/{LOCK_FILE}"

    def send(method, path, **conditions):
        headers = {"Authorization": f"Bearer {get_token('storage')}", "x-ms-version": "2023-11-03",
                   "x-ms-date": formatdate(usegmt=True), **conditions}
        request = Request(path, data=b"" if method == "PUT" else None, method=method, headers=headers)
        return urlopen(request, timeout=25)

    try:
        encoded_owner = b64encode(str(owner).encode()).decode()
        with send("PUT", url + "?resource=file", **{
            "If-None-Match": "*", "x-ms-properties": f"attempt={encoded_owner}",
        }) as response:
            etag = response.headers["ETag"]
    except HTTPError as error:
        if error.code == 412 or (error.code == 409 and error.headers.get("x-ms-error-code") == "PathAlreadyExists"):
            raise PublicationBusy("Já existe uma publicação fiscal em andamento ou aguardando recuperação.") from error
        raise
    try:
        yield
    finally:
        with send("DELETE", url, **{"If-Match": etag}):
            pass
