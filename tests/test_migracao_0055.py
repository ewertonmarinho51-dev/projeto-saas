"""
A 0055: o regulador do importador lê a saúde do banco (conexões, tamanho,
consultas longas, bloqueios) por uma função estreita, só de `service_role`.
O disco do plano Pro cresce sozinho além dos 8 GB e é cobrado: o regulador
precisa ver o tamanho antes de gravar.
"""

from __future__ import annotations

import json
import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import claims, como, voltar_a_ser_servidor  # noqa: E402

MIGRACAO = (pathlib.Path(__file__).resolve().parent.parent / "supabase" / "migrations"
            / "0055_precos_pncp_saude_do_banco.sql")
TEXTO = MIGRACAO.read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
requer_pg = pytest.mark.usefixtures("ensaio_sql")
SAUDE = "public.precos_pncp_saude()"


def test_cabecalho_e_sequencia():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert TEXTO.startswith("-- ## 0055 —") and "## ESTADO:" in TEXTO
    assert "O QUE ESTA MIGRAÇÃO NÃO RESOLVE" in TEXTO and "POR QUE O DEFINER NÃO ABRE NADA" in TEXTO
    assert SEQUENCIA_EM_ENSAIO.index(MIGRACAO.name) == \
        SEQUENCIA_EM_ENSAIO.index("0054_precos_pncp_frequencia_dos_termos.sql") + 1
    assert "A 0055 não cumpriu o que afirma" in SQL and SQL.rstrip().endswith("$$;")


@pytest.mark.parametrize("proibido", [r"\bto\s+anon\b", r"\bto\s+public\b", r"\bto\s+authenticated\b",
                                      r"\bdrop\b", r"disable\s+row", r"\bquery\s*,", r"usename",
                                      r"client_addr", r"application_name"])
def test_nao_abre_nem_vaza(proibido):
    """Só contagens e tamanho: nenhum texto de consulta, usuário ou endereço."""
    assert not re.search(proibido, SQL, re.IGNORECASE), proibido


@requer_pg
def test_service_role_le_contagens(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("set local role service_role")
        c.execute(f"select {SAUDE}")
        saude = c.fetchone()[0]
        saude = saude if isinstance(saude, dict) else json.loads(saude)
        assert set(saude) == {"conexoes", "max_conexoes", "banco_bytes", "consultas_longas",
                              "esperando_bloqueio"}
        assert saude["conexoes"] >= 1 and saude["max_conexoes"] >= saude["conexoes"]
        assert saude["banco_bytes"] > 0 and saude["consultas_longas"] >= 0


@requer_pg
@pytest.mark.parametrize("papel", ["authenticated", "anon"])
def test_usuario_nao_executa(banco, papel):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        como(c, claims("u-a", papel="usuario"), papel)
        with pytest.raises(Exception) as erro:
            c.execute(f"select {SAUDE}")
        assert getattr(erro.value, "sqlstate", "") == "42501"


@requer_pg
def test_conferencia_morde(banco):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(f"grant execute on function {SAUDE} to authenticated")
        with pytest.raises(Exception, match="A 0055 não cumpriu o que afirma"):
            c.execute(SQL[SQL.index("do $$"):])
