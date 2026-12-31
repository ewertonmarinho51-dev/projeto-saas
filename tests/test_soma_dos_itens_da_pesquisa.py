"""
A 20261231120000: a lista de pesquisas soma os itens como a página (QA-08).

A página soma `preco_total` dos itens não retirados na API
(`_soma_dos_itens`). A lista passa a pedir a mesma soma ao banco. Estas
provas conferem a regra (retirado não entra, sem total é NULL), que cada um
só soma o que o RLS deixa ler, que o anônimo não executa, e o rollback.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from test_migracao_0068 import _anon, _recusa, c, como, m, voltar_a_ser_servidor  # noqa: F401

pytestmark = pytest.mark.usefixtures("ensaio_sql")
NOME = "20261231120000_soma_dos_itens_da_pesquisa.sql"


def _soma(c, pesquisa):
    c.execute("select pesquisa_soma_dos_itens(p) from pesquisas_preco p where id = %s", (pesquisa,))
    linha = c.fetchone()
    return linha[0] if linha else "INVISIVEL"


def _totais(c, m, *totais):
    voltar_a_ser_servidor(c)
    for ident, total in zip(m["itens"], totais):
        c.execute("update pesquisa_preco_itens set preco_total = %s where id = %s", (total, ident))


def test_sem_total_nenhum_e_nulo_como_na_api(c, m):
    como(c, m["dono"])
    assert _soma(c, m["pesquisa"]) is None


def test_soma_os_totais_e_ignora_item_sem_total(c, m):
    _totais(c, m, Decimal("1234.5678"), None)
    como(c, m["dono"])
    assert _soma(c, m["pesquisa"]) == Decimal("1234.5678")
    _totais(c, m, Decimal("1234.5678"), Decimal("10.0022"))
    como(c, m["dono"])
    assert _soma(c, m["pesquisa"]) == Decimal("1244.5700")


def test_item_retirado_nao_entra_na_soma(c, m):
    _totais(c, m, Decimal("100"), Decimal("50"))
    c.execute("update pesquisa_preco_itens set removido_em = now() where id = %s", (m["itens"][1],))
    como(c, m["dono"])
    assert _soma(c, m["pesquisa"]) == Decimal("100")


def test_colega_do_orgao_soma_e_o_alheio_nao_ve(c, m):
    _totais(c, m, Decimal("7"), Decimal("3"))
    como(c, m["colega"])
    assert _soma(c, m["pesquisa"]) == Decimal("10")
    como(c, m["alheio"])
    assert _soma(c, m["pesquisa"]) == "INVISIVEL"


def test_anonimo_nao_executa(c, m):
    # Pela FUNÇÃO, não pela tabela: anon já não lê `pesquisas_preco`, e a
    # recusa viria dali mesmo sem o revoke.
    voltar_a_ser_servidor(c)
    c.execute("select has_function_privilege('anon', 'public.pesquisa_soma_dos_itens(public.pesquisas_preco)', "
              "'execute'), has_function_privilege('authenticated', "
              "'public.pesquisa_soma_dos_itens(public.pesquisas_preco)', 'execute')")
    assert c.fetchone() == (False, True)
    _anon(c)
    _recusa(c, "42501", "select public.pesquisa_soma_dos_itens(null::public.pesquisas_preco)")


def test_rollback_e_reaplicacao(banco, c):
    voltar_a_ser_servidor(c)
    base = Path(__file__).resolve().parent.parent / "supabase"
    with banco.transaction(force_rollback=True):
        c.execute((base / "rollback" / NOME).read_text(encoding="utf-8"))
        c.execute("select count(*) from pg_proc where proname = 'pesquisa_soma_dos_itens'")
        assert c.fetchone()[0] == 0
        c.execute((base / "migrations" / NOME).read_text(encoding="utf-8"))
        c.execute("select count(*) from pg_proc where proname = 'pesquisa_soma_dos_itens'")
        assert c.fetchone()[0] == 1
