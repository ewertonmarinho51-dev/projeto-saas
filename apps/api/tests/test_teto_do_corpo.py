"""O teto do corpo vale antes da identidade, com ou sem Content-Length."""

import asyncio
import json

import pytest

from govconect_api import camadas
from govconect_api.camadas import TetoDoCorpo


def _enviar(caminho, pedacos, cabecalhos=()):
    lidos, saida = [], []

    async def app(scope, receive, send):
        while True:
            m = await receive()
            if m["type"] == "http.disconnect":
                raise RuntimeError("cliente desligou")
            lidos.append(len(m["body"]))
            if not m.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    fila = [{"type": "http.request", "body": p, "more_body": i < len(pedacos) - 1}
            for i, p in enumerate(pedacos)]

    async def receive():
        return fila.pop(0)

    async def send(m):
        saida.append(m)

    asyncio.run(TetoDoCorpo(app)(
        {"type": "http", "path": caminho, "headers": list(cabecalhos)}, receive, send))
    return saida[0]["status"], saida, lidos


@pytest.fixture(autouse=True)
def _tetos(monkeypatch):
    monkeypatch.setattr(camadas, "TETO_DO_CORPO", 10)
    monkeypatch.setattr(camadas, "TETO_DAS_DEMANDAS", 30)


def test_dentro_do_teto_passa():
    assert _enviar("/api/v1/x", [b"12345", b"12345"])[0] == 200


def test_declarado_acima_do_teto_nem_e_lido():
    status, saida, lidos = _enviar("/api/v1/x", [b"1"], [(b"content-length", b"11")])
    assert status == 413 and lidos == []
    assert json.loads(saida[1]["body"])["code"] == "PAYLOAD_TOO_LARGE"


def test_em_pedacos_para_no_primeiro_byte_a_mais():
    status, saida, lidos = _enviar("/api/v1/x", [b"123456"] * 50)
    assert status == 413 and sum(lidos) <= 10 and len(saida) == 2


@pytest.mark.parametrize("valor", [b"abc", b"-1"])
def test_tamanho_declarado_invalido(valor):
    assert _enviar("/api/v1/x", [b"1"], [(b"content-length", valor)])[0] == 413


def test_demandas_tem_teto_proprio():
    assert _enviar("/api/v1/processos/x/demandas/consolidacao", [b"1" * 25])[0] == 200
    assert _enviar("/api/v1/processos/x/demandas/consolidacao", [b"1" * 31])[0] == 413
