"""
Registro de autenticidade dos relatórios (20261224010000) num PostgreSQL
descartável: quem registra, quem lê, o que muda e o que não muda nunca.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
import secrets
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

RAIZ = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))

from ensaio_local import claims, como, voltar_a_ser_servidor  # noqa: E402

NOME = "20261224010000_relatorios_verificacao.sql"
TEXTO = (RAIZ / "supabase" / "migrations" / NOME).read_text(encoding="utf-8")
SQL = "\n".join(l for l in TEXTO.splitlines() if not l.strip().startswith("--"))
ALFABETO = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

requer_pg = pytest.mark.usefixtures("ensaio_sql")


@pytest.mark.parametrize("proibido", [
    r"\bto\s+anon\b", r"\bto\s+public\b", r"all\s+tables", r"default\s+privileges",
    r"disable\s+row\s+level", r"using\s*\(\s*true\s*\)", r"drop\s+table", r"\bcascade\b",
    r"\btruncate\s+table\b", r"alter\s+table\s+public\.(?!relatorio)"])
def test_nao_abre_nem_altera_o_que_nao_deve(proibido):
    assert not re.search(proibido, SQL, re.IGNORECASE), proibido


def test_na_sequencia_do_ensaio_antes_da_0027_e_com_estado_declarado():
    from ensaio_local import SEQUENCIA_EM_ENSAIO

    assert NOME in SEQUENCIA_EM_ENSAIO
    assert SEQUENCIA_EM_ENSAIO[-1] == "0027_service_role_sem_delete_na_trilha.sql"
    assert "ESTADO:" in TEXTO.splitlines()[1]
    assert "notify pgrst, 'reload schema'" in SQL


# ---------------------------------------------------------------------------
def codigo() -> str:
    return "".join(secrets.choice(ALFABETO) for _ in range(16))


def sha(texto: str) -> str:
    return hashlib.sha256(texto.encode()).hexdigest()


def arquivo(resultado="r1", cod=None, conteudo=None, tipo="cotacao", formato="pdf", **extra):
    return {"codigo": cod or codigo(), "tipo": tipo, "formato": formato,
            "hash_arquivo": sha(conteudo or uuid.uuid4().hex), "hash_decisorio": sha(resultado),
            "tamanho_bytes": 1234, "nome_arquivo": "relatorio.pdf", **extra}


@pytest.fixture(scope="module")
def cenario(banco):
    d: dict = {}
    with banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(TEXTO)      # reaplicar não muda nada
        for t in ("a", "b"):
            c.execute("insert into tenants (slug, nome, uf) values (%s,%s,'PA') returning id",
                      (f"ver-{t}-{uuid.uuid4().hex[:8]}", f"Prefeitura Fictícia {t.upper()}"))
            d[f"t_{t}"] = str(c.fetchone()[0])
            for s in ("1", "2"):
                c.execute("insert into secretarias (tenant_id, nome) values (%s,%s) returning id",
                          (d[f"t_{t}"], f"Secretaria {t}{s}"))
                d[f"s_{t}{s}"] = str(c.fetchone()[0])
        for nome, t, s, papel in (("dono", "a", "1", "usuario"), ("colega", "a", "1", "usuario"),
                                  ("outra_pasta", "a", "2", "usuario"),
                                  ("admin", "a", "1", "admin"), ("vizinho", "b", "1", "admin")):
            meta = {"papel": papel, "tenant_id": d[f"t_{t}"], "secretaria_id": d[f"s_{t}{s}"]}
            c.execute("insert into auth.users (email, raw_app_meta_data) values (%s,%s) returning id",
                      (f"{nome}-{uuid.uuid4().hex[:8]}@ensaio.invalid", json.dumps(meta)))
            uid = d[nome] = str(c.fetchone()[0])
            c.execute("insert into usuarios (nome, login, senha_hash, papel, tenant_id, "
                      "secretaria_id, auth_user_id) values (%s,%s,'x',%s,%s,%s,%s)",
                      (f"Servidor {nome}", f"{nome}-{uid[:8]}", papel, d[f"t_{t}"],
                       d[f"s_{t}{s}"], uid))
            d[f"jwt_{nome}"] = claims(uid, papel, d[f"t_{t}"], d[f"s_{t}{s}"])
    banco.commit()
    return d


@pytest.fixture
def pesquisa(banco, cenario):
    with banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute("insert into pesquisas_preco (tenant_id, secretaria_id, auth_user_id, nome, "
                  "estado) values (%s,%s,%s,'Cotação fictícia','completed') returning id",
                  (cenario["t_a"], cenario["s_a1"], cenario["dono"]))
        return str(c.fetchone()[0])


def registrar(banco, cenario, pesquisa, arquivos, *, quando=None, emissor=None, tenant=None,
              papel="service_role"):
    with banco.transaction(), banco.cursor() as c:
        como(c, "", papel)
        c.execute("select codigo, numero, estado from public.relatorio_registrar(%s,%s,%s,%s,%s)",
                  (tenant or cenario["t_a"], pesquisa, emissor or cenario["dono"],
                   quando or datetime.now(timezone.utc), json.dumps(arquivos)))
        return c.fetchall()


def executar(banco, jwt, sql, params=(), papel="authenticated"):
    """(sqlstate, linhas) como o usuário; grava de verdade quando dá certo."""
    import psycopg

    try:
        with banco.transaction(), banco.cursor() as c:
            como(c, jwt, papel)
            c.execute(sql, params)
            return None, c.fetchall() if c.description else c.rowcount
    except psycopg.Error as erro:
        return erro.sqlstate, None


def servidor(banco, sql, params=()):
    with banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(sql, params)
        return c.fetchall() if c.description else c.rowcount


def linha(banco, cod):
    return servidor(banco, "select id::text, estado, numero, substituido_por::text, acesso_publico "
                           "from relatorios_emitidos where codigo=%s", (cod,))[0]


# ---------------------------------------------------------------------------
@requer_pg
def test_registra_com_versao_responsavel_e_hash(banco, cenario, pesquisa):
    a = arquivo()
    assert registrar(banco, cenario, pesquisa, [a]) == [(a["codigo"], 1, "valido")]
    r = servidor(banco, "select versao_pesquisa, emitido_por::text, emitido_por_nome, hash_arquivo, "
                        "caminho, acesso_publico from relatorios_emitidos where codigo=%s",
                 (a["codigo"],))[0]
    assert r == (1, cenario["dono"], "Servidor dono", a["hash_arquivo"],
                 f"{cenario['t_a']}/{pesquisa}/{a['hash_arquivo']}.pdf", False)


@requer_pg
def test_repetir_a_entrega_e_idempotente_e_codigo_com_outro_conteudo_e_recusado(
        banco, cenario, pesquisa):
    import psycopg

    a = arquivo()
    registrar(banco, cenario, pesquisa, [a])
    assert registrar(banco, cenario, pesquisa, [a]) == [(a["codigo"], 1, "valido")]
    assert servidor(banco, "select count(*) from relatorio_emitido_eventos e join "
                           "relatorios_emitidos r on r.id=e.relatorio_id where r.codigo=%s",
                    (a["codigo"],)) == [(1,)]
    with pytest.raises(psycopg.errors.UniqueViolation):
        registrar(banco, cenario, pesquisa, [{**a, "hash_arquivo": sha("trocado")}])


@requer_pg
def test_pacote_entra_inteiro_ou_nao_entra(banco, cenario, pesquisa):
    import psycopg

    partes = [arquivo(), arquivo(tipo="analitico", formato="xlsx"),
              arquivo(tipo="pacote", formato="zip")]
    assert [n for _, n, _ in registrar(banco, cenario, pesquisa, partes)] == [1, 2, 3]
    ruim = [arquivo(), arquivo(formato="exe")]
    with pytest.raises(psycopg.Error):
        registrar(banco, cenario, pesquisa, ruim)
    assert servidor(banco, "select count(*) from relatorios_emitidos where codigo=%s",
                    (ruim[0]["codigo"],)) == [(0,)]


@requer_pg
def test_resultado_novo_substitui_segunda_via_nao(banco, cenario, pesquisa):
    antes = datetime.now(timezone.utc) - timedelta(minutes=30)
    a, via2, novo = arquivo("r1"), arquivo("r1", formato="docx"), arquivo("r2")
    registrar(banco, cenario, pesquisa, [a], quando=antes)
    registrar(banco, cenario, pesquisa, [via2], quando=antes + timedelta(minutes=1))
    assert linha(banco, a["codigo"])[1] == linha(banco, via2["codigo"])[1] == "valido"
    registrar(banco, cenario, pesquisa, [novo])
    novo_id = linha(banco, novo["codigo"])[0]
    for velho in (a, via2):
        assert linha(banco, velho["codigo"])[1::2] == ("substituido", novo_id)
    # arquivo antigo entregue tarde nasce substituído e não derruba o vigente
    tardio = arquivo("r0")
    assert registrar(banco, cenario, pesquisa, [tardio],
                     quando=antes - timedelta(minutes=1))[0][2] == "substituido"
    assert linha(banco, novo["codigo"])[1] == "valido"


@requer_pg
def test_revisao_da_cotacao_continua_a_numeracao_e_substitui(banco, cenario, pesquisa):
    a = arquivo("r1")
    registrar(banco, cenario, pesquisa, [a],
              quando=datetime.now(timezone.utc) - timedelta(minutes=5))
    erro, linhas = executar(banco, cenario["jwt_dono"],
                            "select public.revisar_pesquisa_preco(%s,'ensaio')", (pesquisa,))
    assert erro is None
    b = arquivo("r2")
    assert registrar(banco, cenario, str(linhas[0][0]), [b]) == [(b["codigo"], 2, "valido")]
    assert linha(banco, a["codigo"])[1] == "substituido"


@requer_pg
def test_emissoes_simultaneas_nao_repetem_numero(banco, cenario, pesquisa):
    import psycopg

    # `info.dsn` omite a senha de propósito: sem ela, só passa onde o banco
    # não a exige.
    dsn = psycopg.conninfo.make_conninfo(banco.info.dsn, password=banco.info.password or None)
    erros = []

    def emitir():
        try:
            with psycopg.connect(dsn, autocommit=True) as outra:
                registrar(outra, cenario, pesquisa, [arquivo("mesmo")])
        except Exception as e:  # noqa: BLE001
            erros.append(e)

    fios = [threading.Thread(target=emitir) for _ in range(8)]
    [f.start() for f in fios]
    [f.join() for f in fios]
    assert not erros
    assert servidor(banco, "select array_agg(numero order by numero) from relatorios_emitidos "
                           "where pesquisa_id=%s", (pesquisa,)) == [(list(range(1, 9)),)]


@requer_pg
@pytest.mark.parametrize("troca,estado", [
    ({"tenant": "t_b"}, "42501"), ({"emissor": "vizinho"}, "42501"),
    ({"quando": timedelta(hours=-3)}, "22023"), ({"quando": timedelta(minutes=10)}, "22023")])
def test_registro_recusa_escopo_e_data(banco, cenario, pesquisa, troca, estado):
    import psycopg

    kw = {k: (datetime.now(timezone.utc) + v if k == "quando" else cenario[v])
          for k, v in troca.items()}
    with pytest.raises(psycopg.Error) as e:
        registrar(banco, cenario, pesquisa, [arquivo()], **kw)
    assert e.value.sqlstate == estado


@requer_pg
def test_emissor_desativado_nao_emite(banco, cenario, pesquisa):
    import psycopg

    with banco.transaction(force_rollback=True):
        servidor(banco, "update usuarios set ativo=false where auth_user_id=%s", (cenario["dono"],))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            registrar(banco, cenario, pesquisa, [arquivo()])


@requer_pg
def test_usuario_nao_forja_registro_nem_consulta_pelas_rpcs_do_servidor(banco, cenario, pesquisa):
    jwt = cenario["jwt_dono"]
    for sql, params in (
            ("select * from public.relatorio_registrar(%s,%s,%s,now(),%s)",
             (cenario["t_a"], pesquisa, cenario["dono"], json.dumps([arquivo()]))),
            ("select * from public.relatorio_consultar(%s)", (codigo(),)),
            ("select * from public.relatorio_arquivo_publico(%s)", (codigo(),)),
            ("insert into public.relatorio_emitido_eventos (relatorio_id, tenant_id, tipo) "
             "values (gen_random_uuid(), %s, 'emitido')", (cenario["t_a"],)),
            ("update public.relatorios_emitidos set acesso_publico=true", ()),
            ("delete from public.relatorios_emitidos", ())):
        assert executar(banco, jwt, sql, params)[0] == "42501", sql
        assert executar(banco, "", sql, params, papel="anon")[0] == "42501", sql
    # nem a credencial de servidor escreve direto
    assert executar(banco, "", "update public.relatorios_emitidos set estado='valido'",
                    papel="service_role")[0] == "42501"
    assert executar(banco, "", "select * from public.relatorios_emitidos",
                    papel="service_role")[0] == "42501"


@requer_pg
def test_isolamento_de_leitura(banco, cenario, pesquisa):
    a = arquivo()
    registrar(banco, cenario, pesquisa, [a])
    for quem, ve in (("dono", 1), ("colega", 1), ("admin", 1), ("outra_pasta", 0), ("vizinho", 0)):
        jwt = cenario[f"jwt_{quem}"]
        for sql in ("select count(*) from public.relatorios_emitidos where codigo=%s",
                    "select count(distinct r.id) from public.relatorio_emitido_eventos e join "
                    "public.relatorios_emitidos r on r.id=e.relatorio_id where r.codigo=%s"):
            assert executar(banco, jwt, sql, (a["codigo"],)) == (None, [(ve,)]), quem
        rid = linha(banco, a["codigo"])[0]
        erro, _ = executar(banco, jwt, "select * from public.relatorio_download_interno(%s)", (rid,))
        assert erro == (None if ve else "42501"), quem


@requer_pg
def test_so_quem_escreve_revoga_e_revogado_e_final(banco, cenario, pesquisa):
    a = arquivo()
    registrar(banco, cenario, pesquisa, [a])
    rid = linha(banco, a["codigo"])[0]
    revoga = "select public.relatorio_revogar(%s,%s)"
    for quem in ("colega", "outra_pasta", "vizinho"):
        assert executar(banco, cenario[f"jwt_{quem}"], revoga, (rid, "motivo válido"))[0] == "42501"
    assert executar(banco, cenario["jwt_dono"], revoga, (rid, " x "))[0] == "22023"
    executar(banco, cenario["jwt_dono"], "select public.relatorio_definir_acesso(%s,true)", (rid,))
    assert executar(banco, cenario["jwt_dono"], revoga, (rid, "erro no quantitativo"))[0] is None
    assert linha(banco, a["codigo"])[1::3] == ("revogado", False)
    assert executar(banco, cenario["jwt_admin"], revoga, (rid, "de novo não"))[0] == "PT409"
    assert executar(banco, cenario["jwt_dono"],
                    "select public.relatorio_definir_acesso(%s,true)", (rid,))[0] == "PT409"
    # emissão nova não mexe na revogada
    registrar(banco, cenario, pesquisa, [arquivo("outro")])
    assert linha(banco, a["codigo"])[1] == "revogado"
    tipos = servidor(banco, "select array_agg(tipo order by id) from relatorio_emitido_eventos "
                            "where relatorio_id=%s", (rid,))[0][0]
    assert tipos == ["emitido", "acesso_liberado", "revogado"]


@requer_pg
def test_consulta_publica_so_o_necessario_e_arquivo_so_se_liberado(banco, cenario, pesquisa):
    a = arquivo()
    registrar(banco, cenario, pesquisa, [a])
    rid = linha(banco, a["codigo"])[0]
    with banco.transaction(), banco.cursor() as c:
        como(c, "", "service_role")
        c.execute("select * from public.relatorio_consultar(%s)", (a["codigo"],))
        campos = [d.name for d in c.description]
        r = dict(zip(campos, c.fetchone()))
        assert r["orgao"] == "Prefeitura Fictícia A" and r["download"] is False
        assert not {"emitido_por", "emitido_por_nome", "pesquisa_id", "tenant_id", "caminho",
                    "nome_arquivo", "motivo_revogacao", "substituido_por"} & set(campos)
        c.execute("select * from public.relatorio_consultar(%s)", (codigo(),))
        assert c.fetchall() == []
    pega = "select caminho from public.relatorio_arquivo_publico(%s)"
    assert executar(banco, "", pega, (a["codigo"],), "service_role") == (None, [])
    libera = "select public.relatorio_definir_acesso(%s,%s)"
    assert executar(banco, cenario["jwt_colega"], libera, (rid, True))[0] == "42501"
    assert executar(banco, cenario["jwt_dono"], libera, (rid, True))[0] is None
    assert len(executar(banco, "", pega, (a["codigo"],), "service_role")[1]) == 1
    assert executar(banco, cenario["jwt_dono"], libera, (rid, False))[0] is None
    assert executar(banco, "", pega, (a["codigo"],), "service_role") == (None, [])
    assert servidor(banco, "select count(*) from relatorio_emitido_eventos where relatorio_id=%s "
                           "and tipo='download_publico'", (rid,)) == [(1,)]


@requer_pg
@pytest.mark.parametrize("sql", [
    "update relatorios_emitidos set hash_arquivo=repeat('a',64) where codigo=%s",
    "update relatorios_emitidos set emitido_por_nome='Outro' where codigo=%s",
    "update relatorios_emitidos set emitido_em=now() where codigo=%s",
    "delete from relatorios_emitidos where codigo=%s",
    "update relatorio_emitido_eventos set tipo='emitido' where relatorio_id="
    "(select id from relatorios_emitidos where codigo=%s)",
    "delete from relatorio_emitido_eventos where relatorio_id="
    "(select id from relatorios_emitidos where codigo=%s)"])
def test_nem_o_dono_do_banco_reescreve(banco, cenario, pesquisa, sql):
    import psycopg

    a = arquivo()
    registrar(banco, cenario, pesquisa, [a])
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        servidor(banco, sql, (a["codigo"],))


CONFERENCIA = TEXTO[TEXTO.rindex("do $$"):]
MUTACOES = [
    ("alter table relatorios_emitidos disable row level security", "rls_desligado"),
    ("alter table relatorio_emitido_eventos no force row level security", "rls_desligado"),
    ("grant insert on relatorios_emitidos to authenticated", "privilegio_a_mais"),
    ("grant select on relatorios_emitidos to anon", "privilegio_a_mais"),
    ("grant update on relatorio_emitido_eventos to service_role", "privilegio_a_mais"),
    ("create policy x on relatorios_emitidos for select to authenticated using (true)", "politicas"),
    ('drop policy "relatorios_emitidos_le" on relatorios_emitidos; create policy x on '
     "relatorios_emitidos for select to authenticated using (true)", "leitura_sem_regra"),
    ("alter table relatorios_emitidos disable trigger relatorio_emitido_nucleo", "sem_imutabilidade"),
    ("drop trigger relatorio_evento_imutavel on relatorio_emitido_eventos", "sem_imutabilidade"),
    ("alter function relatorio_consultar(text) reset search_path", "definer_sem_search_path"),
    ("alter function relatorio_revogar(uuid,text) security invoker", "definer_sem_search_path"),
    ("grant execute on function relatorio_consultar(text) to anon", "anon_executa"),
    ("grant execute on function relatorio_registrar(uuid,uuid,uuid,timestamptz,jsonb) "
     "to authenticated", "so_do_servidor"),
    ("grant execute on function relatorio_revogar(uuid,text) to service_role", "so_do_usuario"),
    ("delete from config_app where chave='flag_relatorio_verificacao'", "flag_ausente"),
]
STORAGE = ("create schema storage; create table storage.buckets (id text primary key, name text, "
           "public boolean, file_size_limit bigint); create table storage.objects (bucket_id text); "
           "alter table storage.objects enable row level security; ")


@requer_pg
@pytest.mark.parametrize("mutacao,denuncia", MUTACOES + [
    (STORAGE, "bucket_nao_privado"),
    (STORAGE + "insert into storage.buckets values ('relatorios-emitidos','x',true,1)",
     "bucket_nao_privado"),
    (STORAGE + "insert into storage.buckets values ('relatorios-emitidos','x',false,1); "
     "create policy p on storage.objects for select to authenticated using (true)",
     "politica_alcanca_o_bucket")])
def test_a_conferencia_morde(banco, cenario, mutacao, denuncia):
    import psycopg

    with pytest.raises(psycopg.errors.RaiseException, match=denuncia):
        with banco.transaction(force_rollback=True), banco.cursor() as c:
            voltar_a_ser_servidor(c)
            c.execute(mutacao)
            c.execute(CONFERENCIA)


@requer_pg
def test_com_storage_cria_o_bucket_privado_e_a_conferencia_passa(banco, cenario):
    with banco.transaction(force_rollback=True), banco.cursor() as c:
        voltar_a_ser_servidor(c)
        c.execute(STORAGE)
        c.execute(TEXTO)
        c.execute("select public, file_size_limit from storage.buckets where id='relatorios-emitidos'")
        assert c.fetchone() == (False, 52428800)
