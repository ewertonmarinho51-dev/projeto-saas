"""
A 0069: o consumo de IA fora de um processo (cotação, Gov Bot) é registrado em
nome de quem pediu — e só dele. Banco descartável com o schema real.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from ensaio_local import claims  # noqa: E402

pytestmark = pytest.mark.usefixtures("ensaio_sql")


def como(cursor, jwt, papel="authenticated"):
    """De SESSÃO, e não `set local`: a conexão do ensaio é autocommit."""
    cursor.execute(f"set role {papel}")
    cursor.execute("select set_config('request.jwt.claims', %s, false)", (jwt,))


def servidor(cursor):
    cursor.execute("reset role")
    cursor.execute("select set_config('request.jwt.claims', '', false)")


@pytest.fixture
def c(banco):
    with banco.cursor() as cursor:
        servidor(cursor)
        yield cursor
        servidor(cursor)


@pytest.fixture
def m(c):
    """Município A com dono, colega e admin; município B com um admin."""
    d = {}
    for t in ("a", "b"):
        c.execute("insert into tenants (slug, nome) values (%s, %s) returning id",
                  (f"ge-{uuid.uuid4().hex[:8]}", f"Município Fictício {t.upper()}"))
        d[t] = str(c.fetchone()[0])
    for quem, t, papel in (("dono", "a", "usuario"), ("colega", "a", "usuario"),
                           ("chefe", "a", "admin"), ("alheio", "b", "admin")):
        c.execute("insert into auth.users (email) values (%s) returning id",
                  (f"{uuid.uuid4().hex}@ficticio.test",))
        uid = str(c.fetchone()[0])
        c.execute("insert into usuarios (nome, login, senha_hash, papel, tenant_id, auth_user_id) "
                  "values (%s, %s, '', %s, %s, %s) returning id",
                  (quem, uuid.uuid4().hex, papel, d[t], uid))
        d[quem], d[quem + "_id"] = claims(uid, papel, d[t]), str(c.fetchone()[0])
    return d


def _gravar(c, tenant, usuario, secretaria=None, processo=None):
    # `returning`, como o PostgREST: exige também a política de leitura.
    c.execute("insert into geracoes (tenant_id, processo_id, usuario_id, secretaria_id, documento, "
              "motor, status) values (%s, %s, %s, %s, 'pesquisa_precos', 'openai', 'ok') "
              "returning id", (tenant, processo, usuario, secretaria))
    return c.fetchone()[0]


def test_conta_registra_o_proprio_consumo_sem_processo(c, m):
    como(c, m["dono"])
    assert _gravar(c, m["a"], m["dono_id"])


@pytest.mark.parametrize("tenant, usuario, extra", [
    ("a", "colega_id", {}),                              # em nome de outra pessoa
    ("a", None, {}),                                     # sem dizer quem
    ("b", "dono_id", {}),                                # em outro município
    ("a", "dono_id", {"secretaria": str(uuid.uuid4())}),  # em outra secretaria
    ("a", "dono_id", {"processo": str(uuid.uuid4())}),    # processo segue na 0020
])
def test_registro_que_nao_e_dela_e_recusado(c, m, tenant, usuario, extra):
    como(c, m["dono"])
    with pytest.raises(Exception, match="row-level security"):
        _gravar(c, m[tenant], m.get(usuario), **extra)


def test_so_a_propria_conta_e_o_admin_do_municipio_leem(c, m):
    como(c, m["dono"])
    linha = _gravar(c, m["a"], m["dono_id"])
    for quem, ve in (("dono", 1), ("colega", 0), ("chefe", 1), ("alheio", 0)):
        como(c, m[quem])
        c.execute("select count(*) from geracoes where id = %s", (linha,))
        assert c.fetchone()[0] == ve, quem


def test_registro_nao_se_altera_nem_se_apaga(c, m):
    como(c, m["dono"])
    linha = _gravar(c, m["a"], m["dono_id"])
    for comando in ("update geracoes set tokens_entrada = 0 where id = %s",
                    "delete from geracoes where id = %s"):
        with pytest.raises(Exception, match="permission denied"):
            c.execute(comando, (linha,))
