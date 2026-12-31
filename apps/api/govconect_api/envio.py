"""
Corpo binário de um envio de arquivo, lido com teto.

`await request.body()` guarda TUDO antes de alguém medir: sem
`Content-Length` (envio em pedaços), o limite só valia depois de o
arquivo inteiro estar na memória. Aqui a leitura para no primeiro byte a
mais. São dependências assíncronas de rotas SÍNCRONAS: a leitura da
planilha roda na linha do pool, nunca no laço de eventos da API.
"""

from __future__ import annotations

from fastapi import Depends, Request

from .erros import ErroApi
from .seguranca import Identidade, exigir_identidade

MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
LIMITE_PLANILHA = 5 * 1024 * 1024


async def ler_com_teto(request: Request, limite: int, mensagem: str) -> bytes:
    declarado = request.headers.get("content-length") or "0"
    if not declarado.isdigit() or int(declarado) > limite:
        raise ErroApi(413, "PAYLOAD_TOO_LARGE", mensagem)
    partes, total = [], 0
    async for parte in request.stream():
        total += len(parte)
        if total > limite:
            raise ErroApi(413, "PAYLOAD_TOO_LARGE", mensagem)
        partes.append(parte)
    return b"".join(partes)


async def corpo_xlsx(request: Request,
                     _eu: Identidade = Depends(exigir_identidade)) -> bytes:
    """O XLSX enviado — só depois de a identidade ser aceita."""
    tipo = (request.headers.get("content-type") or "").split(";")[0].strip()
    if tipo != MIME_XLSX:
        raise ErroApi(415, "UNSUPPORTED_MEDIA_TYPE", "Envie a planilha em XLSX")
    conteudo = await ler_com_teto(request, LIMITE_PLANILHA, "A planilha passa de 5 MB")
    if not conteudo.startswith(b"PK"):
        raise ErroApi(415, "UNSUPPORTED_MEDIA_TYPE", "O arquivo não é um XLSX válido")
    return conteudo
