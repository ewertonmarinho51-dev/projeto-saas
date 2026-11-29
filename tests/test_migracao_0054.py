"""
A 0054: a busca da 0052 escolhe os termos raros também para QUEM CHAMA de
verdade (`authenticated`), que não enxerga `pg_stats` de tabela com RLS.
Achado em produção: 899 ms como `postgres`, 6.263 ms como `authenticated`.
"""

from __future__ import annotations

import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import claims, como, voltar_a_ser_servidor  # noqa: E402

MIGRACAO = (pathlib.Path(__file__).resolve().parent.parent / "supabase" / "migrations"
            / "0054_precos_pncp_frequencia_dos_termos.sql")
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")
FREQ = "public.precos_pncp_frequencias()"


def test_cabecalho_e_sequencia():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0054 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "POR QUE O DEFINER NÃO ABRE NADA" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0053_precos_pncp_data_resultado_plausivel.sql") + 1
    assert "A 0054 não cumpriu o que afirma" in SQL and SQL.rstrip().endswith("$$;")


@pytest.mark.parametrize("proibido", [r"\bto\s+anon\b", r"\bto\s+public\b", r"\bdrop\b",
                                      r"disable\s+row", r"create\s+policy"])
def test_nao_abre(proibido):
    assert not re.search(proibido, SQL, re.IGNORECASE), proibido


def test_definer_e_estreito():
    corpo = SQL[SQL.index("create or replace function public.precos_pncp_frequencias()"):]
    corpo = corpo[:corpo.index("$$;")]
    assert "security definer" in corpo and "set search_path = ''" in corpo
    assert "s.tablename = 'precos_pncp_resultados'" in corpo and "s.attname = 'busca'" in corpo
    busca = SQL[SQL.index("create or replace function public.precos_pncp_buscar("):]
    assert "security invoker" in busca[:busca.index("as $$")]
    assert "public.precos_pncp_frequencias()" in busca


def _cenario(c):
    c.execute("insert into public.precos_pncp_contratacoes (numero_controle, uf, estado) "
              "values ('22222222000191-1-000054/2026', 'PA', 'coletada') on conflict do nothing")
    c.execute("insert into public.precos_pncp_resultados (id_externo, numero_controle, numero_item, "
              "descricao, descricao_busca, unidade, quantidade, valor_unitario, data_resultado, uf, "
              "bruto, hash_linha, versao_coletor) select '0054#' || g, "
              "'22222222000191-1-000054/2026', g, 'CABO', "
              "case when g % 50 = 0 then 'cabo condutores flexivel' else 'cabo comum' end, "
              "'UN', 1, 1, '2026-01-01', 'PA', '{}'::jsonb, 'h', 'v' from generate_series(1, 2000) g")
    c.execute("analyze public.precos_pncp_resultados")


@requer_pg
def test_quem_chama_enxerga_a_frequencia_e_pg_stats_nao(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _cenario(c)
        como(c, claims("u-a", papel="usuario"), "authenticated")
        c.execute("select count(*) from pg_stats where tablename = 'precos_pncp_resultados'")
        assert c.fetchone()[0] == 0          # o motivo da 0054
        c.execute(f"select lexema from {FREQ} order by frequencia desc limit 1")
        assert c.fetchone()[0] == "cab"      # "cabo" é a mais comum
        # e a busca acha as linhas raras (2 de 3 termos) como authenticated
        c.execute("select count(*) from public.precos_pncp_buscar("
                  "array['cabo','condutores','flexivel'], null, null, null, 200)")
        assert c.fetchone()[0] == 40


@requer_pg
def test_anon_nao_executa(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        como(c, claims("x", papel="usuario"), "anon")
        with pytest.raises(Exception) as erro:
            c.execute(f"select * from {FREQ}")
        assert getattr(erro.value, "sqlstate", "") == "42501"


@requer_pg
def test_conferencia_morde(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(f"grant execute on function {FREQ} to anon")
        with pytest.raises(Exception, match="A 0054 não cumpriu o que afirma"):
            c.execute(SQL[SQL.index("do $$"):])
