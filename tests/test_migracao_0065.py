"""
A 0065: marco de visibilidade na enxuta e busca do que ENTROU depois dele.

O que precisa valer, como `authenticated`:

  * linha que entrou DEPOIS do instante volta, mesmo sendo a menos
    relevante da base (fora do top-N da busca comum);
  * linha que já estava lá não volta; mudança propagada pelo gatilho
    (vigência, termos) conta como entrada nova;
  * o mínimo de metade dos termos, a janela, a UF e a vigência valem;
  * anon não executa; o gatilho não é executável por usuário.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import claims, como, voltar_a_ser_servidor  # noqa: E402

RAIZ = pathlib.Path(__file__).resolve().parent.parent
MIGRACAO = RAIZ / "supabase" / "migrations" / "0065_precos_pncp_buscar_novos.sql"
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")
CONTROLE = "44444444000191-1-000065/2026"
NOVOS = "public.precos_pncp_buscar_novos(%s::text[], %s::timestamptz, %s, %s, %s, %s)"


def test_cabecalho_sequencia_e_contrato():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0065 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "ROLLBACK" in TEXTO
    assert "CORRIDA DE COMMIT" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) > \
        SEQUENCIA_EM_ENSAIO.index("0064_precos_pncp_buscar_em_camadas.sql")
    assert "A 0065 não cumpriu o que afirma" in SQL and SQL.rstrip().endswith("$$;")
    corpo = SQL[SQL.index("create or replace function public.precos_pncp_buscar_novos("):]
    corpo = corpo[:corpo.index("$$;")]
    assert "security invoker" in corpo and "set search_path = ''" in corpo
    assert "precos_pncp_bruto_completo" in corpo
    # a busca comum e a em camadas não são tocadas
    assert "function public.precos_pncp_buscar(" not in SQL
    assert "function public.precos_pncp_buscar_camadas(" not in SQL
    # sem backfill: a coluna nasce sem default
    assert "add column if not exists visivel_em timestamptz;" in SQL


def _inserir(c, ide, descricao, *, uf="PA", data="2026-06-01", vigente=True):
    c.execute("insert into public.precos_pncp_resultados (id_externo, numero_controle, "
              "numero_item, descricao, descricao_busca, unidade, quantidade, valor_unitario, "
              "data_resultado, uf, bruto, hash_linha, versao_coletor, vigente) values "
              "(%s, %s, %s, %s, %s, 'UN', 1, '1', %s, %s, '{}', 'h', 'v', %s)",
              (ide, CONTROLE, abs(hash(ide)) % 10**6, descricao, descricao.lower(), data, uf,
               vigente))


def _novos(c, termos, desde, uf=None, de=None, ate=None, limite=50):
    c.execute(f"select id_externo from {NOVOS}", (termos, desde, uf, de, ate, limite))
    return [l[0] for l in c.fetchall()]


def _preparar(c):
    voltar_a_ser_servidor(c)
    c.execute(SQL)
    c.execute("insert into public.precos_pncp_contratacoes (numero_controle, uf, estado) "
              "values (%s, 'PA', 'coletada') on conflict do nothing", (CONTROLE,))
    # a base de antes: muito "papel a4 branco 75g" relevante, já no índice
    for n in range(60):
        _inserir(c, f"0065#velha{n}", "PAPEL A4 BRANCO 75G RESMA PAPEL A4 BRANCO")
    _inserir(c, "0065#mudara", "PAPEL A4 BRANCO 75G", vigente=False)
    # linhas que já existiam não têm marco (é o estado logo após a migração)
    c.execute("update precos_interno.busca set visivel_em = null "
              "where id_externo like '0065#%'")
    c.execute("select clock_timestamp()")
    return c.fetchone()[0]


@requer_pg
def test_o_que_entrou_depois_volta_mesmo_fora_do_top_da_busca_comum(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        corte = _preparar(c)
        _inserir(c, "0065#nova", "Papel branco a4 75g")                # pouco relevante
        _inserir(c, "0065#outra_uf", "PAPEL A4 BRANCO 75G", uf="SP")
        _inserir(c, "0065#fora_janela", "PAPEL A4 BRANCO 75G", data="2020-01-01")
        _inserir(c, "0065#metade", "PAPEL CARTAO")                      # 1 de 4 termos
        _inserir(c, "0065#cancelada", "PAPEL A4 BRANCO 75G", vigente=False)
        c.execute("update public.precos_pncp_resultados set vigente = true "
                  "where id_externo = '0065#mudara'")
        termos = ["papel", "a4", "branco", "75g"]
        como(c, claims("u-a", papel="usuario"), "authenticated")
        comum = [l[0] for l in c.execute(
            "select id_externo from public.precos_pncp_buscar_camadas(%s::text[], %s, %s, %s, %s)",
            (termos, "PA", "2025-01-01", None, 50)).fetchall()]
        assert "0065#nova" not in comum                 # a busca comum não a vê
        novos = _novos(c, termos, corte, uf="PA", de="2025-01-01")
        assert set(novos) == {"0065#nova", "0065#mudara"}
        assert not any(i.startswith("0065#velha") for i in novos)
        # sem filtro de UF/janela, as outras entram; a de 1 termo e a cancelada, nunca
        todos = set(_novos(c, termos, corte))
        assert {"0065#outra_uf", "0065#fora_janela"} <= todos
        assert not {"0065#metade", "0065#cancelada"} & todos
        assert _novos(c, termos, None) == []           # sem instante, nada
        assert _novos(c, termos, corte, limite=1) == [_novos(c, termos, corte)[0]]


@requer_pg
def test_anon_nao_executa_e_conferencia_morde(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(SQL)
        c.execute("grant execute on function public.precos_pncp_buscar_novos"
                  "(text[], timestamptz, text, date, date, integer) to anon")
        with pytest.raises(Exception, match="A 0065 não cumpriu o que afirma:.*anon_executa"):
            c.execute(SQL[SQL.rindex("do $$"):])


@requer_pg
def test_idempotente(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(TEXTO)
        c.execute(TEXTO)
