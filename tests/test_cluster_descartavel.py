"""
O ensaio de banco só toca o cluster que alguém declarou descartável.

O validador antigo procurava o host depois de um `@`. Um DSN chave=valor não
tem `@`: `host=remoto dbname=x`, `service=producao` e até o DSN vazio passavam
como "local", e o ensaio cria papéis, aplica migrações e apaga bancos.

Aqui se prova a recusa ANTES de conectar (host, porta, padrões do libpq) e,
já conectado, a recusa antes de escrever quando o diretório não confere.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import ensaio_local as ensaio  # noqa: E402
import homologacao_local  # noqa: E402

ESPERADO = ensaio.ClusterEsperado("127.0.0.1", 55999, "/dados/do/ensaio")
BOM = "host=127.0.0.1 port=55999 dbname=postgres user=ensaio"


def uri(resto: str, usuario: str = "u") -> str:
    # Montada aqui para o varredor de segredos não ler usuário e host como e-mail.
    return "postgresql://" + usuario + "@" + resto


@pytest.fixture(autouse=True)
def ambiente(monkeypatch):
    for nome in (*ensaio._AMBIENTE_QUE_DESVIA, ensaio.VAR_HOST):
        monkeypatch.delenv(nome, raising=False)


@pytest.fixture
def sem_conectar(monkeypatch):
    import psycopg

    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: pytest.fail(
        "conectou antes de recusar o DSN"))


RUINS = [
    "", "dbname=x", "isto não é um dsn",
    # chave=valor
    "host=remoto.invalid port=55999 dbname=x user=u",
    "host=127.0.0.1,remoto.invalid port=55999 dbname=x user=u",
    "host=127.0.0.1 hostaddr=203.0.113.9 port=55999 dbname=x user=u",
    "service=producao",
    "host=127.0.0.1 port=55999 dbname=x user=u service=producao",
    "host=127.0.0.1 port=55999 dbname=x user=u options=-csearch_path=x",
    "host=localhost port=55999 dbname=x user=u",
    # socket, inclusive o abstrato
    "host=/var/run/postgresql port=55999 dbname=x user=u",
    "host=@/tmp/x port=55999 dbname=x user=u",
    uri("/x?host=/tmp/pgens&port=55999"),
    # valores que ficariam por conta do libpq
    "port=55999 dbname=x user=u",
    "host=127.0.0.1 dbname=x user=u",
    "host=127.0.0.1 port=55999 user=u",
    "host=127.0.0.1 port=55999 dbname=x",
    # porta de outro cluster da mesma máquina
    "host=127.0.0.1 port=5432 dbname=x user=u",
    # URI
    uri("remoto.invalid:55999/x"),
    uri("127.0.0.1/x"),
    uri("127.0.0.1:55999/x?host=remoto.invalid"),
    uri("127.0.0.1:55999/x?hostaddr=203.0.113.9"),
    uri("127.0.0.1:55999/x?port=5432"),
    uri("127.0.0.1:55999,remoto.invalid:55999/x"),
]


@pytest.mark.parametrize("dsn", RUINS)
def test_recusa_antes_de_conectar(sem_conectar, dsn):
    for operar in (
            lambda: ensaio.exigir_dsn_local(dsn, ESPERADO),
            lambda: ensaio.conectar_ensaio(dsn, esperado=ESPERADO),
            lambda: ensaio.criar_banco_descartavel(dsn, esperado=ESPERADO),
            lambda: ensaio.descartar_banco(dsn, "ensaio_0123456789ab", esperado=ESPERADO),
            lambda: homologacao_local.montar(dsn, "ensaio_0123456789ab", esperado=ESPERADO)):
        with pytest.raises(ensaio.EnsaioLocal):
            operar()


@pytest.mark.parametrize("dsn", [
    BOM, BOM + " sslmode=disable connect_timeout=5", BOM + " hostaddr=127.0.0.1",
    uri("127.0.0.1:55999/postgres?connect_timeout=5", "ensaio")])
def test_aceita_o_cluster_declarado_nas_duas_formas(dsn):
    assert ensaio.exigir_dsn_local(dsn, ESPERADO) == dsn


@pytest.mark.parametrize("variavel", ensaio._AMBIENTE_QUE_DESVIA)
def test_variavel_do_libpq_que_troca_o_destino_e_recusada(
        monkeypatch, sem_conectar, variavel):
    monkeypatch.setenv(variavel, "qualquer")
    with pytest.raises(ensaio.EnsaioLocal, match=variavel):
        ensaio.conectar_ensaio(BOM, esperado=ESPERADO)


@pytest.mark.parametrize("porta,diretorio", [
    (None, "/d"), ("55999", None), ("", "/d"), ("55999", ""), ("abc", "/d"),
    ("0", "/d"), ("70000", "/d"), ("55999", "relativo")])
def test_sem_declaracao_completa_nao_ha_padrao(
        monkeypatch, sem_conectar, porta, diretorio):
    for nome, valor in ((ensaio.VAR_PORTA, porta), (ensaio.VAR_DIRETORIO, diretorio)):
        if valor is None:
            monkeypatch.delenv(nome, raising=False)
        else:
            monkeypatch.setenv(nome, valor)
    with pytest.raises(ensaio.EnsaioLocal):
        ensaio.conectar_ensaio(BOM)


def test_a_recusa_nao_repete_a_senha():
    with pytest.raises(ensaio.EnsaioLocal) as erro:
        ensaio.exigir_dsn_local(
            "host=remoto.invalid port=1 dbname=x user=u password=SENHA-FALSA", ESPERADO)
    assert "SENHA-FALSA" not in str(erro.value)


class Conexao:
    """Servidor de mentira que responde quem é e anota o que lhe pedem."""

    def __init__(self, resposta):
        self.resposta, self.pedidos, self.fechada = resposta, [], False

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def close(self):
        self.fechada = True

    def execute(self, sql, *_):
        self.pedidos.append(sql)
        if isinstance(self.resposta, Exception):
            raise self.resposta

    def fetchone(self):
        return self.resposta


@pytest.mark.parametrize("resposta", [
    ("/var/lib/postgresql/16/main", "55999"), ("/dados/do/ensaio", "5432"),
    (None, "55999"), None, RuntimeError("sem permissão para ver o diretório")])
def test_cluster_errado_nao_recebe_escrita(monkeypatch, resposta):
    import psycopg

    for operar in (
            lambda: ensaio.criar_banco_descartavel(BOM, esperado=ESPERADO),
            lambda: ensaio.descartar_banco(BOM, "ensaio_0123456789ab", esperado=ESPERADO),
            lambda: homologacao_local.montar(BOM, "ensaio_0123456789ab", esperado=ESPERADO),
            lambda: homologacao_local._derrubar(BOM, "homologacao", ESPERADO)):
        conexao = Conexao(resposta)
        monkeypatch.setattr(psycopg, "connect", lambda *a, **k: conexao)
        with pytest.raises(ensaio.EnsaioLocal):
            operar()
        assert len(conexao.pedidos) == 1 and "data_directory" in conexao.pedidos[0]
        assert conexao.fechada
    conexao = Conexao(resposta)
    with pytest.raises(ensaio.EnsaioLocal):
        ensaio.preparar(conexao, esperado=ESPERADO)
    assert len(conexao.pedidos) == 1


@pytest.mark.parametrize("nome", [
    "postgres", "template1", "homologacao", "ensaio", "", None,
    'ensaio_0123456789ab"; drop database x; --'])
def test_so_apaga_banco_de_nome_sorteado(sem_conectar, nome):
    with pytest.raises(ensaio.EnsaioLocal):
        ensaio.descartar_banco(BOM, nome, esperado=ESPERADO)


def test_a_api_do_ensaio_e_loopback():
    assert ensaio.exigir_http_local("http://127.0.0.1:3001")
    for url in ("", "https://x.supabase.co", "http://127.0.0.1.remoto.invalid:80",
                "http://127.0.0.1:80" + "@" + "remoto.invalid", "http://localhost:3001"):
        with pytest.raises(ensaio.EnsaioLocal):
            ensaio.exigir_http_local(url)


def test_no_postgres_real_o_diretorio_errado_nao_cria_banco(ensaio_sql):
    """O mesmo, contra o servidor de verdade."""
    dsn = os.environ["GOVDOCS_ENSAIO_PG_DSN"]
    certo = ensaio.cluster_declarado()
    outro = ensaio.ClusterEsperado(certo.host, certo.porta, certo.diretorio + "-outro")

    def bancos():
        with ensaio.conectar_ensaio(dsn) as c:
            return {n for (n,) in c.execute("select datname from pg_database")}

    _, nome = ensaio.criar_banco_descartavel(dsn)
    try:
        assert nome in bancos()
        with pytest.raises(ensaio.EnsaioLocal):
            ensaio.descartar_banco(dsn, nome, esperado=outro)
        assert nome in bancos()
        with pytest.raises(ensaio.EnsaioLocal):
            ensaio.criar_banco_descartavel(dsn, esperado=outro)
    finally:
        ensaio.descartar_banco(dsn, nome)
    assert nome not in bancos()
