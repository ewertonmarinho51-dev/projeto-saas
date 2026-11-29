"""
A 0057: a busca do índice do PNCP passa a filtrar e ranquear na enxuta
(0056) e só lê na larga as linhas escolhidas.

A prova que importa é de EQUIVALÊNCIA: sobre descrições REAIS do índice de
produção e consultas montadas pelo código da aplicação, a 0057 devolve
EXATAMENTE a mesma lista, na mesma ordem, que a 0054 — com e sem janela de
data, com e sem UF, como `authenticated`.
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
MIGRACAO = MIGRACOES / "0057_precos_pncp_buscar_na_enxuta.sql"
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")
CONTROLE = "44444444000191-1-000057/2026"
ITENS = [
    "CABO FLEXÍVEL PVC 750 V, 3 CONDUTORES DE 4,0 MM2",
    "BUCHA DE REDUÇÃO DE PVC, SOLDÁVEL, CURTA 60X50MM, PARA ÁGUA FRIA PREDIAL",
    "AÇO CA-50, 10,0 MM, VERGALHÃO DE 12M",
    "CIMENTO PORTLAND COMPOSTO CPIIE32 - SACO C/50KG",
    "LÂMPADA LED 40W BIVOLT BRANCA, FORMATO TRADICIONAL (BASE E27)",
    "TINTA LÁTEX ACRÍLICA, COR BRANCA (BALDE COM 18L)",
    "DISJUNTOR TERMOMAGNÉTICO PARA TRILHO DIN (IEC), MONOPOLAR, 6 ATÉ 32A",
    "TUBO PVC, SOLDÁVEL, DE 25MM, ÁGUA FRIA (NBR-5648) - 6 M",
    "LUVA DE PROTEÇÃO, MODELO VAQUETA; CONFECCIONADA EM COURO (PAR)",
    "AREIA GROSSA",
    "PAPEL A4 BRANCO 75G RESMA 500 FOLHAS",
    "CADEADO SIMPLES, CORPO EM LATÃO MACIÇO, COM LARGURA DE 25 MM",
]


def _funcao(arquivo: str) -> str:
    """Só o `create or replace function public.precos_pncp_buscar(...)` do arquivo."""
    texto = "\n".join(l for l in (MIGRACOES / arquivo).read_text(encoding="utf-8").splitlines()
                      if not l.strip().startswith("--"))
    inicio = texto.index("create or replace function public.precos_pncp_buscar(")
    return texto[inicio:texto.index("$$;", texto.index("as $$", inicio) + 5) + 3]


def test_cabecalho_e_sequencia():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0057 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "ROLLBACK" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0056_precos_pncp_busca_enxuta.sql") + 1
    assert SEQUENCIA_EM_ENSAIO[-1] == "0027_service_role_sem_delete_na_trilha.sql"
    assert "A 0057 não cumpriu o que afirma" in SQL and SQL.rstrip().endswith("$$;")


def test_mesmo_contrato():
    corpo = _funcao(MIGRACAO.name)
    assert "returns setof public.precos_pncp_resultados" in corpo
    assert "security invoker" in corpo and "set search_path = ''" in corpo
    assert "precos_interno.busca" in corpo and "public.precos_pncp_frequencias()" in corpo


def _carregar(c, n=4000):
    with gzip.open(RAIZ / "scripts" / "bench_indice" / "corpus_amostra.json.gz", "rt",
                   encoding="utf-8") as f:
        linhas = json.load(f)["linhas"]
    amostra = random.Random(57).sample(linhas, n)
    c.execute("insert into public.precos_pncp_contratacoes (numero_controle, uf, estado) "
              "values (%s, 'PA', 'coletada') on conflict do nothing", (CONTROLE,))
    with c.copy("copy public.precos_pncp_resultados (id_externo, numero_controle, numero_item, "
                "descricao, descricao_busca, unidade, quantidade, valor_unitario, data_resultado, "
                "uf, bruto, hash_linha, versao_coletor, vigente) from stdin") as copia:
        for i, (descricao, uf, data) in enumerate(amostra, start=1):
            copia.write_row((f"0057#{i}", CONTROLE, i, descricao.upper(), descricao, "UN", 1, "1",
                             data or None, (uf or "PA")[:2], "{}", "h", "v", i % 17 != 0))
    c.execute("analyze public.precos_pncp_resultados")


def _termos(item: str) -> list[str]:
    from src.precos.fontes import Consulta
    from src.precos.pncp_indice import grupos_da_consulta

    return grupos_da_consulta(Consulta(descricao=item))[0]


@requer_pg
def test_mesma_resposta_da_0054_na_mesma_ordem(banco):
    consultas = [(_termos(i), uf, desde, ate) for i in ITENS
                 for uf, desde, ate in [(None, None, None), (None, "2025-11-29", None),
                                        ("PA", "2024-01-01", "2025-12-31")]]
    respostas = {}
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _carregar(c)
        for arquivo in ("0054_precos_pncp_frequencia_dos_termos.sql", MIGRACAO.name):
            voltar_a_ser_servidor(c)
            c.execute(_funcao(arquivo))
            como(c, claims("u-a", papel="usuario"), "authenticated")
            respostas[arquivo] = []
            for termos, uf, desde, ate in consultas:
                c.execute("select id_externo from public.precos_pncp_buscar(%s::text[], %s, %s, %s, 50)",
                          (termos, uf, desde, ate))
                respostas[arquivo].append([l[0] for l in c.fetchall()])
    antiga, nova = respostas.values()
    assert sum(len(r) for r in antiga) > 200            # o cenário tem o que comparar
    for consulta, a, b in zip(consultas, antiga, nova):
        assert a == b, consulta


@requer_pg
def test_conferencia_recusa_enxuta_incompleta(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("alter table public.precos_pncp_resultados disable trigger precos_pncp_resultados_busca_ins")
        _carregar(c, n=50)
        c.execute("alter table public.precos_pncp_resultados enable trigger precos_pncp_resultados_busca_ins")
        with pytest.raises(Exception, match="A 0057 não cumpriu o que afirma:.*enxuta_incompleta"):
            c.execute(SQL[SQL.rindex("do $$"):])


@requer_pg
def test_conferencia_morde_se_anon_executar(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("grant execute on function public.precos_pncp_buscar(text[], text, date, date, integer) to anon")
        with pytest.raises(Exception, match="A 0057 não cumpriu o que afirma:.*anon_executa"):
            c.execute(SQL[SQL.rindex("do $$"):])


@requer_pg
def test_idempotente(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(TEXTO)
        c.execute(TEXTO)
