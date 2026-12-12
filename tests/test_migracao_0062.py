"""
A 0062: índice `(atualizado_em, id)` na fila do importador. Em 11/12/2026,
`importador_pncp.sh ritmo 60` morria com 57014: filtrar o tempo e ordenar pelo
id varria a fila inteira (2,56 milhões de tarefas, 3,2 GB). Prova de que a
consulta de `FilaSupabase.recentes` usa o índice, de que a migração recusa
construí-lo bloqueando uma fila grande e de que a conferência morde.
"""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import voltar_a_ser_servidor  # noqa: E402

MIGRACOES = pathlib.Path(__file__).resolve().parent.parent / "supabase" / "migrations"
MIGRACAO = MIGRACOES / "0062_precos_pncp_tarefas_atualizado_idx.sql"
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
CONFERENCIA = SQL[SQL.rindex("do $$"):]
INDICE = "precos_pncp_tarefas_atualizado_idx"
requer_pg = pytest.mark.usefixtures("ensaio_sql")


def test_cabecalho_e_sequencia():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0062 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "ROLLBACK" in TEXTO
    assert "create index concurrently if not exists " + INDICE in TEXTO   # o passo 1
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0061_precos_pncp_bruto_normalizado.sql") + 1
    assert "grant" not in SQL.lower() and "security definer" not in SQL.lower()


def _fila(c, n=20000):
    # quase tudo antigo; ~1% tocado na última hora — a proporção de produção
    c.execute(
        "insert into public.precos_pncp_tarefas (campanha, fonte, particao, estado, "
        "atualizado_em) select 'c0062', 'pncp_contratacao', 'p' || g, 'concluida', "
        "now() - case when g %% 100 = 0 then (g %% 3600) * interval '1 second' "
        "else interval '3 days' + g * interval '1 second' end "
        "from generate_series(1, %s) g", (n,))
    c.execute("analyze public.precos_pncp_tarefas")


def _plano(c, sql, *args):
    c.execute("explain (format json) " + sql, args)
    return json.dumps(c.fetchone()[0])


@requer_pg
def test_ritmo_le_pelo_indice_nas_duas_formas_da_pagina(banco):
    # as duas consultas que o PostgREST monta a partir de `recentes`
    colunas = "id, fonte, faixa, estado, particao, totais, erro, atualizado_em"
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _fila(c)
        primeira = _plano(
            c, f"select {colunas} from public.precos_pncp_tarefas "
               "where atualizado_em >= now() - interval '60 minutes' "
               "order by atualizado_em, id limit 1000")
        seguinte = _plano(
            c, f"select {colunas} from public.precos_pncp_tarefas "
               "where atualizado_em >= now() - interval '30 minutes' "
               "and (atualizado_em > now() - interval '30 minutes' or id > 5000) "
               "order by atualizado_em, id limit 1000")
    for plano in (primeira, seguinte):
        assert INDICE in plano and "Seq Scan" not in plano and '"Sort"' not in plano, plano


@requer_pg
def test_sem_o_indice_era_varredura(banco):
    # o retrato do 57014: a prova acima não passa por acaso
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(f"drop index public.{INDICE}")
        _fila(c)
        plano = _plano(c, "select id from public.precos_pncp_tarefas "
                          "where atualizado_em >= now() - interval '60 minutes' "
                          "order by id limit 1000")
    assert INDICE not in plano and ("Seq Scan" in plano or "precos_pncp_tarefas_pkey" in plano)


@requer_pg
def test_recusa_construir_bloqueando_fila_grande(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(f"drop index public.{INDICE}")
        c.execute("update pg_class set reltuples = 2560000 "
                  "where oid = 'public.precos_pncp_tarefas'::regclass")
        with pytest.raises(Exception, match="A 0062 recusa construir o índice bloqueando"):
            c.execute(SQL)


@requer_pg
def test_fila_grande_com_indice_pronto_passa(banco):
    # o caminho de produção: concurrently antes, depois a migração é no-op
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("update pg_class set reltuples = 2560000 "
                  "where oid = 'public.precos_pncp_tarefas'::regclass")
        c.execute(SQL)


@requer_pg
@pytest.mark.parametrize("estrago, motivo", [
    (f"drop index public.{INDICE}", "sem_indice"),
    (f"drop index public.{INDICE}; create index {INDICE} "
     "on public.precos_pncp_tarefas (atualizado_em)", "indice_errado"),
    (f"drop index public.{INDICE}; create index {INDICE} "
     "on public.precos_pncp_tarefas (atualizado_em, id) where estado = 'pendente'",
     "indice_errado"),
    (f"update pg_index set indisvalid = false where indexrelid = 'public.{INDICE}'::regclass",
     "indice_invalido"),
])
def test_conferencia_morde(banco, estrago, motivo):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(estrago)
        with pytest.raises(Exception, match=f"A 0062 não cumpriu o que afirma:.*{motivo}"):
            c.execute(CONFERENCIA)
