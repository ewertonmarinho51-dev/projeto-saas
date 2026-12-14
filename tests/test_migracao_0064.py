"""
A 0064: busca do índice do PNCP em camadas (função NOVA, atrás de flag).

O que precisa valer, sobre descrições REAIS do corpus e consultas montadas
pelo código da aplicação, como `authenticated`:

  * mesma QUANTIDADE de linhas que a busca atual (o mínimo de termos, a
    janela, a UF e o limite são os mesmos);
  * quando todos os candidatos cabem no limite, o MESMO conjunto;
  * a ordem é por camada: nenhuma linha casa com mais termos que a
    anterior;
  * a busca atual não muda.
"""

from __future__ import annotations

import gzip
import json
import pathlib
import random
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import claims, como, voltar_a_ser_servidor  # noqa: E402

RAIZ = pathlib.Path(__file__).resolve().parent.parent
MIGRACOES = RAIZ / "supabase" / "migrations"
MIGRACAO = MIGRACOES / "0064_precos_pncp_buscar_em_camadas.sql"
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")
CONTROLE = "44444444000191-1-000064/2026"
ITENS = [
    "CABO FLEXÍVEL PVC 750 V, 3 CONDUTORES DE 4,0 MM2",
    "BUCHA DE REDUÇÃO DE PVC, SOLDÁVEL, CURTA 60X50MM, PARA ÁGUA FRIA PREDIAL",
    "CIMENTO PORTLAND COMPOSTO CPIIE32 - SACO C/50KG",
    "LÂMPADA LED 40W BIVOLT BRANCA, FORMATO TRADICIONAL (BASE E27)",
    "TINTA LÁTEX ACRÍLICA, COR BRANCA (BALDE COM 18L)",
    "TUBO PVC, SOLDÁVEL, DE 25MM, ÁGUA FRIA (NBR-5648) - 6 M",
    "LUVA DE PROTEÇÃO, MODELO VAQUETA; CONFECCIONADA EM COURO (PAR)",
    "AREIA GROSSA",
    "PAPEL A4 BRANCO 75G RESMA 500 FOLHAS",
    "DETERGENTE LÍQUIDO NEUTRO 500ML",
    "CANETA ESFEROGRÁFICA AZUL",
    "CADEADO SIMPLES, CORPO EM LATÃO MACIÇO, COM LARGURA DE 25 MM",
]
JANELAS = [(None, None, None), (None, "2025-11-29", None), ("PA", "2024-01-01", "2025-12-31")]


def test_cabecalho_sequencia_e_contrato():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0064 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "ROLLBACK" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) > \
        SEQUENCIA_EM_ENSAIO.index("0063_precos_pncp_fatia_da_atualizacao.sql")
    assert "A 0064 não cumpriu o que afirma" in SQL and SQL.rstrip().endswith("$$;")
    # função NOVA: a busca atual não é tocada
    assert "function public.precos_pncp_buscar(" not in SQL
    corpo = SQL[SQL.index("create or replace function public.precos_pncp_buscar_camadas("):]
    assert "returns setof public.precos_pncp_resultados" in corpo
    assert "security invoker" in corpo and "set search_path = ''" in corpo
    assert "security definer" not in SQL.lower()
    assert "precos_pncp_bruto_completo" in corpo     # bruto recomposto, como a atual


def _carregar(c, n=4000):
    with gzip.open(RAIZ / "scripts" / "bench_indice" / "corpus_amostra.json.gz", "rt",
                   encoding="utf-8") as f:
        linhas = json.load(f)["linhas"]
    amostra = random.Random(64).sample(linhas, n)
    c.execute("insert into public.precos_pncp_contratacoes (numero_controle, uf, estado) "
              "values (%s, 'PA', 'coletada') on conflict do nothing", (CONTROLE,))
    with c.copy("copy public.precos_pncp_resultados (id_externo, numero_controle, numero_item, "
                "descricao, descricao_busca, unidade, quantidade, valor_unitario, data_resultado, "
                "uf, bruto, hash_linha, versao_coletor, vigente) from stdin") as copia:
        for i, (descricao, uf, data) in enumerate(amostra, start=1):
            copia.write_row((f"0064#{i}", CONTROLE, i, descricao.upper(), descricao, "UN", 1, "1",
                             data or None, (uf or "PA")[:2], "{}", "h", "v", i % 17 != 0))
    c.execute("analyze public.precos_pncp_resultados")


def _termos(item: str) -> list[str]:
    from src.precos.fontes import Consulta
    from src.precos.pncp_indice import grupos_da_consulta

    return grupos_da_consulta(Consulta(descricao=item))[0]


def _casados(c, termos, ids) -> list[int]:
    """Quantos termos cada linha casa, na ordem devolvida."""
    c.execute("""
        select (select count(*) from unnest(%s::text[]) t
                 where b.busca @@ plainto_tsquery('portuguese', t)
                   and numnode(plainto_tsquery('portuguese', t)) > 0)
          from unnest(%s::text[]) with ordinality as e(id, ordem)
          join precos_interno.busca b on b.id_externo = e.id
         order by e.ordem""", (termos, ids))
    return [l[0] for l in c.fetchall()]


def _consultar(c, funcao, termos, uf, desde, ate, limite):
    c.execute(f"select id_externo from public.{funcao}(%s::text[], %s, %s, %s, %s)",
              (termos, uf, desde, ate, limite))
    return [l[0] for l in c.fetchall()]


@requer_pg
def test_mesma_quantidade_mesmo_minimo_e_ordem_por_camada(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _carregar(c)
        c.execute(SQL)
        como(c, claims("u-a", papel="usuario"), "authenticated")
        comparadas = iguais = 0
        for item in ITENS:
            termos = _termos(item)
            for uf, desde, ate in JANELAS:
                for limite in (5, 50):
                    atual = _consultar(c, "precos_pncp_buscar", termos, uf, desde, ate, limite)
                    nova = _consultar(c, "precos_pncp_buscar_camadas", termos, uf, desde, ate,
                                      limite)
                    contexto = (item, uf, desde, ate, limite)
                    assert len(nova) == len(atual), contexto
                    assert len(set(nova)) == len(nova), contexto
                    casados = _casados(c, termos, nova)
                    c.execute("select count(*) from unnest(%s::text[]) t "
                              "where numnode(plainto_tsquery('portuguese', t)) > 0", (termos,))
                    minimo = -(-c.fetchone()[0] // 2)
                    assert all(n >= minimo for n in casados), contexto
                    assert casados == sorted(casados, reverse=True), contexto
                    todos = _consultar(c, "precos_pncp_buscar", termos, uf, desde, ate, 200)
                    if len(todos) < limite:
                        # tudo cabe: o conjunto é o mesmo
                        assert set(nova) == set(atual), contexto
                        iguais += 1
                    comparadas += len(atual)
        assert comparadas > 300 and iguais > 5          # o cenário tem o que comparar


@requer_pg
def test_limite_pequeno_traz_primeiro_quem_casa_com_tudo(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _carregar(c, n=0)
        linhas = [("0064#t1", "PAPEL A4 BRANCO 75G"), ("0064#t2", "PAPEL A4 SULFITE"),
                  ("0064#t3", "PAPEL BRANCO PAPEL BRANCO PAPEL"), ("0064#t4", "CANETA AZUL")]
        for i, (ide, descricao) in enumerate(linhas, start=9001):
            c.execute("insert into public.precos_pncp_resultados (id_externo, numero_controle, "
                      "numero_item, descricao, descricao_busca, unidade, quantidade, "
                      "valor_unitario, data_resultado, uf, bruto, hash_linha, versao_coletor, "
                      "vigente) values (%s, %s, %s, %s, %s, 'UN', 1, '1', '2026-06-01', 'PA', "
                      "'{}', 'h', 'v', true)", (ide, CONTROLE, i, descricao, descricao.lower()))
        c.execute(SQL)
        como(c, claims("u-a", papel="usuario"), "authenticated")
        termos = ["papel", "a4", "branco", "75g"]
        nova = _consultar(c, "precos_pncp_buscar_camadas", termos, None, None, None, 1)
        assert nova == ["0064#t1"]                      # casa com os 4 termos
        nova3 = _consultar(c, "precos_pncp_buscar_camadas", termos, None, None, None, 3)
        assert nova3[0] == "0064#t1" and set(nova3[1:]) == {"0064#t2", "0064#t3"}
        assert "0064#t4" not in _consultar(c, "precos_pncp_buscar_camadas", termos,
                                           None, None, None, 50)


@requer_pg
def test_conferencia_morde_se_anon_executar(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(SQL)
        c.execute("grant execute on function public.precos_pncp_buscar_camadas"
                  "(text[], text, date, date, integer) to anon")
        with pytest.raises(Exception, match="A 0064 não cumpriu o que afirma:.*anon_executa"):
            c.execute(SQL[SQL.rindex("do $$"):])


@requer_pg
def test_idempotente(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(TEXTO)
        c.execute(TEXTO)
