"""
A 0059: a reserva da fila do importador escolhe pelo índice, por fonte, em vez
de varrer as 150 mil tarefas a cada chamada (01/12/2026: ~147 MB lidos do
disco por reserva, na instância de 1 GB). Prova de que escolhe AS MESMAS
tarefas, na mesma ordem, que a 0045, e de que usa o índice.
"""

from __future__ import annotations

import json
import pathlib
import random
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import voltar_a_ser_servidor  # noqa: E402

MIGRACOES = pathlib.Path(__file__).resolve().parent.parent / "supabase" / "migrations"
MIGRACAO = MIGRACOES / "0059_precos_pncp_reservar_por_fonte.sql"
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")
FONTES = ("comprasgov_lote", "pncp_contratacao", "pncp_descoberta")


def _funcao(arquivo: str) -> str:
    texto = "\n".join(l for l in (MIGRACOES / arquivo).read_text(encoding="utf-8").splitlines()
                      if not l.strip().startswith("--"))
    inicio = texto.index("create or replace function public.precos_pncp_reservar(")
    return texto[inicio:texto.index("$$;", texto.index("as $$", inicio) + 5) + 3]


def test_cabecalho_e_sequencia():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0059 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "ROLLBACK" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0058_precos_pncp_controle_concorrencia.sql") + 1
    assert "security definer" not in SQL.lower() and "grant" not in SQL.lower()


def _cenario(c, n=3000):
    sorteio = random.Random(59)
    linhas = []
    for i in range(n):
        fonte = sorteio.choice(FONTES)
        estado = sorteio.choice(["pendente"] * 6 + ["parcial", "concluida", "falha", "em_execucao"])
        linhas.append((
            "c0059", fonte, f"p{i}", sorteio.randint(-2, 60), estado,
            sorteio.choice(["-1 hour", "-1 minute", "+1 hour"]),
            sorteio.choice(["-1 minute", "+1 hour"]) if estado == "em_execucao" else None))
    c.executemany(
        "insert into public.precos_pncp_tarefas (campanha, fonte, particao, prioridade, estado, "
        "proxima_em, lease_ate) values (%s, %s, %s, %s, %s, now() + %s::interval, "
        "case when %s::text is null then null else now() + %s::interval end)",
        [(cp, f, pa, pr, e, px, le, le) for cp, f, pa, pr, e, px, le in linhas])
    c.execute("analyze public.precos_pncp_tarefas")


def _reservar(c, fontes, limite):
    # o CONJUNTO reservado: `update … returning` não garante ordem de retorno
    # (nem na 0045); a ordem de prioridade aparece entre as rodadas
    c.execute("select particao from public.precos_pncp_reservar('d', %s::text[], %s, 600)",
              (list(fontes), limite))
    return sorted(l[0] for l in c.fetchall())


@requer_pg
@pytest.mark.parametrize("fontes, limite", [
    (("pncp_contratacao", "pncp_descoberta"), 3), (("comprasgov_lote",), 1),
    (("pncp_contratacao", "pncp_descoberta"), 25), (FONTES, 7),
])
def test_escolhe_as_mesmas_tarefas_da_0045_na_mesma_ordem(banco, fontes, limite):
    escolhas = {}
    for arquivo in ("0045_precos_pncp_fila.sql", MIGRACAO.name):
        with banco.transaction(force_rollback=True), banco.cursor() as c:
            voltar_a_ser_servidor(c)
            _cenario(c)
            c.execute(_funcao(arquivo))
            # três rodadas: cada uma pega as próximas (as anteriores viram em_execução)
            escolhas[arquivo] = [_reservar(c, fontes, limite) for _ in range(3)]
    antiga, nova = escolhas.values()
    assert sum(len(r) for r in antiga) > 0
    assert antiga == nova


@requer_pg
def test_pausa_e_lease_vivo_continuam_valendo(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("insert into public.precos_pncp_tarefas (campanha, fonte, particao, prioridade, "
                  "estado, lease_ate) values ('c0059', 'pncp_contratacao', 'viva', -5, "
                  "'em_execucao', now() + interval '5 minutes'), ('c0059', 'pncp_contratacao', "
                  "'vencida', -4, 'em_execucao', now() - interval '1 minute'), ('c0059', "
                  "'pncp_contratacao', 'normal', -3, 'pendente', null)")
        c.execute("update public.precos_pncp_controle set pausado = true where id = 1")
        assert _reservar(c, ("pncp_contratacao",), 5) == []
        c.execute("update public.precos_pncp_controle set pausado = false where id = 1")
        pegou = _reservar(c, ("pncp_contratacao",), 2)
        assert pegou == ["normal", "vencida"]


@requer_pg
def test_usa_o_indice_por_fonte(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _cenario(c, n=20000)
        c.execute("explain (format json) select f.id from public.precos_pncp_tarefas f "
                  "where f.fonte = 'pncp_contratacao' and f.estado in ('pendente','parcial','em_execucao') "
                  "and f.proxima_em <= now() order by f.prioridade, f.proxima_em, f.id limit 3")
        plano = json.dumps(c.fetchone()[0])
    assert "precos_pncp_tarefas_fila_fonte_idx" in plano, plano


@requer_pg
def test_conferencia_morde(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("drop index public.precos_pncp_tarefas_fila_fonte_idx")
        with pytest.raises(Exception, match="A 0059 não cumpriu o que afirma:.*sem_indice"):
            c.execute(SQL[SQL.rindex("do $$"):])
