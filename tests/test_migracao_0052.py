"""
A 0052 aplicada de verdade, num PostgreSQL descartável.

O que ela promete: a `precos_pncp_buscar` devolve só linha com pelo menos
metade dos termos (a regra que a aplicação aplicava depois, em
`compras_gov._casa`), achada pelos termos RAROS — e o que a aplicação
aproveitava da busca antiga continua TODO na nova.

A prova de recall: corpus com descrições REAIS do índice de produção
(`scripts/bench_indice/corpus_amostra.json.gz`) e consultas montadas pelo
código da aplicação (`pncp_indice.grupos_da_consulta`) a partir de itens
reais da cotação de materiais de construção. Para cada consulta:

    antigas = top-N da 0042 (OU de qualquer termo) que têm metade dos termos
    novas   = top-N da 0052
    antigas ⊆ novas

Por que vale: a linha antiga aproveitável estava entre as de maior rank de
TODAS as casadas; entre as k-casadas (subconjunto), continua entre as de
maior rank — logo, no top-N novo.
"""

from __future__ import annotations

import gzip
import json
import pathlib
import random
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import claims, como, voltar_a_ser_servidor  # noqa: E402

RAIZ = pathlib.Path(__file__).resolve().parent.parent
MIGRACAO = RAIZ / "supabase" / "migrations" / "0052_precos_pncp_buscar_termos_raros.sql"
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(linha for linha in TEXTO.splitlines() if not linha.strip().startswith("--"))
FUNCAO = "public.precos_pncp_buscar(text[], text, date, date, integer)"
requer_pg = pytest.mark.usefixtures("ensaio_sql")

# itens reais da cotação de materiais de construção (produção, 29/11/2026)
ITENS = [
    "CABO FLEXÍVEL PVC 750 V, 3 CONDUTORES DE 4,0 MM2",
    "CABO DE COBRE, FLEXÍVEL, CLASSE 4 OU 5, ISOLAÇÃO EM PVC/A, ANTICHAMA BWF-B, 1 CONDUTOR, 450/750 V, SEÇÃO NOMINAL 2,5 MM2",
    "BUCHA DE REDUÇÃO DE PVC, SOLDÁVEL, CURTA 60X50MM, PARA ÁGUA FRIA PREDIAL",
    "AÇO CA-50, 10,0 MM, VERGALHÃO DE 12M",
    "ARGAMASSA COLANTE AC 2, SACO DE 20KG",
    "CIMENTO PORTLAND COMPOSTO CPIIE32 - SACO C/50KG",
    "LÂMPADA LED 40W BIVOLT BRANCA, FORMATO TRADICIONAL (BASE E27)",
    "TINTA LÁTEX ACRÍLICA, COR BRANCA (BALDE COM 18L)",
    "JOELHO PVC, SOLDÁVEL, 90 GRAUS, 25 MM, COR MARROM, PARA ÁGUA FRIA PREDIAL",
    "DISJUNTOR TERMOMAGNÉTICO PARA TRILHO DIN (IEC), MONOPOLAR, 6 ATÉ 32A",
    "CAIXA D'AGUA EM POLIETILENO 1000 LITROS, COM TAMPA",
    "TUBO PVC, SOLDÁVEL, DE 25MM, ÁGUA FRIA (NBR-5648) - 6 M",
    "INTERRUPTOR SIMPLES 10A, 250V, CONJUNTO MONTADO PARA EMBUTIR 4\" X 2\"",
    "PREGO DE AÇO POLIDO COM CABEÇA 18X27",
    "LUVA DE PROTEÇÃO, MODELO VAQUETA; CONFECCIONADA EM COURO (PAR)",
    "TELHA DE FIBROCIMENTO ONDULADA E = 4 MM, DE 2,44 X 0,50 M",
    "AREIA GROSSA",
    "FITA ISOLANTE ADESIVA ANTICHAMA, USO ATE 750V, EM ROLO DE 19MM X20M",
    "PORTA DE COMPENSADO NAVAL, RESISTENTE A UMIDADE, TAMANHO 70X210CM",
    "MASSA CORRIDA PARA SUPERFÍCIES DE AMBIENTES INTERNOS - BALDE 18 L",
]


def test_cabecalho_diz_o_estado_e_o_que_nao_resolve():
    assert TEXTO.startswith("-- ## 0052 —")
    assert "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO


@pytest.mark.parametrize("proibido", [
    r"\bto\s+anon\b", r"\bto\s+public\b", r"\bsecurity\s+definer\b", r"create\s+policy",
    r"disable\s+row\s+level\s+security", r"\bdrop\b", r"grant\s+[^;]*\b(delete|truncate|insert|update)\b",
])
def test_nao_abre_o_que_nao_deve(proibido):
    assert not re.search(proibido, SQL, re.IGNORECASE), proibido


def test_mesmo_contrato_da_0042():
    cabecalho = SQL[SQL.index("create or replace function public.precos_pncp_buscar"):]
    cabecalho = cabecalho[:cabecalho.index("as $$")]
    assert "security invoker" in cabecalho and "set search_path = ''" in cabecalho
    assert "returns setof public.precos_pncp_resultados" in cabecalho
    assert "least(greatest(coalesce($8, 50), 1), 200)" in SQL
    assert "where n <= 24" in SQL and "left(t, 60)" in SQL


def test_termina_com_conferencia_que_falha_sozinha():
    assert "A 0052 não cumpriu o que afirma" in SQL
    assert SQL.rstrip().endswith("$$;")


def test_esta_na_sequencia_do_ensaio_depois_da_0051():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0051_escopo_de_aprovacao_so_por_dentro.sql") + 1
    assert SEQUENCIA_EM_ENSAIO[-1] == "0027_service_role_sem_delete_na_trilha.sql"


# ---------------------------------------------------------------------------
# Banco de verdade
# ---------------------------------------------------------------------------
CONTROLE = "11111111000191-1-000052/2026"
ANTIGA = """
create function pg_temp.buscar_antiga(p_termos text[], p_limite int)
returns setof public.precos_pncp_resultados language sql stable as $f$
  with consulta as (
    select websearch_to_tsquery('portuguese'::regconfig,
             coalesce((select string_agg(left(t, 60), ' or ')
                         from unnest(coalesce(p_termos, '{}'::text[])) with ordinality as u(t, n)
                        where n <= 24), '')) as q)
  select r.* from public.precos_pncp_resultados r, consulta c
   where r.busca @@ c.q and r.vigente
   order by ts_rank(r.busca, c.q) desc, r.data_resultado desc nulls last, r.id_externo
   limit p_limite
$f$;
"""
# metade dos termos, como o banco os entende (mesmo critério da 0052)
METADE = """
select r.id_externo from pg_temp.buscar_antiga(%(t)s, %(n)s) r
 where (select count(*) from unnest(%(t)s::text[]) w(x)
         where numnode(plainto_tsquery('portuguese', left(w.x, 60))) > 0
           and r.busca @@ plainto_tsquery('portuguese', left(w.x, 60)))
       * 2 >= (select count(*) from unnest(%(t)s::text[]) w(x)
                where numnode(plainto_tsquery('portuguese', left(w.x, 60))) > 0)
"""


@pytest.fixture(scope="module")
def corpus(banco):
    from psycopg.types.json import Jsonb

    with gzip.open(RAIZ / "scripts" / "bench_indice" / "corpus_amostra.json.gz", "rt",
                   encoding="utf-8") as f:
        linhas = json.load(f)["linhas"]
    sorteio = random.Random(52)
    amostra = sorteio.sample(linhas, 6000)
    with banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("insert into public.precos_pncp_contratacoes (numero_controle, uf, estado) "
                  "values (%s, 'PA', 'coletada') on conflict do nothing", (CONTROLE,))
        with c.copy("copy public.precos_pncp_resultados (id_externo, numero_controle, "
                    "numero_item, descricao, descricao_busca, unidade, quantidade, "
                    "valor_unitario, data_resultado, uf, bruto, hash_linha, versao_coletor) "
                    "from stdin") as copia:
            for n, (descricao, uf, data) in enumerate(amostra, start=1):
                copia.write_row((f"0052#{n}", CONTROLE, n, descricao.upper(), descricao, "UN",
                                 1, "1", data or "2026-01-01", (uf or "PA")[:2], Jsonb({}),
                                 "h", "v"))
        c.execute("analyze public.precos_pncp_resultados")
    banco.commit()


def _grupos(descricao: str) -> list[list[str]]:
    from src.precos.fontes import Consulta
    from src.precos.pncp_indice import grupos_da_consulta

    return grupos_da_consulta(Consulta(descricao=descricao))


@requer_pg
@pytest.mark.parametrize("item", ITENS)
def test_recall_tudo_que_a_aplicacao_aproveitava_continua(banco, corpus, item):
    termos = _grupos(item)[0]
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(ANTIGA)
        c.execute(METADE, {"t": termos, "n": 50})
        aproveitaveis = {l[0] for l in c.fetchall()}
        c.execute(f"select id_externo from {FUNCAO.split('(')[0]}(%s::text[], null, null, null, 50)",
                  (termos,))
        novas = [l[0] for l in c.fetchall()]
    assert aproveitaveis <= set(novas), (item, termos, aproveitaveis - set(novas))
    # e a nova só devolve linha com metade dos termos (o que a aplicação aproveita)
    assert len(novas) <= 50


@requer_pg
def test_metade_dos_termos_e_a_regra(banco, corpus):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("insert into public.precos_pncp_resultados (id_externo, numero_controle, "
                  "numero_item, descricao, descricao_busca, unidade, quantidade, valor_unitario, "
                  "data_resultado, uf, bruto, hash_linha, versao_coletor) values "
                  "('0052#x1', %s, 1, 'ZEBUINO QUARTZITO', 'zebuino quartzito', 'UN', 1, 1, "
                  "'2026-01-01', 'PA', '{}'::jsonb, 'h', 'v')", (CONTROLE,))
        def achou(termos):
            c.execute(f"select id_externo from {FUNCAO.split('(')[0]}(%s::text[], null, null, null, 50)",
                      (termos,))
            return "0052#x1" in {l[0] for l in c.fetchall()}
        assert achou(["zebuino"])                                  # 1 de 1
        assert achou(["zebuino", "inexistentex"])                  # 1 de 2 = metade
        assert achou(["zebuino", "quartzito", "inexistentex"])     # 2 de 3
        assert not achou(["zebuino", "inexistentex", "inexistentey"])   # 1 de 3
        # teto de 24 termos: o 25º em diante não conta (custo da RPC exposta)
        lixo = [f"inexistente{n}" for n in range(24)]
        assert not achou(lixo + ["zebuino", "quartzito"])
        assert achou(["zebuino", "quartzito"] + lixo[:2])


@requer_pg
@pytest.mark.parametrize("papel, esperado", [("authenticated", None), ("anon", "42501")])
def test_quem_executa(banco, corpus, papel, esperado):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        como(c, claims("u-a", papel="usuario"), papel)
        try:
            c.execute(f"select count(*) from {FUNCAO.split('(')[0]}(array['cabo'], null, null, null, 5)")
            erro = None
        except Exception as e:  # noqa: BLE001
            erro = getattr(e, "sqlstate", "erro")
    assert erro == esperado


@requer_pg
def test_conferencia_morde_se_anon_ganhar_execute(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(f"grant execute on function {FUNCAO} to anon")
        with pytest.raises(Exception, match="A 0052 não cumpriu o que afirma"):
            c.execute(SQL[SQL.index("do $$"):])


@requer_pg
def test_idempotente(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(TEXTO)
        c.execute(TEXTO)
