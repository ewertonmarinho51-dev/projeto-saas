"""
A 0068 e a 20261229030000 (o esquema que vale): o fornecedor responde por um convite, sem conta e sem ver mais nada.

Fornecedor FICTÍCIO, banco descartável com o schema real. O que precisa valer:
convite de uso único, com prazo e revogação; envio repetido não duplica; `anon`
só executa duas funções; ninguém de outro município (nem colega que não é dono)
cria, revoga, decide ou baixa anexo.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import claims  # noqa: E402

pytestmark = pytest.mark.usefixtures("ensaio_sql")
CNPJ = "11222333000181"
ANEXO = b"%PDF-1.4 proposta ficticia"
CONTATO = {"cargo": "Vendas", "email": "vendas@exemplo.invalid"}


def como(cursor, jwt, papel="authenticated"):
    """De SESSÃO, e não `set local`: a conexão do ensaio é autocommit."""
    cursor.execute(f"set role {papel}")
    cursor.execute("select set_config('request.jwt.claims', %s, false)", (jwt,))


def voltar_a_ser_servidor(cursor):
    cursor.execute("reset role")
    cursor.execute("select set_config('request.jwt.claims', '', false)")


@pytest.fixture
def c(banco):
    with banco.cursor() as cursor:
        voltar_a_ser_servidor(cursor)
        cursor.execute("insert into config_app (chave, valor) values "
                       "('flag_precos_cotacao_externa', 'on') on conflict (chave) "
                       "do update set valor = 'on'")
        yield cursor
        voltar_a_ser_servidor(cursor)


@pytest.fixture
def m(c):
    """Dois municípios; no A, o dono da pesquisa e um colega."""
    d = {}
    for t in ("a", "b"):
        c.execute("insert into tenants (slug, nome) values (%s, %s) returning id",
                  (f"ce-{uuid.uuid4().hex[:8]}", f"Município Fictício {t.upper()}"))
        d[t] = c.fetchone()[0]
    for quem, t, papel in (("dono", "a", "usuario"), ("colega", "a", "usuario"),
                           ("alheio", "b", "admin")):
        c.execute("insert into auth.users (email) values (%s) returning id",
                  (f"{uuid.uuid4().hex}@ficticio.test",))
        uid = str(c.fetchone()[0])
        d[quem] = claims(uid, papel, str(d[t]))
        d[quem + "_id"] = uid
    c.execute("insert into pesquisas_preco (tenant_id, nome, auth_user_id) "
              "values (%s, 'TESTE', %s) returning id", (d["a"], d["dono_id"]))
    d["pesquisa"] = c.fetchone()[0]
    d["itens"] = []
    for n in (1, 2):
        c.execute("insert into pesquisa_preco_itens (pesquisa_id, tenant_id, numero, descricao, "
                  "unidade, quantidade) values (%s, %s, %s, %s, 'UNIDADE', 10) returning id",
                  (d["pesquisa"], d["a"], n, f"ITEM FICTICIO {n}"))
        d["itens"].append(c.fetchone()[0])
    return d


def _convidar(c, m, quem="dono", itens=None, prazo="10 days"):
    segredo = uuid.uuid4().hex * 2
    como(c, m[quem])
    c.execute("select cotacao_convite_criar(%s, 'Fornecedor Fictício', %s, 'Ofício TESTE 1/2026', "
              "'fornecedor do ramo, escolhido para teste', now() + %s::interval, %s, %s::uuid[])",
              (m["pesquisa"], CNPJ, prazo, hashlib.sha256(segredo.encode()).hexdigest(),
               [str(i) for i in (itens or m["itens"])]))
    return c.fetchone()[0], segredo


def _anon(c):
    como(c, json.dumps({"role": "anon"}), "anon")


def _abrir(c, segredo):
    _anon(c)
    c.execute("select cotacao_externa_abrir(%s)", (segredo,))
    return c.fetchone()[0]


def _responder(c, m, segredo, chave=None, cnpj=CNPJ, itens=None, dias=30, anexo=ANEXO,
               contato=CONTATO, confirmado=True):
    _anon(c)
    itens = itens or m["itens"][:1]
    c.execute("select cotacao_externa_responder(%s, %s, %s, 'Pessoa Fictícia', %s, null, %s, "
              "(select jsonb_agg(jsonb_build_object('item_id', i, 'valor_unitario', '12.34', "
              "'unidade', 'UNIDADE', 'valida_ate', current_date + %s)) from unnest(%s::uuid[]) i), "
              "'proposta.pdf', %s)",
              (segredo, chave or uuid.uuid4(), cnpj, json.dumps(contato), confirmado, dias, [str(i) for i in itens],
               base64.b64encode(anexo).decode() if anexo else None))
    return c.fetchone()[0]


def conferir(c, resposta, assinatura="manuscrita", anexo=ANEXO):
    c.execute("select cotacao_resposta_conferir(%s, %s, null, %s)",
              (resposta, assinatura, hashlib.sha256(anexo).hexdigest()))
    return c.fetchone()[0]


def _contar(c, convite):
    voltar_a_ser_servidor(c)
    c.execute("select count(*) from cotacao_respostas where convite_id = %s", (convite,))
    return c.fetchone()[0]


def _recusa(c, codigo, sql, args=()):
    import psycopg

    with pytest.raises(psycopg.Error) as erro:
        c.execute(sql, args)
    assert erro.value.sqlstate == codigo, erro.value


def test_fornecedor_ve_so_o_pedido_e_recebe_protocolo(c, m):
    convite, segredo = _convidar(c, m)
    aberto = _abrir(c, segredo)
    assert set(aberto) == {"estado", "orgao", "fornecedor", "solicitacao", "expira_em", "itens"}
    assert {k for i in aberto["itens"] for k in i} == {
        "id", "numero", "descricao", "unidade", "quantidade"}      # nenhum preço
    recibo = _responder(c, m, segredo)
    assert recibo["estado"] == "recebido" and recibo["protocolo"].startswith("CE-")
    depois = _abrir(c, segredo)
    assert depois["estado"] == "respondido" and "itens" not in depois
    assert _contar(c, convite) == 1


def test_envio_repetido_nao_duplica(c, m):
    convite, segredo = _convidar(c, m)
    chave = uuid.uuid4()
    um, dois = (_responder(c, m, segredo, chave=chave) for _ in range(2))
    assert um["protocolo"] == dois["protocolo"] and dois["estado"] == "recebido"
    assert _responder(c, m, segredo)["estado"] == "respondido"      # outra tentativa
    assert _contar(c, convite) == 1


def test_expirado_revogado_e_inexistente_sao_indistinguiveis(c, m):
    vencido, s_vencido = _convidar(c, m)
    voltar_a_ser_servidor(c)
    c.execute("update cotacao_convites set criado_em = now() - interval '9 days', "
              "expira_em = now() - interval '1 second' where id = %s", (vencido,))
    revogado, s_revogado = _convidar(c, m)
    c.execute("select cotacao_convite_revogar(%s, 'enviado por engano')", (revogado,))
    assert c.fetchone()[0] is True
    for segredo in (s_vencido, s_revogado, "nao-existe", ""):
        assert _abrir(c, segredo) == {"estado": "indisponivel"}
        assert _responder(c, m, segredo) == {"estado": "indisponivel"}
    assert _contar(c, vencido) == _contar(c, revogado) == 0


def test_flag_desligada_fecha_tudo(c, m):
    _, segredo = _convidar(c, m)
    voltar_a_ser_servidor(c)
    c.execute("update config_app set valor = 'off' where chave = 'flag_precos_cotacao_externa'")
    assert _abrir(c, segredo) == _responder(c, m, segredo) == {"estado": "indisponivel"}
    with pytest.raises(Exception, match="desligada"):
        _convidar(c, m)


def test_cnpj_validade_e_item_de_fora(c, m):
    convite, segredo = _convidar(c, m, itens=m["itens"][:1])
    assert _responder(c, m, segredo, cnpj="00000000000191")["erro"] == "cnpj"
    assert _responder(c, m, segredo, dias=-1)["erro"] == "validade"
    with pytest.raises(Exception) as erro:
        _responder(c, m, segredo, itens=m["itens"])     # o 2º não foi pedido
    assert erro.value.sqlstate == "23503"
    assert _contar(c, convite) == 0                      # nada pela metade


@pytest.mark.parametrize("quem", ["colega", "alheio"])
def test_quem_nao_escreve_na_pesquisa_nao_convida_nem_revoga_nem_decide(c, m, quem):
    with pytest.raises(Exception) as erro:
        _convidar(c, m, quem)
    assert erro.value.sqlstate == "42501"
    convite, segredo = _convidar(c, m)
    como(c, m[quem])
    c.execute("select cotacao_convite_revogar(%s, 'tentativa')", (convite,))
    assert c.fetchone()[0] is False
    assert _responder(c, m, segredo)["estado"] == "recebido"
    voltar_a_ser_servidor(c)
    c.execute("select id from cotacao_resposta_itens where convite_id = %s", (convite,))
    linha = c.fetchone()[0]
    como(c, m[quem])
    _recusa(c, "42501", "select cotacao_resposta_decidir(%s, 'recusada', 'tentativa')", (linha,))


def test_sem_identidade_nao_cria(c, m):
    """Predicado NULL não é permissão."""
    m["ninguem"] = json.dumps({"role": "authenticated"})
    with pytest.raises(Exception) as erro:
        _convidar(c, m, "ninguem")
    assert erro.value.sqlstate == "42501"


def test_outro_municipio_nao_le_nada(c, m):
    convite, segredo = _convidar(c, m)
    _responder(c, m, segredo)
    voltar_a_ser_servidor(c)
    c.execute("select id from cotacao_respostas where convite_id = %s", (convite,))
    resposta = c.fetchone()[0]
    for quem, ve in (("dono", 1), ("alheio", 0)):
        como(c, m[quem])
        for tabela, coluna in (("cotacao_convites", "id"), ("cotacao_convite_itens", "convite_id"),
                               ("cotacao_respostas", "convite_id"),
                               ("cotacao_resposta_itens", "convite_id")):
            c.execute(f"select count(distinct {coluna}) from {tabela} where {coluna} = %s", (convite,))
            assert c.fetchone()[0] == ve, (quem, tabela)
        c.execute("select cotacao_resposta_anexo(%s)", (resposta,))
        anexo = c.fetchone()[0]
        assert (base64.b64decode(anexo) if anexo else None) == (ANEXO if ve else None)


def test_segredo_anexo_e_tabelas_fechados(c, m):
    _convidar(c, m)
    como(c, m["dono"])
    _recusa(c, "42501", "select segredo_sha256 from cotacao_convites")
    _recusa(c, "42501", "select anexo from cotacao_respostas")
    _recusa(c, "42501", "update cotacao_convites set expira_em = now()")
    _recusa(c, "42501", "delete from cotacao_convites")
    _anon(c)
    for tabela in ("cotacao_convites", "cotacao_convite_itens", "cotacao_respostas",
                   "cotacao_resposta_itens"):
        _recusa(c, "42501", f"select 1 from {tabela}")
    _recusa(c, "42501", "select cotacao_externa_ligada()")


def test_decisao_unica_e_aceite_so_conferido_e_na_cesta(c, m):
    convite, segredo = _convidar(c, m)
    _responder(c, m, segredo, itens=m["itens"])
    voltar_a_ser_servidor(c)
    c.execute("select id, item_id, resposta_id from cotacao_resposta_itens where convite_id = %s", (convite,))
    (um, item, resposta), (dois, _, _) = c.fetchall()
    c.execute("insert into pesquisa_preco_referencias (item_id, tenant_id, fonte_id, id_externo, "
              "raw_hash) values (%s, %s, 'cotacao_direta', 'cot-x', 'h')", (item, m["a"]))
    aceitar = "select cotacao_resposta_decidir(%s, 'aceita', null, %s)"
    como(c, m["dono"])
    _recusa(c, "22023", aceitar, (um, "cot-x"))                       # sem conferência
    conferir(c, resposta, "nao_localizada")
    _recusa(c, "22023", aceitar, (um, "cot-x"))                       # sem assinatura no PDF
    conferir(c, resposta)
    _recusa(c, "22023", aceitar, (um, "cot-de-outro"))                # fora da cesta
    c.execute(aceitar, (um, "cot-x"))
    assert c.fetchone()[0] is True
    c.execute("select cotacao_resposta_decidir(%s, 'recusada', 'mudei de ideia')", (um,))
    assert c.fetchone()[0] is False                      # a decisão não se reescreve
    c.execute("select decisao, motivo, decidido_por::text, decidido_em is not null "
              "from cotacao_resposta_itens where id = %s", (um,))
    assert c.fetchone() == ("aceita", None, m["dono_id"], True)
    c.execute("select cotacao_convite_revogar(%s, 'tarde demais')", (convite,))
    assert c.fetchone()[0] is False                      # respondido não se revoga


def test_recusa_nao_depende_de_conferencia_nem_de_motivo(c, m):
    convite, segredo = _convidar(c, m)
    _responder(c, m, segredo)
    como(c, m["dono"])
    c.execute("select cotacao_resposta_decidir(id, 'recusada', '') from cotacao_resposta_itens "
              "where convite_id = %s", (convite,))
    assert c.fetchone()[0] is True


def test_respostas_simultaneas_viram_uma(banco, c, m):
    """Duas conexões de verdade: a trava do convite serializa."""
    import threading

    import psycopg

    convite, segredo = _convidar(c, m)
    voltar_a_ser_servidor(c)
    # `info.dsn` omite a senha; no CI o Postgres a exige
    dsn = psycopg.conninfo.make_conninfo(banco.info.dsn, password=banco.info.password)
    saidas, largada = [], threading.Barrier(2)

    def enviar():
        with psycopg.connect(dsn, autocommit=True) as outra, outra.cursor() as oc:
            _anon(oc)
            largada.wait()
            saidas.append(_responder(oc, m, segredo)["estado"])

    fios = [threading.Thread(target=enviar) for _ in range(2)]
    [f.start() for f in fios]
    [f.join(20) for f in fios]
    assert sorted(saidas) == ["recebido", "respondido"]
    assert _contar(c, convite) == 1
