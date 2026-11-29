"""
A 0056: tabela de busca enxuta do índice do PNCP, particionada por ano,
mantida por gatilho a partir da larga. Ninguém escreve nela direto; quem
lê é `authenticated` (por dentro da busca), nunca `anon`.
"""

from __future__ import annotations

import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import claims, como, voltar_a_ser_servidor  # noqa: E402

MIGRACAO = (pathlib.Path(__file__).resolve().parent.parent / "supabase" / "migrations"
            / "0056_precos_pncp_busca_enxuta.sql")
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")
CONTROLE = "33333333000191-1-000056/2026"


def test_cabecalho_e_sequencia():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0056 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "ROLLBACK" in TEXTO
    assert "PREENCHIMENTO EM PRODUÇÃO" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0055_precos_pncp_saude_do_banco.sql") + 1
    assert "A 0056 não cumpriu o que afirma" in SQL and SQL.rstrip().endswith("$$;")


@pytest.mark.parametrize("proibido", [r"\bto\s+anon\b", r"\bto\s+public\b", r"disable\s+row",
                                      r"grant\s+(insert|update|delete|truncate|all)",
                                      r"drop\s+table", r"\bpublic\.precos_pncp_\w+\s+enable"])
def test_nao_abre(proibido):
    assert not re.search(proibido, SQL, re.IGNORECASE), proibido


def _linha(c, ident, data, uf="PA", descricao="cabo flexivel pvc", vigente=True):
    c.execute("insert into public.precos_pncp_contratacoes (numero_controle, uf, estado) "
              "values (%s, 'PA', 'coletada') on conflict do nothing", (CONTROLE,))
    c.execute("insert into public.precos_pncp_resultados (id_externo, numero_controle, numero_item, "
              "descricao, descricao_busca, unidade, quantidade, valor_unitario, data_resultado, uf, "
              "bruto, hash_linha, versao_coletor, vigente) values "
              "(%s, %s, 1, upper(%s), %s, 'UN', 1, 1, %s, %s, '{}'::jsonb, 'h', 'v', %s)",
              (ident, CONTROLE, descricao, descricao, data, uf, vigente))


def _enxuta(c, ident):
    c.execute("select tableoid::regclass::text, dia::text, data_resultado::text, uf, vigente, "
              "busca::text, xmin::text from precos_interno.busca where id_externo = %s", (ident,))
    return c.fetchall()


@requer_pg
def test_gatilho_mantem_a_enxuta(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _linha(c, "0056#a", "2024-05-01")
        [(parte, dia, data, uf, vigente, busca, _)] = _enxuta(c, "0056#a")
        assert parte == "precos_interno.busca_2024" and dia == data == "2024-05-01"
        assert uf == "PA" and vigente and "'cab'" in busca

        # data muda de ano: troca de partição, sem sobrar a antiga
        c.execute("update public.precos_pncp_resultados set data_resultado = '2026-02-03' "
                  "where id_externo = '0056#a'")
        [(parte, dia, *_)] = _enxuta(c, "0056#a")
        assert parte == "precos_interno.busca_2026" and dia == "2026-02-03"

        # invalidação (vigente = false) e descrição nova chegam
        c.execute("update public.precos_pncp_resultados set vigente = false, "
                  "descricao_busca = 'lampada led' where id_externo = '0056#a'")
        [(_, _, _, _, vigente, busca, xmin)] = _enxuta(c, "0056#a")
        assert not vigente and "'lamp'" in busca and "'cab'" not in busca

        # coluna que a busca não lê: a enxuta nem é tocada
        c.execute("update public.precos_pncp_resultados set valor_unitario = 9 "
                  "where id_externo = '0056#a'")
        assert _enxuta(c, "0056#a")[0][6] == xmin

        # sem data: partição "antes", dia 2000-01-01
        _linha(c, "0056#b", None)
        [(parte, dia, data, *_)] = _enxuta(c, "0056#b")
        assert parte == "precos_interno.busca_antes" and dia == "2000-01-01" and data is None

        c.execute("delete from public.precos_pncp_resultados where id_externo in ('0056#a', '0056#b')")
        assert _enxuta(c, "0056#a") == [] and _enxuta(c, "0056#b") == []


@requer_pg
def test_upsert_do_importador_mantem_uma_linha(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _linha(c, "0056#c", "2025-03-01")
        c.execute("insert into public.precos_pncp_resultados (id_externo, numero_controle, numero_item, "
                  "descricao, descricao_busca, unidade, quantidade, valor_unitario, data_resultado, uf, "
                  "bruto, hash_linha, versao_coletor) values ('0056#c', %s, 1, 'X', 'tubo pvc', 'UN', "
                  "1, 1, '2025-09-01', 'PA', '{}'::jsonb, 'h2', 'v') on conflict (id_externo) do update "
                  "set descricao_busca = excluded.descricao_busca, data_resultado = excluded.data_resultado",
                  (CONTROLE,))
        linhas = _enxuta(c, "0056#c")
        assert len(linhas) == 1 and linhas[0][1] == "2025-09-01" and "'tub'" in linhas[0][5]


@requer_pg
def test_quem_le_e_quem_escreve(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        _linha(c, "0056#d", "2026-01-10")
        como(c, claims("u-a", papel="usuario"), "authenticated")
        c.execute("select count(*) from precos_interno.busca where id_externo = '0056#d'")
        assert c.fetchone()[0] == 1
    for papel, sql in [
        ("authenticated", "insert into precos_interno.busca values ('x', '2026-01-01', null, 'PA', true, '')"),
        ("authenticated", "delete from precos_interno.busca"),
        ("authenticated", "select count(*) from precos_interno.busca_2026"),
        ("service_role", "insert into precos_interno.busca values ('x', '2026-01-01', null, 'PA', true, '')"),
        ("service_role", "truncate precos_interno.busca"),
        ("anon", "select count(*) from precos_interno.busca"),
    ]:
        with banco.transaction(force_rollback=True), banco.cursor() as c:
            como(c, claims("u-a", papel="usuario"), papel)
            with pytest.raises(Exception) as erro:
                c.execute(sql)
            assert getattr(erro.value, "sqlstate", "") == "42501", (papel, sql)


@requer_pg
@pytest.mark.parametrize("mutacao, denuncia", [
    ("grant insert on precos_interno.busca to service_role", "alguem_escreve_direto"),
    ("grant select on precos_interno.busca_2025 to authenticated", "particao_aberta"),
    ("grant usage on schema precos_interno to anon", "anon_alcanca"),
    ("drop trigger precos_pncp_resultados_busca_del on public.precos_pncp_resultados",
     "gatilhos_faltando"),
    ("alter table precos_interno.busca disable row level security", "sem_rls"),
])
def test_conferencia_morde(banco, mutacao, denuncia):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(mutacao)
        with pytest.raises(Exception, match=f"A 0056 não cumpriu o que afirma:.*{denuncia}"):
            c.execute(SQL[SQL.rindex("do $$"):])


@requer_pg
def test_idempotente(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(TEXTO)
        c.execute(TEXTO)
