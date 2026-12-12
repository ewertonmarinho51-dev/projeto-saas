"""
A 0063: a contratação da faixa `atualizacao` vai para uma banda de prioridade
e ganha reserva própria (`precos_pncp_reservar_banda`), para ter uma fatia
fixa em vez da frente da fila. Em 12/12/2026, com o PNCP a ~1–2 req/s, ela
tomava o orçamento inteiro: 0 execuções de `recente`/`historico` em 3 h.
"""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import voltar_a_ser_servidor  # noqa: E402

MIGRACOES = pathlib.Path(__file__).resolve().parent.parent / "supabase" / "migrations"
MIGRACAO = MIGRACOES / "0063_precos_pncp_fatia_da_atualizacao.sql"
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
UPDATE = SQL[SQL.index("update public.precos_pncp_tarefas\n   set prioridade"):SQL.rindex("do $$")]
CONFERENCIA = SQL[SQL.rindex("do $$"):]
BANDA = 1_000_000
FUNCAO = "public.precos_pncp_reservar_banda(text, text[], integer, integer, integer)"
requer_pg = pytest.mark.usefixtures("ensaio_sql")


def test_cabecalho_sequencia_e_constante_do_codigo():
    from ensaio_local import SEQUENCIA_EM_ENSAIO
    from src.precos import pncp_integral as pi

    assert TEXTO.startswith("-- ## 0063 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "ROLLBACK" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) > \
        SEQUENCIA_EM_ENSAIO.index("0061_precos_pncp_bruto_normalizado.sql")
    assert "security definer" not in SQL.lower()
    assert pi.BANDA_ATUALIZACAO == BANDA and f"+ {BANDA}" in SQL


def _tarefa(c, particao, faixa, prioridade, estado="pendente", fonte="pncp_contratacao"):
    c.execute("insert into public.precos_pncp_tarefas (campanha, fonte, particao, faixa, "
              "prioridade, estado, proxima_em, lease_ate) values ('c0063', %s, %s, %s, %s, %s, "
              "now() - interval '1 minute', case when %s = 'em_execucao' "
              "then now() + interval '5 minutes' end)",
              (fonte, particao, faixa, prioridade, estado, estado))


def _reservar_banda(c, minima, limite=10, fontes=("pncp_contratacao",)):
    c.execute("select particao from public.precos_pncp_reservar_banda('d', %s::text[], %s, 600, %s)",
              (list(fontes), limite, minima))
    return sorted(l[0] for l in c.fetchall())


@requer_pg
def test_reserva_so_a_partir_da_banda_e_sem_minima_e_a_reserva_comum(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _tarefa(c, "h1", "historico", 4)
        _tarefa(c, "r1", "recente", 30)
        _tarefa(c, "a1", "atualizacao", BANDA + 2)
        _tarefa(c, "a2", "atualizacao", BANDA + 6)
        assert _reservar_banda(c, BANDA) == ["a1", "a2"]
        assert _reservar_banda(c, BANDA) == []                     # já em execução
        assert _reservar_banda(c, None) == ["h1", "r1"]


@requer_pg
def test_mesma_escolha_da_reserva_comum_sem_minima(banco):
    escolhas = []
    for funcao in ("precos_pncp_reservar('d', %s::text[], 3, 600)",
                   "precos_pncp_reservar_banda('d', %s::text[], 3, 600, null)"):
        with banco.transaction(force_rollback=True), banco.cursor() as c:
            voltar_a_ser_servidor(c)
            for i in range(40):
                _tarefa(c, f"p{i}", "historico", (i * 7) % 13,
                        fonte=("pncp_contratacao", "pncp_descoberta")[i % 2])
            rodadas = []
            for _ in range(4):
                c.execute(f"select particao from public.{funcao}",
                          (["pncp_contratacao", "pncp_descoberta"],))
                rodadas.append(sorted(l[0] for l in c.fetchall()))
            escolhas.append(rodadas)
    assert escolhas[0] == escolhas[1] and escolhas[0][0]


@requer_pg
def test_pausa_vale_para_a_banda(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _tarefa(c, "a1", "atualizacao", BANDA)
        c.execute("update public.precos_pncp_controle set pausado = true where id = 1")
        assert _reservar_banda(c, BANDA) == []


@requer_pg
def test_banda_le_pelo_indice_da_fila(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("insert into public.precos_pncp_tarefas (campanha, fonte, particao, faixa, "
                  "prioridade) select 'c0063', 'pncp_contratacao', 'p' || g, "
                  "case when g % 10 = 0 then 'atualizacao' else 'historico' end, "
                  "case when g % 10 = 0 then 1000000 + g % 58 else g % 5000 end "
                  "from generate_series(1, 20000) g")
        c.execute("analyze public.precos_pncp_tarefas")
        c.execute("explain (format json) select f.id from public.precos_pncp_tarefas f "
                  "where f.fonte = 'pncp_contratacao' and f.estado in "
                  "('pendente','parcial','em_execucao') and f.prioridade >= 1000000 "
                  "and f.proxima_em <= now() order by f.prioridade, f.proxima_em, f.id limit 3")
        plano = json.dumps(c.fetchone()[0])
    assert "precos_pncp_tarefas_fila_fonte_idx" in plano and "Seq Scan" not in plano, plano


@requer_pg
def test_update_poe_a_atualizacao_na_banda_uma_vez_so(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _tarefa(c, "pend", "atualizacao", 6)
        _tarefa(c, "conc", "atualizacao", 10, estado="concluida")
        _tarefa(c, "exec", "atualizacao", 2, estado="em_execucao")
        _tarefa(c, "rec", "recente", 40)
        _tarefa(c, "desc", "atualizacao", 6, fonte="pncp_descoberta")
        c.execute(UPDATE)
        c.execute(UPDATE)                                          # idempotente
        c.execute("select particao, prioridade from public.precos_pncp_tarefas "
                  "where campanha = 'c0063'")
        lugar = dict(c.fetchall())
        c.execute(CONFERENCIA)
    assert lugar == {"pend": BANDA + 6, "conc": BANDA + 10, "exec": 2, "rec": 40, "desc": 6}


@requer_pg
def test_so_o_servidor_executa(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(f"select has_function_privilege('anon', '{FUNCAO}', 'execute'), "
                  f"has_function_privilege('authenticated', '{FUNCAO}', 'execute'), "
                  f"has_function_privilege('service_role', '{FUNCAO}', 'execute')")
        assert c.fetchone() == (False, False, True)


@requer_pg
@pytest.mark.parametrize("estrago, motivo", [
    (f"revoke execute on function {FUNCAO} from service_role", "service_role_sem_execute"),
    (f"grant execute on function {FUNCAO} to authenticated", "usuario_executa"),
    (f"alter function {FUNCAO} security definer", "virou_definer"),
    ("insert into public.precos_pncp_tarefas (campanha, fonte, particao, faixa, prioridade, "
     "criado_em) values ('c0063', 'pncp_contratacao', 'baixa', 'atualizacao', 3, "
     "now() - interval '1 hour')", "atualizacao_fora_da_banda"),
])
def test_conferencia_morde(banco, estrago, motivo):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(estrago)
        with pytest.raises(Exception, match=f"A 0063 não cumpriu o que afirma:.*{motivo}"):
            c.execute(CONFERENCIA)


@requer_pg
def test_tarefa_criada_durante_a_migracao_nao_derruba_a_conferencia(banco):
    # produção: o código antigo cria contratação fora da banda enquanto o
    # UPDATE lê a tabela; ela entra na banda pela repetição do UPDATE
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("insert into public.precos_pncp_tarefas (campanha, fonte, particao, faixa, "
                  "prioridade) values ('c0063', 'pncp_contratacao', 'nova', 'atualizacao', 3)")
        c.execute(CONFERENCIA)
