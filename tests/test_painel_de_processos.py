"""
A 20261229040000: o banco classifica cada processo como `src/processos.py`.

A regra existe duas vezes (o banco precisa dela para filtrar e contar). Estas
provas comparam as duas em todas as combinações que mudam a resposta, e
conferem que cada pessoa só conta, lê e altera o que o RLS deixa.
"""

from __future__ import annotations

import itertools
import json
import uuid
from pathlib import Path

import pytest

from src import processos as dominio
from src.config import CHAVE_FLUXO_MAPA, DOCUMENTOS
from test_migracao_0068 import _anon, _recusa, c, como, m, voltar_a_ser_servidor  # noqa: F401

pytestmark = pytest.mark.usefixtures("ensaio_sql")
SITUACOES = {dominio.EM_ELABORACAO: "em_elaboracao", dominio.AGUARDANDO_PRECOS: "aguardando_precos",
             dominio.EM_REVISAO: "em_revisao", dominio.CONCLUIDO: "concluido"}
TIPOS = ("dfd", "etp", "mapa_riscos", "tr", "edital", "arp")


def _casos():
    dados = [{}, {"itens": []}, {"itens": [{"descricao": "x"}]},
             {"itens": [{"descricao": "x"}], "pesquisa_preco_id": "p"},
             {CHAVE_FLUXO_MAPA: True}, {"modelo_execucao": "Ata de REGISTRO DE PREÇOS"}]
    documentos = [(), ("dfd",), ("dfd", "etp"), ("dfd", "mapa_riscos"), ("dfd", "etp", "tr", "edital"), TIPOS]
    aprovados = [(), ("dfd",), ("etp",), ("dfd", "etp"), ("dfd", "etp", "tr", "edital"), TIPOS]
    return itertools.product(dados, documentos, aprovados)


def _etapa(processo):
    aprovados = set(processo["aprovados"])
    return next((d for d in dominio.documentos_do_processo(processo) if d not in aprovados), "concluido")


def _inserir(c, m, quem="dono", dados=None, documentos=(), aprovados=(), nome=""):
    voltar_a_ser_servidor(c)
    tenant = m["b"] if quem == "alheio" else m["a"]
    c.execute("insert into processos (nome, orgao, objeto, etapa, dados, documentos, aprovados, tenant_id, "
              "auth_user_id) values (%s, 'Órgão Fictício', 'Objeto', 0, %s, %s, %s, %s, %s) returning id",
              (nome, json.dumps(dados or {}), json.dumps(dict.fromkeys(documentos, "texto")),
               list(aprovados), tenant, m[quem + "_id"]))
    return c.fetchone()[0]


def test_banco_e_dominio_dao_a_mesma_resposta(c, m):
    assert set(TIPOS) == set(DOCUMENTOS)                    # documento novo entra na migração
    for dados, documentos, aprovados in _casos():
        ident = _inserir(c, m, dados=dados, documentos=documentos, aprovados=aprovados)
        c.execute("select processo_situacao(p), processo_etapa(p), processo_titulo(p) from processos p "
                  "where id = %s", (ident,))
        processo = {"dados": dados, "documentos": dict.fromkeys(documentos, "t"), "aprovados": list(aprovados),
                    "orgao": "Órgão Fictício", "objeto": "Objeto"}
        assert c.fetchone() == (SITUACOES[dominio.status(processo)], _etapa(processo),
                                dominio.nome_exibido(processo)), (dados, documentos, aprovados)


def test_aprovacao_do_editor_nativo_conta(banco, c, m):
    ident = _inserir(c, m, documentos=("dfd",))
    pergunta = "select processo_etapa(p), processo_situacao(p) from processos p where id = %s"
    with banco.transaction(force_rollback=True):
        # só a cabeça do documento interessa: os gatilhos do editor não são a prova
        c.execute("set local session_replication_role = replica")
        for status, espera in (("em_revisao", ("dfd", "em_revisao")), ("aprovado", ("etp", "em_elaboracao"))):
            c.execute("delete from documentos_editor where processo_id = %s", (ident,))
            c.execute("insert into documentos_editor (id, tenant_id, processo_id, tipo, status, created_by) "
                      "values (gen_random_uuid(), %s, %s, 'dfd', %s, %s)", (m["a"], ident, status, m["dono_id"]))
            c.execute(pergunta, (ident,))
            assert c.fetchone() == espera


@pytest.fixture
def pessoas(c, m):
    """Duas secretarias no município A e uma no B; o B tem também o administrador."""
    from ensaio_local import claims

    voltar_a_ser_servidor(c)
    saida = {}
    for quem, t in (("obras", "a"), ("saude", "a"), ("outro", "b")):
        c.execute("insert into secretarias (tenant_id, nome) values (%s, %s) returning id",
                  (m[t], f"{quem} {uuid.uuid4().hex[:6]}"))
        secretaria = str(c.fetchone()[0])
        c.execute("insert into auth.users (email) values (%s) returning id", (f"{uuid.uuid4().hex}@ficticio.test",))
        uid = str(c.fetchone()[0])
        c.execute("insert into processos (nome, orgao, objeto, etapa, dados, documentos, aprovados, tenant_id, "
                  "secretaria_id, auth_user_id) values (%s, 'o', 'o', 0, '{}', '{}', '{}', %s, %s, %s) returning id",
                  (quem, m[t], secretaria, uid))
        saida[quem] = (claims(uid, "usuario", str(m[t]), secretaria), c.fetchone()[0], str(m[t]))
    saida["admin_b"] = (m["alheio"], saida["outro"][1], str(m["b"]))
    return saida


@pytest.mark.parametrize("quem", ["obras", "saude", "outro", "admin_b"])
def test_cada_um_conta_le_e_altera_so_o_que_e_seu(c, m, pessoas, quem):
    jwt, proprio, tenant = pessoas[quem]
    alheios = {ident for _, ident, _ in pessoas.values()} - {proprio}
    como(c, jwt)
    c.execute("select id from processos")                                         # listar
    vistos = {l[0] for l in c.fetchall()}
    assert proprio in vistos and not vistos & alheios
    c.execute("select processos_painel()")                                        # contar
    painel = c.fetchone()[0]
    assert painel["total"] == len(vistos) == sum(painel["situacoes"].values()) == sum(painel["etapas"].values())
    for outro in alheios:
        c.execute("select dados, documentos from processos where id = %s", (outro,))       # ler
        assert c.fetchone() is None
        c.execute("update processos set nome = 'INVADIDO' where id = %s", (outro,))        # alterar
        assert c.rowcount == 0
        _recusa(c, "42501", "delete from processos where id = %s", (outro,))
    c.execute("update processos set nome = 'EDITADO' where id = %s", (proprio,))
    assert c.rowcount == 1
    destino = m["b"] if tenant == str(m["a"]) else m["a"]
    _recusa(c, "42501", "update processos set tenant_id = %s where id = %s", (destino, proprio))
    voltar_a_ser_servidor(c)
    c.execute("select nome from processos where id = any(%s)", (list(alheios),))
    assert all(nome not in ("INVADIDO", "EDITADO") for (nome,) in c.fetchall())


def test_anonimo_nao_conta(c):
    _anon(c)
    _recusa(c, "42501", "select processos_painel()")


def test_rollback_e_reaplicacao(banco, c):
    voltar_a_ser_servidor(c)
    base = Path(__file__).resolve().parent.parent / "supabase"
    nome = "20261229040000_painel_de_processos.sql"
    with banco.transaction(force_rollback=True):
        c.execute((base / "rollback" / nome).read_text(encoding="utf-8"))
        c.execute("select count(*) from pg_proc where proname in ('processos_painel', 'processo_situacao', "
                  "'processo_etapa', 'processo_titulo', 'processo_aprovados')")
        assert c.fetchone()[0] == 0
        c.execute((base / "migrations" / nome).read_text(encoding="utf-8"))
