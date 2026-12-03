"""
A 0058: a concorrência do importador do PNCP passa a morar no controle (1–8),
para a rampa subir degrau a degrau sem recriar o contêiner; `req_por_s` aceita
até 50. Nenhum privilégio muda.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import voltar_a_ser_servidor  # noqa: E402

MIGRACAO = (pathlib.Path(__file__).resolve().parent.parent / "supabase" / "migrations"
            / "0058_precos_pncp_controle_concorrencia.sql")
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")


def test_cabecalho_e_sequencia():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0058 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0057_precos_pncp_buscar_na_enxuta.sql") + 1
    assert "grant" not in SQL.lower()


@requer_pg
@pytest.mark.parametrize("campo, valor, aceita", [
    # a 0060 (aplicada depois no ensaio) leva o teto a 32
    ("concorrencia", 8, True), ("concorrencia", 33, False), ("concorrencia", 0, False),
    ("concorrencia", None, True), ("req_por_s", 50, True), ("req_por_s", 51, False),
])
def test_limites(banco, campo, valor, aceita):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("set local role service_role")
        if aceita:
            c.execute(f"update public.precos_pncp_controle set {campo} = %s where id = 1", (valor,))
        else:
            with pytest.raises(Exception) as erro:
                c.execute(f"update public.precos_pncp_controle set {campo} = %s where id = 1", (valor,))
            assert getattr(erro.value, "sqlstate", "") == "23514"


@requer_pg
def test_conferencia_morde(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("grant select on public.precos_pncp_controle to authenticated")
        with pytest.raises(Exception, match="A 0058 não cumpriu o que afirma:.*usuario_alcanca"):
            c.execute(SQL[SQL.rindex("do $$"):])
