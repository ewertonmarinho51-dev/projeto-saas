"""
A 0053 aplicada de verdade: data de resultado impossível no índice do PNCP
vira a data de inclusão no PNCP, com a publicada registrada; o `bruto` não
muda; usuário não escreve a coluna nova.
"""

from __future__ import annotations

import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import voltar_a_ser_servidor  # noqa: E402

MIGRACAO = (pathlib.Path(__file__).resolve().parent.parent / "supabase" / "migrations"
            / "0053_precos_pncp_data_resultado_plausivel.sql")
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")
CONTROLE = "87564381000110-1-000379/2025"


def test_cabecalho_estado_rollback_e_o_que_nao_resolve():
    assert TEXTO.startswith("-- ## 0053 —")
    for trecho in ("## ESTADO:", "ROLLBACK", "O QUE ESTA MIGRAÇÃO NÃO RESOLVE"):
        assert trecho in TEXTO


@pytest.mark.parametrize("proibido", [r"\bto\s+anon\b", r"\bto\s+authenticated\b", r"\bgrant\b",
                                      r"\bdrop\b", r"\bdelete\b", r"disable\s+row"])
def test_nao_abre_nem_apaga(proibido):
    assert not re.search(proibido, SQL, re.IGNORECASE), proibido


def test_conferencia_e_sequencia():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert "A 0053 não cumpriu o que afirma" in SQL and SQL.rstrip().endswith("$$;")
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0052_precos_pncp_buscar_termos_raros.sql") + 1


def _inserir(c, n, data, inclusao):
    c.execute("insert into public.precos_pncp_contratacoes (numero_controle, uf, estado) "
              "values (%s, 'PA', 'coletada') on conflict do nothing", (CONTROLE,))
    c.execute(
        "insert into public.precos_pncp_resultados (id_externo, numero_controle, numero_item, "
        "descricao, descricao_busca, unidade, quantidade, valor_unitario, data_resultado, uf, "
        "bruto, hash_linha, versao_coletor) values (%s, %s, %s, 'ADESIVO PVC', 'adesivo pvc', "
        "'UN', 1, 7, %s, 'PA', jsonb_build_object('resultado', jsonb_build_object("
        "'dataResultado', %s::text, 'dataInclusao', %s::text)), 'h', 'v')",
        (f"0053#{n}", CONTROLE, n, data, data, inclusao))


@requer_pg
def test_corrige_preserva_e_e_idempotente(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("alter table public.precos_pncp_resultados "
                  "drop column if exists data_resultado_corrigida")
        _inserir(c, 1, "1858-11-17", "2025-11-27T05:23:51")
        _inserir(c, 2, "1900-01-01", "")                    # sem data plausível
        _inserir(c, 3, "2026-03-10", "2026-03-12T00:00:00")  # plausível: não muda
        c.execute(TEXTO)
        c.execute(TEXTO)                                     # idempotente
        c.execute("select id_externo, data_resultado::text, data_resultado_corrigida, "
                  "bruto->'resultado'->>'dataResultado' from public.precos_pncp_resultados "
                  "where id_externo like '0053#%' order by 1")
        linhas = c.fetchall()
    assert linhas[0][1:] == ("2025-11-27", {"informada": "1858-11-17", "usada": "dataInclusao"},
                             "1858-11-17")
    assert linhas[1][1:] == (None, {"informada": "1900-01-01", "usada": ""}, "1900-01-01")
    assert linhas[2][1:] == ("2026-03-10", None, "2026-03-10")


@requer_pg
def test_conferencia_morde_se_usuario_escrever_a_coluna(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(TEXTO)
        c.execute("grant update (data_resultado_corrigida) on public.precos_pncp_resultados "
                  "to authenticated")
        with pytest.raises(Exception, match="A 0053 não cumpriu o que afirma"):
            c.execute(SQL[SQL.index("do $$"):])
