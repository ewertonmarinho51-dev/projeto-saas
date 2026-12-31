"""
A 0060: a rampa do importador vai até 32 executores, o ritmo do Compras.gov
passa a morar no controle e cada registro recusado pela validação ganha uma
linha rastreável (`precos_pncp_recusas`), deduplicada por fonte, registro e
motivo. Usuário não alcança nada disso.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import voltar_a_ser_servidor  # noqa: E402

MIGRACAO = (pathlib.Path(__file__).resolve().parent.parent / "supabase" / "migrations"
            / "0060_precos_pncp_escala_e_recusas.sql")
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")


def test_cabecalho_e_sequencia():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0060 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "ROLLBACK" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0059_precos_pncp_reservar_por_fonte.sql") + 1
    assert "security definer" not in SQL.lower()
    # o único grant é o da tabela nova, para o servidor
    assert [l.strip() for l in SQL.lower().splitlines() if l.strip().startswith("grant")] == \
        ["grant select, insert, update on public.precos_pncp_recusas to service_role;"]


@requer_pg
@pytest.mark.parametrize("campo, valor, aceita", [
    ("concorrencia", 32, True), ("concorrencia", 12, True), ("concorrencia", 33, False),
    ("req_por_s_lote", 3, True), ("req_por_s_lote", 10, True), ("req_por_s_lote", 11, False),
    ("req_por_s_lote", 0, False), ("req_por_s_lote", None, True),
])
def test_limites(banco, campo, valor, aceita):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("set local role service_role")
        comando = f"update public.precos_pncp_controle set {campo} = %s where id = 1"
        if aceita:
            c.execute(comando, (valor,))
        else:
            with pytest.raises(Exception) as erro:
                c.execute(comando, (valor,))
            assert getattr(erro.value, "sqlstate", "") == "23514"


@requer_pg
def test_recusa_deduplica_e_guarda_a_primeira_vez(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("set local role service_role")
        inserir = ("insert into public.precos_pncp_recusas (fonte, registro, numero_controle, "
                   "numero_item, motivo, detalhe, ultima_em) values ('comprasgov_lote', 'r1', "
                   "'nc', 1, 'ITEM_NAO_HOMOLOGADO', %s, %s) on conflict (fonte, registro, motivo) "
                   "do update set detalhe = excluded.detalhe, ultima_em = excluded.ultima_em")
        c.execute(inserir, ("primeira", "2026-12-01T12:00:00Z"))
        c.execute(inserir, ("segunda", "2026-12-03T12:00:00Z"))
        c.execute("select count(*), min(detalhe), min(ultima_em)::date::text "
                  "from public.precos_pncp_recusas where registro = 'r1'")
        assert c.fetchone() == (1, "segunda", "2026-12-03")
        with pytest.raises(Exception) as erro:
            c.execute("delete from public.precos_pncp_recusas")
        assert getattr(erro.value, "sqlstate", "") == "42501"


@requer_pg
@pytest.mark.parametrize("papel", ["anon", "authenticated"])
def test_usuario_nao_alcanca_as_recusas(banco, papel):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(f"set local role {papel}")
        with pytest.raises(Exception) as erro:
            c.execute("select 1 from public.precos_pncp_recusas limit 1")
        assert getattr(erro.value, "sqlstate", "") == "42501"


@requer_pg
def test_conferencia_morde(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("grant select on public.precos_pncp_recusas to authenticated")
        with pytest.raises(Exception, match="A 0060 não cumpriu o que afirma:.*usuario_alcanca"):
            c.execute(SQL[SQL.rindex("do $$"):])
