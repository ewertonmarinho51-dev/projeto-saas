"""
A 20261229030000: PDF obrigatório, conferência, registro manual e reversão.

Banco descartável com o schema real; empresas e pessoas FICTÍCIAS.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import uuid
from pathlib import Path

import pytest

from test_migracao_0068 import (ANEXO, CNPJ, CONTATO, _anon, _contar, _convidar, _recusa, _responder,
                                c, como, conferir, m, voltar_a_ser_servidor)  # noqa: F401

pytestmark = pytest.mark.usefixtures("ensaio_sql")
ROLLBACK = Path(__file__).resolve().parent.parent / "supabase" / "rollback"


def _manual(c, m, quem="dono", chave=None, itens=None, anexo=ANEXO, data=None, cnpj=CNPJ, dias=30):
    como(c, m[quem])
    base = data or dt.date.today()
    c.execute("select cotacao_manual_registrar(%s, %s, 'Empresa Fictícia', %s, 'E-mail TESTE de hoje', "
              "'fornecedor do ramo, escolhido para teste', %s, 'Pessoa Fictícia', '{}', null, %s, "
              "'proposta.pdf', %s)",
              (m["pesquisa"], chave or uuid.uuid4(), cnpj, base, json.dumps([
                  {"item_id": str(i), "valor_unitario": "12.3456", "unidade": "UNIDADE",
                   "valida_ate": (base + dt.timedelta(days=dias)).isoformat()}
                  for i in (itens or m["itens"][:1])]), base64.b64encode(anexo).decode()))
    return c.fetchone()[0]


@pytest.mark.parametrize("troca,erro", [
    ({"anexo": b""}, "pdf"), ({"anexo": b"MZ nao e pdf"}, "pdf"), ({"confirmado": False}, "confirmacao"),
    ({"confirmado": None}, "confirmacao"), ({"contato": {"email": "a@b.invalid"}}, "dados"),
    ({"contato": {"cargo": "Vendas", "email": "sem-arroba"}}, "dados")])
def test_portal_recusa_resposta_incompleta(c, m, troca, erro):
    convite, segredo = _convidar(c, m)
    assert _responder(c, m, segredo, **troca) == {"estado": "recusado", "erro": erro}
    assert _contar(c, convite) == 0


def test_a_funcao_que_aceitava_sem_pdf_nao_existe_mais(c):
    voltar_a_ser_servidor(c)
    c.execute("select count(*) from pg_proc where proname = 'cotacao_externa_responder'")
    assert c.fetchone()[0] == 1


def test_nem_a_tabela_aceita_resposta_sem_pdf(c, m):
    convite, _ = _convidar(c, m)
    voltar_a_ser_servidor(c)
    _recusa(c, "23514", "insert into cotacao_respostas (convite_id, tenant_id, chave, respondente, "
            "protocolo) values (%s, %s, gen_random_uuid(), 'Pessoa', 'CE-x')", (convite, m["a"]))


def test_registro_manual_entra_pendente_com_autor_e_original(c, m):
    feito = _manual(c, m, itens=m["itens"])
    assert feito["estado"] == "registrada" and feito["protocolo"].startswith("CM-")
    voltar_a_ser_servidor(c)
    c.execute("select v.origem, v.criado_por::text, r.anexo, r.data_proposta = current_date, "
              "r.confirmado_em, array_agg(distinct i.decisao), count(*), min(i.valor_unitario)::text "
              "from cotacao_convites v join cotacao_respostas r on r.convite_id = v.id "
              "join cotacao_resposta_itens i on i.resposta_id = r.id where v.id = %s "
              "group by 1, 2, 3, 4, 5", (feito["convite_id"],))
    assert c.fetchone() == ("manual", m["dono_id"], ANEXO, True, None, ["pendente"], 2, "12.3456")
    c.execute("select count(*) from pesquisa_preco_referencias where tenant_id = %s", (m["a"],))
    assert c.fetchone()[0] == 0                                  # nada na cesta sem aceite


def test_registro_manual_repetido_e_duplicado(c, m):
    chave = uuid.uuid4()
    um, dois = (_manual(c, m, chave=chave) for _ in range(2))
    assert um == dois                                            # clique repetido
    outro = _manual(c, m, anexo=ANEXO + b" outro arquivo")
    assert outro == {"estado": "recusado", "erro": "duplicada", "convite_id": um["convite_id"]}
    assert _manual(c, m, itens=m["itens"][1:])["erro"] == "duplicada"      # o mesmo PDF
    c.execute("select cotacao_resposta_decidir(id, 'recusada', null) from cotacao_resposta_itens "
              "where convite_id = %s", (um["convite_id"],))
    assert _manual(c, m, anexo=ANEXO + b" corrigida")["estado"] == "registrada"


def test_registro_manual_recusa_o_que_nao_fecha(c, m):
    assert _manual(c, m, anexo=b"imagem")["erro"] == "pdf"
    assert _manual(c, m, data=dt.date.today() + dt.timedelta(days=2))["erro"] == "data"
    assert _manual(c, m, dias=-1)["erro"] == "validade"
    with pytest.raises(Exception) as erro:
        _manual(c, m, itens=[uuid.uuid4()])
    assert erro.value.sqlstate == "22023"
    voltar_a_ser_servidor(c)
    c.execute("select count(*) from cotacao_convites where pesquisa_id = %s", (m["pesquisa"],))
    assert c.fetchone()[0] == 0


@pytest.mark.parametrize("quem", ["colega", "alheio"])
def test_quem_nao_escreve_nao_registra_nem_confere(c, m, quem):
    with pytest.raises(Exception) as erro:
        _manual(c, m, quem)
    assert erro.value.sqlstate == "42501"
    feito = _manual(c, m)
    voltar_a_ser_servidor(c)
    c.execute("select id from cotacao_respostas where convite_id = %s", (feito["convite_id"],))
    resposta = c.fetchone()[0]
    como(c, m[quem])
    with pytest.raises(Exception) as erro:
        conferir(c, resposta)
    assert erro.value.sqlstate == "42501"


def test_conferencia_so_acrescenta_vale_para_o_pdf_e_nao_cruza_municipio(c, m):
    feito = _manual(c, m)
    voltar_a_ser_servidor(c)
    c.execute("select id from cotacao_respostas where convite_id = %s", (feito["convite_id"],))
    resposta = c.fetchone()[0]
    como(c, m["dono"])
    with pytest.raises(Exception) as erro:
        conferir(c, resposta, anexo=b"%PDF- outro")
    assert erro.value.sqlstate == "42501"
    with pytest.raises(Exception) as erro:
        conferir(c, resposta, "verificada")                      # o estado não existe
    assert erro.value.sqlstate == "23514"
    conferir(c, resposta, "digital_nao_validada")
    conferir(c, resposta, "manuscrita")
    c.execute("select autor::text from cotacao_conferencias where resposta_id = %s", (resposta,))
    assert c.fetchall() == [(m["dono_id"],)] * 2
    for sql in ("update cotacao_conferencias set assinatura = 'manuscrita'",
                "delete from cotacao_conferencias",
                "insert into cotacao_conferencias (resposta_id) values (gen_random_uuid())"):
        _recusa(c, "42501", sql)
    como(c, m["alheio"])
    c.execute("select count(*) from cotacao_conferencias where resposta_id = %s", (resposta,))
    assert c.fetchone()[0] == 0
    _anon(c)
    _recusa(c, "42501", "select 1 from cotacao_conferencias")
    _recusa(c, "42501", "select cotacao_manual_registrar(null,null,null,null,null,null,null,null,null,null,null,null,null)")


def test_pdf_original_so_para_quem_altera(c, m):
    from ensaio_local import claims

    voltar_a_ser_servidor(c)
    c.execute("insert into secretarias (tenant_id, nome) values (%s, %s) returning id",
              (m["a"], uuid.uuid4().hex[:8]))
    secretaria = str(c.fetchone()[0])
    c.execute("update pesquisas_preco set secretaria_id = %s where id = %s", (secretaria, m["pesquisa"]))
    convite, segredo = _convidar(c, m)
    _responder(c, m, segredo)
    leitor = claims(m["colega_id"], "usuario", str(m["a"]), secretaria)
    vistos = {}
    for nome, jwt in (("dono", m["dono"]), ("leitor", leitor), ("alheio", m["alheio"])):
        como(c, jwt)
        c.execute("select count(*) from cotacao_respostas where convite_id = %s", (convite,))
        le = c.fetchone()[0]
        voltar_a_ser_servidor(c)
        c.execute("select id from cotacao_respostas where convite_id = %s", (convite,))
        resposta = c.fetchone()[0]
        como(c, jwt)
        c.execute("select cotacao_resposta_anexo(%s) is not null", (resposta,))
        vistos[nome] = (le, (c.fetchone() or [None])[0] is True)
    assert vistos["leitor"] == (1, False) and vistos["alheio"] == (0, False) and vistos["dono"][1] is True


def test_registro_manual_nao_abre_pelo_portal(c, m):
    """O hash existe na linha; ninguém tem o segredo, e a função ainda recusa pela origem."""
    feito = _manual(c, m)
    voltar_a_ser_servidor(c)
    import hashlib
    c.execute("update cotacao_convites set segredo_sha256 = %s where id = %s",
              (hashlib.sha256(b"x" * 43).hexdigest(), feito["convite_id"]))
    assert _responder(c, m, "x" * 43) == {"estado": "indisponivel"}


def _rollback(c, nome):
    c.execute((ROLLBACK / nome).read_text(encoding="utf-8"))


def test_rollback_recusa_com_proposta_e_refaz_quando_vazio(banco, c, m):
    """Em transação desfeita: o banco do ensaio é de todas as provas."""
    import psycopg

    nome = "20261229030000_cotacao_externa_proposta_assinada.sql"
    texto = (ROLLBACK / nome).read_text(encoding="utf-8").replace("\nbegin;\n", "\n").replace("\ncommit;\n", "\n")
    ida = (ROLLBACK.parent / "migrations" / nome).read_text(encoding="utf-8")
    _manual(c, m)
    voltar_a_ser_servidor(c)
    with pytest.raises(psycopg.errors.RaiseException, match="desligue a flag"), banco.transaction():
        c.execute(texto)
    with banco.transaction(force_rollback=True):
        c.execute("truncate cotacao_conferencias, cotacao_resposta_itens, cotacao_respostas, "
                  "cotacao_convite_itens, cotacao_convites")
        c.execute(texto)
        c.execute("select count(*) from pg_proc where proname like 'cotacao\\_%'")
        assert c.fetchone()[0] == 7                              # as da 0068
        c.execute("select has_function_privilege('anon', 'cotacao_externa_responder(text, uuid, text, "
                  "text, jsonb, text, text)', 'execute')")
        assert c.fetchone()[0] is True
        c.execute(ida)                                           # e aplica de novo por cima
