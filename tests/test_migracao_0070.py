"""A 0070 no schema real: o evento novo entra, os antigos continuam, o resto não."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest

MIGRACOES = Path(__file__).resolve().parent.parent / "supabase" / "migrations"


def _tipos(arquivo):
    sql = (MIGRACOES / arquivo).read_text(encoding="utf-8")
    trecho = sql.split("add constraint pesquisa_preco_eventos_tipo_check")[1].split(";")[0]
    return set(re.findall(r"'([a-z_]+)'", trecho))


def test_so_acrescenta_um_tipo_aos_da_0029():
    antigos = _tipos("0029_cotacoes_unificadas.sql")
    assert len(antigos) == 20
    assert _tipos("0070_evento_cabecalho_editado.sql") == antigos | {"cabecalho_editado"}


@pytest.mark.usefixtures("ensaio_sql")
def test_o_banco_aceita_o_evento_novo_e_recusa_tipo_inventado(banco):
    with banco.cursor() as c:
        c.execute("insert into tenants (slug, nome) values (%s, 'Fictício') returning id",
                  (f"ev-{uuid.uuid4().hex[:8]}",))
        tenant = c.fetchone()[0]
        c.execute("insert into auth.users (email) values (%s) returning id",
                  (f"{uuid.uuid4().hex}@ficticio.test",))
        dono = c.fetchone()[0]
        c.execute("insert into usuarios (nome, login, senha_hash, papel, tenant_id, auth_user_id) "
                  "values ('Dono', %s, '', 'usuario', %s, %s)", (uuid.uuid4().hex, tenant, dono))
        c.execute("insert into pesquisas_preco (tenant_id, auth_user_id, nome) "
                  "values (%s, %s, 'Obra') returning id", (tenant, dono))
        pesquisa = c.fetchone()[0]
        inserir = ("insert into pesquisa_preco_eventos (pesquisa_id, tenant_id, ator, tipo) "
                   "values (%s, %s, %s, %s)")
        for tipo in ("cabecalho_editado", "item_editado"):
            c.execute(inserir, (pesquisa, tenant, dono, tipo))
        with pytest.raises(Exception, match="pesquisa_preco_eventos_tipo_check"):
            c.execute(inserir, (pesquisa, tenant, dono, "tipo_inventado"))
