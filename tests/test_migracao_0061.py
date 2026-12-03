"""
A 0061: o cabeçalho da contratação sai do `bruto` de cada item e passa a
morar uma vez só em `precos_cabecalhos_pncp`, endereçado pelo sha-256 — sem
perder nada: quem lê (a busca) recebe o `bruto` de sempre, e cada separação
é conferida na hora (gatilho) e de novo no lote.
"""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import claims, como, voltar_a_ser_servidor  # noqa: E402

RAIZ = pathlib.Path(__file__).resolve().parent.parent
MIGRACAO = RAIZ / "supabase" / "migrations" / "0061_precos_pncp_bruto_normalizado.sql"
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")
CONTROLE = "55555555000161-1-000061/2026"
CABECALHO = {"numeroControlePNCP": CONTROLE, "usuarioNome": "Compras.gov.br",
             "orgaoEntidade": {"cnpj": "55555555000161", "razaoSocial": "PREFEITURA Ç"},
             "unidadeOrgao": {"ufSigla": "PA", "municipioNome": "Belém"},
             "valorTotalEstimado": 1234.50, "srp": None}


def _bruto(i: int, valor: str = "10.50") -> dict:
    return {"contratacao": CABECALHO,
            "item": {"numeroItem": i, "descricao": f"CANETA AZUL {i}", "quantidade": 2.0},
            "resultado": {"sequencialResultado": 1, "valorUnitarioHomologado": json.loads(valor),
                          "dataResultado": "2026-10-29"}}


def _inserir(c, i: int, bruto) -> None:
    texto = bruto if isinstance(bruto, str) else json.dumps(bruto, ensure_ascii=False)
    c.execute("insert into public.precos_pncp_contratacoes (numero_controle, uf, estado) "
              "values (%s, 'PA', 'coletada') on conflict do nothing", (CONTROLE,))
    c.execute("insert into public.precos_pncp_resultados (id_externo, numero_controle, "
              "numero_item, descricao, descricao_busca, unidade, quantidade, valor_unitario, "
              "data_resultado, uf, bruto, hash_linha, versao_coletor, vigente) values "
              "(%s, %s, %s, %s, %s, 'UN', 2, '10.5', '2026-10-29', 'PA', %s, 'h', 'v', true) "
              "on conflict (id_externo) do update set bruto = excluded.bruto",
              (f"{CONTROLE}#{i}#1", CONTROLE, i, f"CANETA AZUL {i}", f"caneta azul {i}",
               texto))


def _ligar(c, ligado=True):
    c.execute("update public.precos_pncp_controle set bruto_normalizado = %s where id = 1",
              (ligado,))


def test_cabecalho_e_sequencia():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0061 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "ROLLBACK" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0060_precos_pncp_escala_e_recusas.sql") + 1
    assert "security definer" not in SQL.lower()
    assert "not valid" in SQL                       # FK sem varrer a tabela grande
    assert "A 0061 não cumpriu o que afirma" in SQL and SQL.rstrip().endswith("$$;")


@requer_pg
def test_chave_desligada_nada_muda(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _inserir(c, 1, _bruto(1))
        c.execute("select bruto ? 'contratacao', cabecalho_hash from public.precos_pncp_resultados "
                  "where id_externo = %s", (f"{CONTROLE}#1#1",))
        assert c.fetchone() == (True, None)


@requer_pg
def test_ida_e_volta_identica_e_cabecalho_uma_vez(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _ligar(c)
        c.execute("set local role service_role")
        originais = {i: _bruto(i) for i in (1, 2, 3)}
        for i, b in originais.items():
            _inserir(c, i, b)
        c.execute("select id_externo, bruto ? 'contratacao', cabecalho_hash, "
                  "public.precos_pncp_bruto_completo(bruto, cabecalho_hash) "
                  "from public.precos_pncp_resultados where numero_controle = %s "
                  "order by numero_item", (CONTROLE,))
        linhas = c.fetchall()
        assert [l[1] for l in linhas] == [False] * 3              # cabeçalho fora do bruto
        assert len({l[2] for l in linhas}) == 1                   # um só hash
        for (_, _, _, recomposto), i in zip(linhas, (1, 2, 3)):
            assert recomposto == originais[i]                      # idêntico, até o 1.50
        c.execute("select count(*) from public.precos_cabecalhos_pncp where numero_controle = %s",
                  (CONTROLE,))
        assert c.fetchone()[0] == 1
        # numérico preservado como veio (jsonb guarda 10.50, não 10.5): o texto
        # vai literal, sem passar por float do Python
        literal = json.dumps(_bruto(9), ensure_ascii=False).replace(
            '"valorUnitarioHomologado": 10.5', '"valorUnitarioHomologado": 10.50')
        assert '10.50' in literal
        _inserir(c, 9, literal)
        c.execute("select (public.precos_pncp_bruto_completo(bruto, cabecalho_hash)"
                  " #>> '{resultado,valorUnitarioHomologado}') "
                  "from public.precos_pncp_resultados where id_externo = %s", (f"{CONTROLE}#9#1",))
        assert c.fetchone()[0] == "10.50"


@requer_pg
def test_atualizacao_separa_de_novo_e_cabecalho_novo_nao_apaga_o_antigo(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _ligar(c)
        c.execute("set local role service_role")
        _inserir(c, 1, _bruto(1))
        mudado = _bruto(1, "9.90")
        mudado["contratacao"] = {**CABECALHO, "valorTotalEstimado": 999}
        _inserir(c, 1, mudado)
        c.execute("select public.precos_pncp_bruto_completo(bruto, cabecalho_hash) "
                  "from public.precos_pncp_resultados where id_externo = %s", (f"{CONTROLE}#1#1",))
        assert c.fetchone()[0] == mudado
        c.execute("select count(*) from public.precos_cabecalhos_pncp where numero_controle = %s",
                  (CONTROLE,))
        assert c.fetchone()[0] == 2                               # o antigo continua lá


@requer_pg
def test_upsert_em_linha_antiga_nao_perde_o_cabecalho(banco):
    """O upsert do PostgREST leva só `bruto = excluded.bruto`, sem o hash: a
    linha larga que é regravada com a chave ligada tem de sair separada E com
    o hash do cabeçalho novo — nunca despida e sem hash."""
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _inserir(c, 1, _bruto(1))                                 # chave desligada: larga
        _ligar(c)
        c.execute("set local role service_role")
        mudado = _bruto(1, "9.90")
        mudado["contratacao"] = {**CABECALHO, "valorTotalEstimado": 777}
        _inserir(c, 1, mudado)
        c.execute("select bruto ? 'contratacao', cabecalho_hash is not null, "
                  "public.precos_pncp_bruto_completo(bruto, cabecalho_hash) "
                  "from public.precos_pncp_resultados where id_externo = %s", (f"{CONTROLE}#1#1",))
        assert c.fetchone() == (False, True, mudado)


@requer_pg
def test_atualizacao_que_perderia_o_cabecalho_e_recusada(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _inserir(c, 1, _bruto(1))                                 # larga
        _ligar(c)
        with pytest.raises(Exception, match="perderia o cabe"):
            c.execute("update public.precos_pncp_resultados set bruto = bruto - 'contratacao' "
                      "where id_externo = %s", (f"{CONTROLE}#1#1",))


@requer_pg
def test_lote_normaliza_as_antigas_e_confere(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        originais = {i: _bruto(i) for i in range(1, 8)}
        for i, b in originais.items():
            _inserir(c, i, b)                                     # chave desligada: largas
        _ligar(c)
        c.execute("set local role service_role")
        c.execute("select * from public.precos_pncp_normalizar_lote(%s, 4)", (f"{CONTROLE}#",))
        ultimo, lidas, normalizadas, divergentes = c.fetchone()
        assert (lidas, normalizadas, divergentes) == (4, 4, 0)
        c.execute("select * from public.precos_pncp_normalizar_lote(%s, 100)", (ultimo,))
        assert c.fetchone()[1:] == (3, 3, 0)
        # segunda passada: nada a fazer, nada acusado
        c.execute("select * from public.precos_pncp_normalizar_lote(%s, 100)", (f"{CONTROLE}#",))
        assert c.fetchone()[1:] == (7, 0, 0)
        c.execute("select numero_item, public.precos_pncp_bruto_completo(bruto, cabecalho_hash) "
                  "from public.precos_pncp_resultados where numero_controle = %s", (CONTROLE,))
        for numero, recomposto in c.fetchall():
            assert recomposto == originais[numero]


@requer_pg
def test_lote_com_chave_desligada_recusa(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("set local role service_role")
        with pytest.raises(Exception, match="bruto_normalizado desligado"):
            c.execute("select * from public.precos_pncp_normalizar_lote('', 10)")


@requer_pg
def test_busca_devolve_o_bruto_de_sempre(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _ligar(c)
        _inserir(c, 1, _bruto(1))
        como(c, claims("u-a", papel="usuario"), "authenticated")
        c.execute("select id_externo, bruto from public.precos_pncp_buscar("
                  "array['caneta azul']::text[], null, null, null, 50)")
        linhas = dict(c.fetchall())
        assert linhas[f"{CONTROLE}#1#1"] == _bruto(1)


@requer_pg
@pytest.mark.parametrize("papel, comando", [
    ("authenticated", "select * from public.precos_pncp_normalizar_lote('', 1)"),
    ("authenticated", "insert into public.precos_cabecalhos_pncp (hash, cabecalho) "
                      "values (repeat('a', 64), '{}')"),
    ("anon", "select 1 from public.precos_cabecalhos_pncp limit 1"),
    ("service_role", "delete from public.precos_cabecalhos_pncp"),
    ("service_role", "update public.precos_cabecalhos_pncp set numero_controle = 'x'"),
])
def test_privilegios(banco, papel, comando):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(f"set local role {papel}")
        with pytest.raises(Exception) as erro:
            c.execute(comando)
        assert getattr(erro.value, "sqlstate", "") == "42501"


@requer_pg
def test_conferencia_morde(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _ligar(c)
        with pytest.raises(Exception, match="A 0061 não cumpriu o que afirma:.*chave_ligada"):
            c.execute(SQL[SQL.rindex("do $$"):])
