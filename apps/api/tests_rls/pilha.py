"""
Pilha descartável REAL para provar autorização — nada simulado.

PostgreSQL efêmero com o schema inteiro do repositório (o mesmo ensaio
das provas da raiz), GoTrue v2.197.0 oficial (o mesmo binário pinado do
`auth-real.yml`), PostgREST 12.2.12 e o gateway local que imita
`<projeto>.supabase.co`.

Assinatura ES256, e não o segredo HS256 que o `auth-real.yml` usa: o
projeto de produção assina com ES256 (JWKS conferido em 22/10/2026). Uma
prova feita em HS256 provaria um caminho que a produção não usa.

Só infraestrutura é cunhada aqui (chaves `anon` e `service_role`, para o
PostgREST e para a Admin API criar contas). TODO token de usuário vem de
login por senha no GoTrue.

Dois usos:
  * `subir()` — gerenciador de contexto, para o pytest (`conftest.py`);
  * linha de comando — para o E2E do web (job `web-e2e`):

        python tests_rls/pilha.py --estado /tmp/pilha.json

    sobe, semeia, grava o JSON (URL, chave publicável, contas com senha
    de TESTE) e fica de pé até receber SIGTERM ou o stdin fechar.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

RAIZ_API = Path(__file__).resolve().parent.parent
RAIZ_REPO = RAIZ_API.parent.parent
for caminho in (RAIZ_API, RAIZ_REPO, RAIZ_REPO / "scripts"):
    if str(caminho) not in sys.path:
        sys.path.insert(0, str(caminho))

VARIAVEIS = ("GOVCONECT_RLS_PG_DSN", "GOVCONECT_GOTRUE_TAR", "GOVCONECT_POSTGREST_BIN")

# Município A tem duas secretarias; B, uma. Cada conta é uma pergunta de
# autorização diferente — o rótulo diz qual.
CONTAS = (
    ("a1", "A", "A1", "usuario", True),
    ("a1_colega", "A", "A1", "usuario", True),
    ("a2", "A", "A2", "usuario", True),
    ("admin_a", "A", "A1", "admin", True),
    # Admins só dos E2E de administração: o limite da API é por usuário
    # (120/min), e cinco specs seguidos com `admin_a` estouravam a cota do
    # próximo — o `precos-escrita` caía em 429 no meio.
    ("admin_inst", "A", "A1", "admin", True),
    ("admin_base", "A", "A1", "admin", True),
    # Só do E2E de gestão da cotação: o limite da API é por usuário (120/min).
    ("a1_gestao", "A", "A1", "usuario", True),
    # Só para o E2E de usuários desativar e reativar (M7c): nenhuma outra
    # prova depende dela estar ativa.
    ("a1_alternavel", "A", "A1", "usuario", True),
    # Só da prova da sessão do lote (ADR-012): ela encerra TODAS as sessões
    # desta conta ("trocar a senha"), e nenhuma outra prova pode depender.
    ("a1_lote", "A", "A1", "usuario", True),
    # Só da prova de paridade visual (paridade.spec.ts): admin para ver o menu
    # inteiro, e própria pelo mesmo limite de 120/min por usuário.
    ("admin_visual", "A", "A1", "admin", True),
    # Só da auditoria global de telas (auditoria.spec.ts), pelo mesmo limite.
    ("admin_auditoria", "A", "A1", "admin", True),
    # Só da prova da consulta SINAPI (sinapi.spec.ts), pelo mesmo limite.
    ("a1_sinapi", "A", "A1", "usuario", True),
    # Só da prova da consulta SEOP-PA (seop.spec.ts), pelo mesmo limite.
    ("a1_seop", "A", "A1", "usuario", True),
    # Só da prova da consulta SIGTAP (sigtap.spec.ts), pelo mesmo limite.
    ("a1_sigtap", "A", "A1", "usuario", True),
    # Só da prova da consulta SICRO (sicro.spec.ts), pelo mesmo limite.
    ("a1_sicro", "A", "A1", "usuario", True),
    # Só da prova da consulta CMED (cmed.spec.ts), pelo mesmo limite.
    ("a1_cmed", "A", "A1", "usuario", True),
    # Só da prova do tema claro em aparelho no escuro (tema.spec.ts), idem.
    ("admin_tema", "A", "A1", "admin", True),
    # Só do E2E do editor de documentos (editor-documento.spec.ts): o tenant A
    # está no canário `wordcraft_editor`; o B não.
    ("editor_a", "A", "A1", "usuario", True),
    ("editor_b", "B", "B1", "usuario", True),
    # Só da medição de navegação (desempenho.spec.ts), idem: admin, menu inteiro.
    ("admin_desempenho", "A", "A1", "admin", True),
    # Só do E2E da elaboração automática (elaboracao.spec.ts), no canário do
    # tenant A: o limite de 5 entradas por e-mail também vale aqui.
    ("elaborador_a", "A", "A1", "usuario", True),
    # Só da prova de responsividade (responsividade.spec.ts), idem: percorre
    # todas as rotas. A do tenant B é a tela de Consolidar Demandas.
    ("admin_larguras", "A", "A1", "admin", True),
    # cotação automática de ponta a ponta (importar → cotar → aceitar → PDF)
    ("cotador_a", "A", "A1", "usuario", True),
    # Só da prova de que outro município não vê a cotação (cotacao-externa.spec.ts).
    ("cotador_b", "B", "B1", "usuario", True),
    # Só do E2E do lote com o navegador fechado (cotacao-sem-navegador.spec.ts).
    ("cotador_sessao", "A", "A1", "usuario", True),
    ("larguras_b", "B", "B1", "usuario", True),
    ("b1", "B", "B1", "usuario", True),
    ("a1_revogado", "A", "A1", "usuario", False),
    # Só do E2E de sessão (sessao.spec.ts): login e saída repetidos estourariam
    # o limite de 5 entradas por IP + e-mail das contas das outras provas.
    ("a1_sessao", "A", "A1", "usuario", True),
    ("b1_sessao", "B", "B1", "usuario", True),
    ("a1_sessao_revogada", "A", "A1", "usuario", False),
    # Só do E2E da verificação de relatórios (verificacao.spec.ts), idem.
    ("verificador_a", "A", "A1", "usuario", True),
    # Só da suíte da jornada do servidor (e2e/jornada/): uma conta por bloco,
    # pelo limite de 5 entradas por IP + e-mail a cada 15 minutos. Órgão próprio
    # (J): a suíte cria dezenas de pesquisas, e as das outras sairiam da lista.
    *((f"jornada_{n}", "J", "J1", "usuario", True) for n in range(1, 9)),
)


def _b64(dados: bytes) -> str:
    return base64.urlsafe_b64encode(dados).decode().rstrip("=")


def _chaves_es256() -> tuple[dict, dict]:
    """(JWK privada para o GoTrue assinar, JWK pública para o PostgREST)."""
    from cryptography.hazmat.primitives.asymmetric import ec

    privada = ec.generate_private_key(ec.SECP256R1())
    numeros = privada.private_numbers()
    kid = str(uuid.uuid4())
    publica = {"kty": "EC", "crv": "P-256", "kid": kid, "alg": "ES256",
               "use": "sig", "key_ops": ["verify"],
               "x": _b64(numeros.public_numbers.x.to_bytes(32, "big")),
               "y": _b64(numeros.public_numbers.y.to_bytes(32, "big"))}
    return ({**publica, "key_ops": ["sign", "verify"],
             "d": _b64(numeros.private_value.to_bytes(32, "big"))}, publica)


def _http(url: str, *, metodo="GET", token=None, apikey=None, corpo=None) -> dict:
    cabecalhos = {"Content-Type": "application/json"}
    if token:
        cabecalhos["Authorization"] = f"Bearer {token}"
    if apikey:
        cabecalhos["apikey"] = apikey
    pedido = urllib.request.Request(
        url, method=metodo, headers=cabecalhos,
        data=json.dumps(corpo).encode() if corpo is not None else None)
    with urllib.request.urlopen(pedido, timeout=15) as resposta:
        return json.loads(resposta.read() or b"null")


@dataclass
class Conta:
    rotulo: str
    auth_user_id: str
    token: str = field(repr=False)
    tenant_id: str
    secretaria_id: str | None
    papel: str
    email: str = ""
    # Senha de TESTE, gerada aqui, de uma conta que morre com o banco.
    senha: str = field(default="", repr=False)


@dataclass
class Pilha:
    url: str
    anon: str
    dsn: str
    segredo_hs256: str = field(repr=False)
    contas: dict[str, Conta] = field(default_factory=dict)
    # A chave de servidor DESCARTÁVEL da pilha (JWT legado service_role): é
    # o que a API do E2E usa como Admin do Auth para a sessão do lote.
    servidor: str = field(default="", repr=False)


def faltando() -> list[str]:
    return [v for v in VARIAVEIS if not os.getenv(v)]


@contextmanager
def subir():
    import psycopg
    from psycopg import sql

    import ensaio_auth_real as ar
    import ensaio_local as sql_harness
    import homologacao_stack

    dsn_admin = os.environ["GOVCONECT_RLS_PG_DSN"]
    config_pg = ar._local_connection(dsn_admin)
    trabalho = Path(os.environ.get("RUNNER_TEMP", RAIZ_API)) / f"pilha-rls-{uuid.uuid4().hex}"
    trabalho.mkdir(parents=True, mode=0o700)
    binario = ar.stage_auth(Path(os.environ["GOVCONECT_GOTRUE_TAR"]), trabalho / "auth-bin")
    ar._verify_auth_version(binario, trabalho)

    processos, logins, banco = [], [], None
    antigo = homologacao_stack.BINARIO_PGRST, homologacao_stack.PORTA_PGRST
    try:
        dsn, banco = sql_harness.criar_banco_descartavel(dsn_admin)
        login_auth, login_rest = "auth_" + uuid.uuid4().hex, "rest_" + uuid.uuid4().hex
        senha_auth, senha_rest, segredo = (secrets.token_urlsafe(48) for _ in range(3))
        with sql_harness.conectar_ensaio(dsn) as c:
            c.execute(sql_harness.PREAMBULO_ANTES_AUTH)
            for nome, senha in ((login_auth, senha_auth), (login_rest, senha_rest)):
                c.execute(sql.SQL("create role {} login noinherit password {}")
                          .format(sql.Identifier(nome), sql.Literal(senha)))
                logins.append(nome)
            c.execute(sql.SQL("alter schema auth owner to {}").format(sql.Identifier(login_auth)))
            c.execute(sql.SQL("grant usage, create on schema public to {}")
                      .format(sql.Identifier(login_auth)))
            c.execute(sql.SQL("grant authenticator to {}").format(sql.Identifier(login_rest)))

        p_auth, p_rest, p_gw = ar._available_port(), ar._available_port(), ar._available_port()
        p_storage = ar._available_port()
        servidor = homologacao_stack.cunhar_jwt("service_role", segredo, validade_s=3600)
        privada, publica = _chaves_es256()
        amb_auth = ar.auth_environment(
            database_url=ar._database_url(config_pg, database=banco, user=login_auth,
                                          password=senha_auth),
            secret=segredo, port=p_auth, gateway_port=p_gw)
        amb_auth.update({"GOTRUE_JWT_KEYS": json.dumps([privada]),
                         "GOTRUE_JWT_KEY_ID": privada["kid"],
                         "GOTRUE_JWT_VALID_METHODS": "HS256,ES256",
                         "GOTRUE_JWT_EXP": "600"})
        migrou = subprocess.run([str(binario), "migrate"], env=amb_auth, cwd=trabalho,
                                capture_output=True, timeout=90, check=False)
        assert migrou.returncode == 0, "GoTrue migrate falhou"
        with sql_harness.conectar_ensaio(dsn) as c:
            c.execute(sql.SQL("revoke create on schema public from {}")
                      .format(sql.Identifier(login_auth)))
            c.execute(sql.SQL("alter role {} in database {} set search_path = auth, public")
                      .format(sql.Identifier(login_auth), sql.Identifier(banco)))
            sql_harness.preparar(c, auth_real=True)

        processos.append(subprocess.Popen([str(binario), "serve"], cwd=trabalho, env=amb_auth,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        homologacao_stack._esperar_porta(p_auth, processo=processos[-1])

        # O PostgREST verifica as DUAS formas: ES256 (usuário, como em
        # produção) e HS256 (as chaves de infraestrutura cunhadas aqui).
        jwks_pgrst = json.dumps({"keys": [publica, {"kty": "oct", "alg": "HS256",
                                                    "k": _b64(segredo.encode())}]})
        homologacao_stack.BINARIO_PGRST = os.environ["GOVCONECT_POSTGREST_BIN"]
        homologacao_stack.PORTA_PGRST = p_rest
        processos.append(homologacao_stack.subir_postgrest(
            ar._database_url(config_pg, database=banco, user=login_rest, password=senha_rest),
            jwks_pgrst))
        processos.append(subprocess.Popen(
            [sys.executable, str(RAIZ_REPO / "scripts/gateway_supabase.py"),
             "--porta", str(p_gw), "--destino", f"http://127.0.0.1:{p_rest}",
             "--destino-auth", f"http://127.0.0.1:{p_auth}",
             "--destino-storage", f"http://127.0.0.1:{p_storage}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        # O Storage daqui é FALSO (em memória): só o contrato que a verificação
        # de relatórios usa. O bucket real tem prova na migração.
        processos.append(subprocess.Popen(
            [sys.executable, str(RAIZ_API / "tests_rls/storage_falso.py"),
             "--porta", str(p_storage)],
            env={**os.environ, "STORAGE_FALSO_CHAVE": servidor},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        homologacao_stack._esperar_porta(p_storage, processo=processos[-1])
        homologacao_stack._esperar_porta(p_gw, processo=processos[-1])

        url = f"http://127.0.0.1:{p_gw}"
        anon = homologacao_stack.cunhar_jwt("anon", segredo, validade_s=3600)
        jwks = _http(f"{url}/auth/v1/.well-known/jwks.json")
        assert [k.get("kid") for k in jwks.get("keys", [])] == [privada["kid"]], \
            "GoTrue não publicou a chave ES256"

        pilha = Pilha(url=url, anon=anon, dsn=dsn, segredo_hs256=segredo, servidor=servidor)
        _semear(pilha, dsn, servidor)
        yield pilha
    finally:
        ar._stop_children(processos)
        homologacao_stack.BINARIO_PGRST, homologacao_stack.PORTA_PGRST = antigo
        if banco is not None:
            sql_harness.descartar_banco(dsn_admin, banco)
        if logins:
            with sql_harness.conectar_ensaio(dsn_admin) as c:
                for nome in reversed(logins):
                    c.execute(sql.SQL("drop role if exists {}").format(sql.Identifier(nome)))


def _semear(pilha: Pilha, dsn: str, servidor: str) -> None:
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as c:
        tenants = {}
        for t in ("A", "B", "J"):
            tenants[t] = str(c.execute(
                "insert into public.tenants (slug, nome, uf) values (%s, %s, 'PA') returning id",
                (f"rls-{t.lower()}-{uuid.uuid4().hex[:8]}", f"Município {t}")).fetchone()[0])
        secretarias = {}
        for s in ("A1", "A2", "B1", "J1"):
            secretarias[s] = str(c.execute(
                "insert into public.secretarias (tenant_id, nome, sigla) values (%s, %s, %s) "
                "returning id", (tenants[s[0]], f"Secretaria {s}", s)).fetchone()[0])

        for rotulo, t, s, papel, ativo in CONTAS:
            email = f"{rotulo.replace('_', '-')}-{uuid.uuid4().hex[:8]}@example.invalid"
            senha = secrets.token_urlsafe(24)
            meta = {"tenant_id": tenants[t], "secretaria_id": secretarias[s], "papel": papel}
            criado = _http(f"{pilha.url}/auth/v1/admin/users", metodo="POST", token=servidor,
                           apikey=servidor, corpo={"email": email, "password": senha,
                                                   "email_confirm": True, "app_metadata": meta})
            uid = criado["id"]
            c.execute("insert into public.usuarios (nome, login, senha_hash, papel, ativo, "
                      "tenant_id, secretaria_id, auth_user_id) values "
                      "(%s, %s, 'nao-e-credencial', %s, %s, %s, %s, %s)",
                      (rotulo, email, papel, ativo, tenants[t], secretarias[s], uid))
            sessao = _http(f"{pilha.url}/auth/v1/token?grant_type=password", metodo="POST",
                           apikey=pilha.anon, corpo={"email": email, "password": senha})
            token = sessao["access_token"]
            cabecalho = json.loads(base64.urlsafe_b64decode(token.split(".")[0] + "=="))
            assert cabecalho["alg"] == "ES256", "GoTrue não assinou o usuário com ES256"
            pilha.contas[rotulo] = Conta(rotulo, uid, token, tenants[t], secretarias[s], papel,
                                         email=email, senha=senha)


def semear_precos(pilha: Pilha) -> dict:
    """Pesquisa de preços da conta `a1`, gravada direto no banco (como o
    Streamlit grava hoje). Valor global que NÃO cabe em float, um item
    ativo, um retirado da cotação (0029) e uma referência do PNCP."""
    import psycopg
    from psycopg.types.json import Jsonb

    a1 = pilha.contas["a1"]
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        def pesquisa(nome):
            return str(c.execute(
                "insert into public.pesquisas_preco (tenant_id, secretaria_id, auth_user_id, "
                "nome, estado, valor_global, idempotency_key) values (%s,%s,%s,%s,'review',"
                "12345678901234.5678,%s) returning id",
                (a1.tenant_id, a1.secretaria_id, a1.auth_user_id, nome,
                 uuid.uuid4().hex)).fetchone()[0])
        pesquisa_a = pesquisa("Luvas E2E")
        pesquisa_vazia = pesquisa("Sem itens")
        item = str(c.execute(
            "insert into public.pesquisa_preco_itens (pesquisa_id, tenant_id, numero, codigo, "
            "tipo_catalogo, descricao, unidade, quantidade, estado, metodo, preco_estimado, "
            "preco_total) values (%s,%s,1,'451234','CATMAT','Luva nitrílica','CX',1500,"
            "'review','mediana',2.3450,3517.5000) returning id",
            (pesquisa_a, a1.tenant_id)).fetchone()[0])
        # Item retirado da cotação: continua no banco, sai da leitura.
        c.execute(
            "insert into public.pesquisa_preco_itens (pesquisa_id, tenant_id, numero, "
            "descricao, quantidade, preco_estimado, removido_em) values "
            "(%s,%s,2,'Item retirado',1,999.9900,now())", (pesquisa_a, a1.tenant_id))
        c.execute(
            "insert into public.pesquisa_preco_referencias (item_id, tenant_id, fonte_id, "
            "fonte_nome, fonte_tipo, id_externo, raw_hash, descricao_original, "
            "valor_unitario_original, valor_unitario_normalizado, natureza_valor, status, bruto) "
            "values (%s,%s,'pncp','PNCP','sistema_oficial','ext-1','h1','Luva',2.3456,2.3456,"
            "'homologado','selected',%s)",
            (item, a1.tenant_id, Jsonb({"numeroControlePNCP": "12345678000190-1-000123/2025"})))
        # P0 de 14/11/2026 (cesta que "perde" o clique): pesquisa própria com
        # quatro referências FORA da cesta, para cliques rápidos seguidos —
        # não mexe na "Luvas E2E" que as outras provas leem.
        rapida = str(c.execute(
            "insert into public.pesquisas_preco (tenant_id, secretaria_id, auth_user_id, "
            "nome, estado, idempotency_key) values (%s,%s,%s,'Cesta rápida E2E','review',%s) "
            "returning id",
            (a1.tenant_id, a1.secretaria_id, a1.auth_user_id, uuid.uuid4().hex)).fetchone()[0])
        item_rapido = str(c.execute(
            "insert into public.pesquisa_preco_itens (pesquisa_id, tenant_id, numero, "
            "descricao, unidade, quantidade, estado) values "
            "(%s,%s,1,'Luva nitrílica','CX',10,'incomplete') returning id",
            (rapida, a1.tenant_id)).fetchone()[0])
        for n, valor in enumerate(("2.3000", "2.3500", "2.4000", "2.4500"), start=1):
            c.execute(
                "insert into public.pesquisa_preco_referencias (item_id, tenant_id, fonte_id, "
                "fonte_nome, fonte_tipo, id_externo, raw_hash, descricao_original, "
                "valor_unitario_original, valor_unitario_normalizado, natureza_valor, status, "
                "bruto) values (%s,%s,'pncp','PNCP','sistema_oficial',%s,%s,'Luva nitrílica',"
                "%s,%s,'homologado','candidate',%s)",
                (item_rapido, a1.tenant_id, f"rapida-{n}", f"rapida-h{n}", valor, valor,
                 Jsonb({"numeroControlePNCP": f"12345678000190-1-00020{n}/2025"})))
        c.execute(
            "insert into public.pesquisa_preco_referencias (item_id, tenant_id, fonte_id, "
            "fonte_nome, fonte_tipo, id_externo, raw_hash, descricao_original, "
            "valor_unitario_original, natureza_valor, status) values "
            "(%s,%s,'pncp','PNCP','sistema_oficial','sem-unidade','h-sem-unidade',"
            "'Luva nitrílica sem unidade comprovada',3,'homologado','candidate')",
            (item_rapido, a1.tenant_id))
    return {"pesquisa": pesquisa_a, "vazia": pesquisa_vazia, "item": item,
            "rapida_pesquisa": rapida, "rapida_item": item_rapido}


def semear_coleta(pilha: Pilha) -> str:
    """Pesquisa de `a1` com dois itens PENDENTES: o que a coleta processa."""
    import psycopg

    a1 = pilha.contas["a1"]
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        pid = str(c.execute(
            "insert into public.pesquisas_preco (tenant_id, secretaria_id, auth_user_id, nome, "
            "estado, idempotency_key) values (%s,%s,%s,'Coleta E2E','draft',%s) returning id",
            (a1.tenant_id, a1.secretaria_id, a1.auth_user_id, uuid.uuid4().hex)).fetchone()[0])
        for n in (1, 2):
            c.execute("insert into public.pesquisa_preco_itens (pesquisa_id, tenant_id, numero, "
                      "descricao, unidade, quantidade) values (%s,%s,%s,%s,'UN',10)",
                      (pid, a1.tenant_id, n, f"Item {n} da coleta"))
    return pid


# Também a de Consolidar Demandas (M4) e a do cadastro institucional
# (M7a), ligadas em produção: as telas novas seguem as mesmas flags.
FLAGS_DA_EMISSAO = ("flag_precos_ciencia_emissao", "flag_precos_relatorio_visual",
                    "flag_demand_consolidation", "flag_multi_prefeituras",
                    # Só na pilha: em produção o Centro continua DESLIGADO.
                    "flag_governance_center", "flag_clause_catalog_admin")


def ligar_flags_da_emissao(pilha: Pilha) -> None:
    """As flags que a produção tem ligadas para a emissão (v1.9.6+). A API
    as lê por `flags_do_app()` (0033), com o token do usuário."""
    import psycopg

    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        for chave in FLAGS_DA_EMISSAO:
            c.execute("insert into public.config_app (chave, valor) values (%s, 'on') "
                      "on conflict (chave) do update set valor = 'on'", (chave,))


def ligar_verificacao(pilha: Pilha, ligada: bool = True) -> None:
    """À parte das outras: com ela ligada, a API sem a credencial de
    verificação recusa emitir — e as provas antigas sobem sem a credencial."""
    import psycopg

    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        c.execute("insert into public.config_app (chave, valor) values "
                  "('flag_relatorio_verificacao', %s) "
                  "on conflict (chave) do update set valor = excluded.valor",
                  ("on" if ligada else "off",))


def semear_verificacao(pilha: Pilha, dono: str = "verificador_a") -> dict:
    """Uma cotação por emitir pela tela e, noutra, duas emissões já
    registradas com resultados diferentes: a primeira nasce substituída."""
    import psycopg
    from psycopg.types.json import Jsonb

    ligar_verificacao(pilha)
    conta = pilha.contas[dono]
    emitir, historico = (semear_emissao(pilha, dono=dono, concluida=True) for _ in range(2))
    codigos = ["7K3M9QXA2B4DHV8E", "7K3M9QXA2B4DHV8F"]
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        for n, codigo in enumerate(codigos):
            c.execute(
                "select * from public.relatorio_registrar(%s, %s, %s, now() - %s * interval "
                "'1 minute', %s)",
                (conta.tenant_id, historico, conta.auth_user_id, 30 - 20 * n, Jsonb([{
                    "codigo": codigo, "tipo": "cotacao", "formato": "pdf",
                    "nome_arquivo": f"ficticio-{n}.pdf", "mimetype": "application/pdf",
                    "tamanho_bytes": 1000 + n, "hash_arquivo": f"{n + 1}" * 64,
                    "hash_decisorio": "ab"[n] * 64}])))
    return {"emitir": emitir, "historico": historico,
            "substituido": codigos[0], "valido": codigos[1]}


def semear_emissao(pilha: Pilha, dono: str = "a1", *, concluida: bool = False) -> str:
    """Pesquisa de `dono` com um item EM REVISÃO e uma referência na cesta:
    a pendência "preço não confirmado pelo revisor" faz a emissão pedir
    ciência — o caminho que importa provar.

    `concluida=True` (pacote de 14/11/2026, UX-08: relatório só da cotação
    concluída): pesquisa e item concluídos, e o preço da cesta SINALIZADO
    (`warning`) — é o alerta da cesta que pede a ciência na emissão.

    O E2E usa outra conta (`admin_a`): o login do web limita 5 entradas
    por IP + e-mail a cada 15 min, e a `a1` já entra em vários specs."""
    import psycopg
    from psycopg.types.json import Jsonb

    ligar_flags_da_emissao(pilha)
    a1 = pilha.contas[dono]
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        pid = str(c.execute(
            "insert into public.pesquisas_preco (tenant_id, secretaria_id, auth_user_id, nome, "
            "objeto, estado, valor_global, idempotency_key) values (%s,%s,%s,'Emissão E2E',"
            "'Material de expediente',%s,351.75,%s) returning id",
            (a1.tenant_id, a1.secretaria_id, a1.auth_user_id,
             "completed" if concluida else "review", uuid.uuid4().hex)).fetchone()[0])
        item = str(c.execute(
            "insert into public.pesquisa_preco_itens (pesquisa_id, tenant_id, numero, codigo, "
            "tipo_catalogo, descricao, unidade, quantidade, estado, metodo, preco_estimado, "
            "preco_total) values (%s,%s,1,'451234','CATMAT','Caneta esferográfica azul','UN',150,"
            "%s,'mediana',2.3450,351.7500) returning id",
            (pid, a1.tenant_id, "complete" if concluida else "review")).fetchone()[0])
        c.execute(
            "insert into public.pesquisa_preco_referencias (item_id, tenant_id, fonte_id, "
            "fonte_nome, fonte_tipo, id_externo, raw_hash, descricao_original, "
            "valor_unitario_original, valor_unitario_normalizado, natureza_valor, status, bruto) "
            "values (%s,%s,'pncp','PNCP','sistema_oficial','ext-e1','he1','Caneta azul',2.3450,"
            "2.3450,'homologado',%s,%s)",
            (item, a1.tenant_id, "warning" if concluida else "selected",
             Jsonb({"numeroControlePNCP": "12345678000190-1-000124/2025"})))
    return pid


def semear_externa(pilha: Pilha, dono: str = "cotador_a") -> str:
    """Pesquisa em revisão com a cotação externa (0068) ligada — só no E2E."""
    import psycopg

    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        c.execute("insert into public.config_app (chave, valor) values ('flag_precos_cotacao_externa', 'on') "
                  "on conflict (chave) do update set valor = 'on'")
    return semear_emissao(pilha, dono=dono)


def semear_aplicacao(pilha: Pilha, dono: str = "a1") -> dict:
    """Processo de `dono` com planilha de um item e DFD/ETP gerados (DFD
    aprovado), e uma pesquisa CONCLUÍDA vinculada a ele com o mesmo item
    concluído — o que a aplicação ao processo precisa para ter efeito."""
    import psycopg
    from psycopg.types.json import Jsonb

    conta = pilha.contas[dono]
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        processo = str(c.execute(
            "insert into public.processos (tenant_id, secretaria_id, auth_user_id, orgao, objeto, "
            "etapa, dados, documentos, aprovados) values (%s,%s,%s,'Prefeitura','Canetas',2,%s,%s,"
            "'{dfd}') returning id",
            (conta.tenant_id, conta.secretaria_id, conta.auth_user_id,
             Jsonb({"objeto": "Canetas", "valor_estimado": 300.0,
                    "itens": [{"codigo": "451234", "descricao": "Caneta esferográfica azul",
                               "unidade": "UN", "quantidade": 150, "valor_unitario": 2.0}]}),
             Jsonb({"dfd": "## DFD", "etp": "## ETP"}))).fetchone()[0])
        pesquisa = str(c.execute(
            "insert into public.pesquisas_preco (tenant_id, secretaria_id, auth_user_id, nome, "
            "estado, processo_id, idempotency_key) values (%s,%s,%s,'Aplicação E2E','completed',%s,%s) "
            "returning id",
            (conta.tenant_id, conta.secretaria_id, conta.auth_user_id, processo,
             uuid.uuid4().hex)).fetchone()[0])
        c.execute(
            "insert into public.pesquisa_preco_itens (pesquisa_id, tenant_id, numero, codigo, "
            "tipo_catalogo, descricao, unidade, quantidade, estado, metodo, preco_estimado, "
            "preco_total) values (%s,%s,1,'451234','CATMAT','Caneta esferográfica azul','UN',150,"
            "'complete','mediana',2.3450,351.7500)", (pesquisa, conta.tenant_id))
    return {"processo": processo, "pesquisa": pesquisa}


def gravar_planilha_e2e(pasta: Path) -> Path:
    """A planilha que o E2E importa: dois itens, um com quantidade decimal."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Código", "Descrição", "Unidade", "Quantidade"])
    ws.append(["451234", "Caneta esferográfica azul", "UN", 150])
    ws.append(["", "Papel A4 75 g/m²", "RESMA", "12,5"])
    caminho = pasta / "itens-e2e.xlsx"
    wb.save(caminho)
    return caminho


# Índice do PNCP (0042) da pilha: resultados homologados com a forma REAL
# da API (publicador e link de origem da Licitanet), para a cotação
# automática do E2E achar propostas sem sair para a rede. Gasolina: três
# preços próximos; papel: quatro equivalentes ("para impressão" × "sulfite").
INDICE_E2E = (
    ("04873600000115-1-000173/2026", 1, "GASOLINA COMUM", "LITRO", "7.60"),
    ("34887950000100-1-000023/2026", 1, "GASOLINA COMUM", "LITRO", "7.39"),
    ("12884091000154-1-000005/2026", 1, "GASOLINA COMUM", "LITRO", "7.16"),
    ("04873600000115-1-000180/2026", 2, "PAPEL PARA IMPRESSAO A4 75 G RESMA 500 FOLHAS", "RESMA", "24.90"),
    ("34887950000100-1-000030/2026", 2, "PAPEL PARA IMPRESSAO A4 75 G RESMA 500 FOLHAS", "RESMA", "25.40"),
    ("12884091000154-1-000011/2026", 2, "PAPEL PARA IMPRESSAO A4 75 G RESMA 500 FOLHAS", "RESMA", "26.10"),
    ("05196530000170-1-000043/2026", 2, "PAPEL PARA IMPRESSAO A4 75 G RESMA 500 FOLHAS", "RESMA", "25.20"),
)


def semear_indice_pncp(pilha: Pilha) -> int:
    import psycopg
    from datetime import date, timedelta

    data = (date.today() - timedelta(days=15)).isoformat()
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        for controle, numero, descricao, unidade, valor in INDICE_E2E:
            cnpj, ano = controle[:14], controle[-4:]
            seq = int(controle.split("-")[2].split("/")[0])
            bruto = {
                "contratacao": {
                    "numeroControlePNCP": controle,
                    "linkSistemaOrigem": f"https://licitanet.com.br/sessao/{seq}",
                    "usuarioNome": "Licitanet Licitações Eletrônicas LTDA",
                    "modalidadeNome": "Pregão - Eletrônico",
                    "orgaoEntidade": {"cnpj": cnpj, "razaoSocial": f"MUNICIPIO {seq}"},
                    "unidadeOrgao": {"ufSigla": "PA", "municipioNome": "Augusto Corrêa"}},
                "item": {"numeroItem": numero, "descricao": descricao, "unidadeMedida": unidade,
                         "quantidade": 100.0, "materialOuServico": "M",
                         "criterioJulgamentoNome": "Menor preço", "situacaoCompraItem": 2,
                         "situacaoCompraItemNome": "Homologado"},
                "resultado": {"sequencialResultado": 1, "niFornecedor": "48619057000108",
                              "tipoPessoa": "PJ", "nomeRazaoSocialFornecedor": "FORNECEDOR E2E",
                              "valorUnitarioHomologado": float(valor), "quantidadeHomologada": 100.0,
                              "valorTotalHomologado": round(float(valor) * 100, 2),
                              "dataResultado": data}}
            c.execute("insert into public.precos_pncp_contratacoes (numero_controle, uf, estado) "
                      "values (%s, 'PA', 'coletada') on conflict do nothing", (controle,))
            c.execute(
                "insert into public.precos_pncp_resultados (id_externo, numero_controle, numero_item, "
                "descricao, descricao_busca, unidade, quantidade, valor_unitario, valor_total, "
                "data_resultado, uf, plataforma, bruto, hash_linha, versao_coletor) values "
                "(%s,%s,%s,%s,%s,%s,100,%s,%s,%s,'PA','Licitanet',%s::jsonb,'e2e','e2e') "
                "on conflict (id_externo) do nothing",
                (f"{controle}#{numero}#1", controle, numero, descricao, descricao.lower(), unidade,
                 valor, round(float(valor) * 100, 2), data, json.dumps(bruto)))
    return len(INDICE_E2E)


# Valores REAIS do SINAPI 10/2026, Pará (`tests/fixtures/fontes_precos/
# sinapi_2026_10_amostra.xlsx`): tipo, regime, código, descrição, unidade,
# valor, aba e linha da planilha oficial.
SINAPI_E2E = (
    ("insumo", "sem_desoneracao", "1379", "CIMENTO PORTLAND COMPOSTO CP II-32", "KG",
     "1.08", "ISD", 1169, "MATERIAL", "C", None),
    ("insumo", "com_desoneracao", "1379", "CIMENTO PORTLAND COMPOSTO CP II-32", "KG",
     "1.08", "ICD", 1169, "MATERIAL", "C", None),
    ("composicao", "sem_desoneracao", "104658",
     "PISO PODOTÁTIL DE ALERTA OU DIRECIONAL, DE CONCRETO, ASSENTADO SOBRE ARGAMASSA. "
     "AF_03/2024", "M2", "189.32", "CSD", 11, "Acessibilidade", None, "0"),
)


def semear_sinapi(pilha: Pilha) -> int:
    """Uma versão publicada da competência 10/2026 com três referências do
    Pará, e a consulta ligada (`referencia_custos_sinapi`)."""
    import psycopg

    from src.precos import sinapi
    from src.precos.pncp_indice import texto_de_busca

    sha = "2e99cde7594353af311963d93c6defcc89bbd62de64d8282c2335c5e9a7c66d4"
    url = sinapi.url_da_competencia("2026-10")
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        c.execute("insert into public.config_app (chave, valor) values "
                  "('flag_referencia_custos_sinapi', 'on') "
                  "on conflict (chave) do update set valor = 'on'")
        c.execute("insert into public.precos_sinapi_versoes (competencia, sha256, estado, "
                  "vigente, url, data_emissao, ufs, linhas, validas, versao_parser) values "
                  "('2026-10', %s, 'publicado', true, %s, '2026-11-12', '{PA}', 3, 3, %s) "
                  "on conflict do nothing", (sha, url, sinapi.VERSAO_PARSER))
        for tipo, regime, codigo, descricao, unidade, valor, aba, linha, classe, origem, pas in SINAPI_E2E:
            c.execute(
                "insert into public.precos_sinapi_registros (registro_id, competencia, "
                "arquivo_sha256, vigente, tipo, regime, codigo, descricao, descricao_busca, "
                "unidade, uf, valor, classificacao, origem_preco, percentual_sp, aba, "
                "linha_planilha, url_arquivo, hash_linha, versao_parser) values "
                "(%s, '2026-10', %s, true, %s, %s, %s, %s, %s, %s, 'PA', %s, %s, %s, %s, %s, "
                "%s, %s, 'e2e', %s) on conflict (registro_id) do nothing",
                (sinapi.chave_da_linha("2026-10", tipo, codigo, "PA", regime), sha, tipo,
                 regime, codigo, descricao, texto_de_busca(descricao), unidade, valor, classe, origem,
                 pas, aba, linha, url, sinapi.VERSAO_PARSER))
    return len(SINAPI_E2E)


# Quatro procedimentos REAIS da competência 11/2026, como `sigtap.ler` os leu
# de `TabelaUnificada_202611_v2611051737.zip` (DATASUS): código, nome, SA,
# SH, SP, modalidades, grupo/subgrupo/forma, financiamento e a linha de
# `tb_procedimento.txt`. A atividade educativa é a de valor zero.
SIGTAP_ARQUIVO = "TabelaUnificada_202611_v2611051737.zip"
SIGTAP_SHA = "06c074c360b0d3cdb814f19a3cdb169d9456946ba691a117982fb495505dad45"
SIGTAP_E2E = (
    ("0411010034", "OPERAÇÃO CESARIANA", "0.00", "395.68", "150.05", ["Hospitalar"],
     "Procedimentos cirúrgicos", "Cirurgia obstétrica", "Parto", 3526),
    ("0202010473", "DOSAGEM DE GLICOSE", "1.85", "0.00", "0.00",
     ["Ambulatorial", "Hospital Dia", "Hospitalar"],
     "Procedimentos com finalidade diagnóstica", "Diagnóstico em laboratório clínico",
     "Exames bioquimicos", 264),
    ("0301010072", "CONSULTA MEDICA EM ATENÇÃO ESPECIALIZADA", "10.00", "0.00", "0.00",
     ["Ambulatorial"], "Procedimentos clínicos",
     "Consultas / Atendimentos / Acompanhamentos",
     "Consultas médicas/outros profissionais de nivel superior", 1266),
    ("0101010010", "ATIVIDADE EDUCATIVA / ORIENTAÇÃO EM GRUPO NA ATENÇÃO PRIMÁRIA",
     "0.00", "0.00", "0.00", ["Ambulatorial"], "Ações de promoção e prevenção em saúde",
     "Ações coletivas/individuais em saúde", "Educação em saúde", 1),
)


def semear_sigtap(pilha: Pilha) -> int:
    """Uma versão publicada da competência 11/2026 com quatro procedimentos
    reais, e a consulta ligada (`referencia_sus_sigtap`)."""
    import psycopg

    from src.precos import sigtap
    from src.precos.pncp_indice import texto_de_busca

    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        c.execute("insert into public.config_app (chave, valor) values "
                  "('flag_referencia_sus_sigtap', 'on') "
                  "on conflict (chave) do update set valor = 'on'")
        c.execute("insert into public.precos_sigtap_versoes (competencia, sha256, estado, "
                  "vigente, arquivo, versao_arquivo, linhas, validos, versao_parser) values "
                  "('2026-11', %s, 'publicado', true, %s, '2611051737', 4, 4, %s) "
                  "on conflict do nothing", (SIGTAP_SHA, SIGTAP_ARQUIVO, sigtap.VERSAO_PARSER))
        for codigo, nome, sa, sh, sp, modalidades, grupo, subgrupo, forma, linha in SIGTAP_E2E:
            c.execute(
                "insert into public.precos_sigtap_procedimentos (registro_id, chave_linha, "
                "competencia, arquivo_sha256, vigente, codigo, nome, nome_busca, complexidade, "
                "sexo, valor_sa, valor_sh, valor_sp, financiamento, modalidades, grupo, "
                "subgrupo, forma_organizacao, linha_arquivo, arquivo, hash_linha, "
                "versao_parser) values (%s, %s, '2026-11', %s, true, %s, %s, %s, '2', 'I', "
                "%s, %s, %s, 'Média e Alta Complexidade (MAC)', %s, %s, %s, %s, %s, %s, "
                "'e2e', %s) on conflict (registro_id) do nothing",
                (f"e2e-sigtap-{codigo}", f"2026-11:{codigo}", SIGTAP_SHA, codigo, nome,
                 texto_de_busca(nome), sa, sh, sp, modalidades, grupo, subgrupo, forma,
                 linha, SIGTAP_ARQUIVO, sigtap.VERSAO_PARSER))
    return len(SIGTAP_E2E)


# Cinco referências REAIS do Pará, julho/2026, como `sicro.ler` as leu do
# `pa-07-2026.7z` do DNIT (sha256 3a545a7d…2592de5): tipo, regime, código,
# descrição, unidade, custo, improdutivo, origem do preço, planilha e linha.
SICRO_URL = ("https://www.gov.br/dnit/pt-br/assuntos/planejamento-e-pesquisa/custos-referenciais/"
             "sistemas-de-custos/sicro/relatorios/relatorios-sicro/norte/para/2026/julho/"
             "pa-07-2026.7z")
SICRO_SHA = "3a545a7d0a71d20dc5c72cb02bd9d921639922b18af2b1ae6b2a71cab2592de5"
SICRO_E2E = (
    ("composicao", "sem_desoneracao", "1106050",
     "Lançamento livre de concreto usinado por meio de caminhão betoneira - confecção em "
     "central dosadora de 30 m³/h", "m³", "65.12", None, None, "Composições de Custos", 1693),
    ("material", "nao_se_aplica", "M0004", "Aço CA 50", "kg", "6.5605", None, "PCT",
     "Materiais", 3),
    ("mao_de_obra", "sem_desoneracao", "P9801", "Ajudante", "h", "24.8197", None, "SDP",
     "Mão de Obra", 2),
    ("mao_de_obra", "com_desoneracao", "P9801", "Ajudante", "h", "23.6691", None, "SDP",
     "Mão de Obra - com desoneração", 2),
    ("equipamento", "sem_desoneracao", "E9009", "Embarcação rebocadora - 268 kW", "h",
     "489.8398", "149.9339", "PRE", "Equipamentos", 10),
)


def semear_sicro(pilha: Pilha) -> int:
    """Uma versão publicada do Pará, julho/2026, com cinco referências reais,
    e a consulta ligada (`referencia_custos_sicro`)."""
    import psycopg

    from src.precos import sicro
    from src.precos.pncp_indice import texto_de_busca

    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        c.execute("insert into public.config_app (chave, valor) values "
                  "('flag_referencia_custos_sicro', 'on') "
                  "on conflict (chave) do update set valor = 'on'")
        c.execute("insert into public.precos_sicro_versoes (competencia, uf, sha256, estado, "
                  "vigente, arquivo, url, linhas, validas, versao_parser) values "
                  "('2026-07', 'PA', %s, 'publicado', true, 'pa-07-2026.7z', %s, 5, 5, %s) "
                  "on conflict do nothing", (SICRO_SHA, SICRO_URL, sicro.VERSAO_PARSER))
        for tipo, regime, codigo, descricao, unidade, valor, ocioso, origem, rel, linha in SICRO_E2E:
            chave = sicro.chave_da_linha("2026-07", "PA", tipo, regime, codigo)
            c.execute(
                "insert into public.precos_sicro_registros (registro_id, chave_linha, "
                "competencia, uf, arquivo_sha256, vigente, tipo, regime, codigo, descricao, "
                "descricao_busca, unidade, valor, valor_improdutivo, origem_preco, planilha, "
                "linha_planilha, url_arquivo, arquivo, hash_linha, versao_parser) values "
                "(%s, %s, '2026-07', 'PA', %s, true, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s, 'pa-07-2026.7z', 'e2e', %s) on conflict (registro_id) do nothing",
                (f"e2e-sicro-{regime}-{codigo}", chave, SICRO_SHA, tipo, regime, codigo,
                 descricao, texto_de_busca(f"{codigo} {descricao}"), unidade, valor, ocioso,
                 origem, f"PA 07-2026 Relatório Sintético de {rel}.xlsx", linha, SICRO_URL,
                 sicro.VERSAO_PARSER))
    return len(SICRO_E2E)


CMED_URL = ("https://www.gov.br/anvisa/pt-br/assuntos/medicamentos/cmed/precos/arquivos/"
            "lista_pmvg_20261109_111901662.xlsx/@@download/file")
CMED_SHA = "5a18ae40416fd00cb98299cfcf3fb1a174a23b12ac763a01c442e987b9478dae"


def semear_cmed(pilha: Pilha) -> int:
    """A lista PMVG de 09/11/2026 vigente, com as onze apresentações REAIS da
    amostra das provas (`tests/fixtures/fontes_precos/cmed_2026_11_09`), lidas
    pelo próprio `cmed.ler`, e a consulta ligada (`referencia_teto_cmed`)."""
    import psycopg
    from psycopg.types.json import Jsonb

    from src.precos import cmed

    raiz = Path(__file__).resolve().parents[3]
    amostra = (raiz / "tests" / "fixtures" / "fontes_precos" / "cmed_2026_11_09"
               / "lista_pmvg_20261109_111901662.xlsx")
    leitura = cmed.Leitura()
    linhas = [cmed.linha_do_indice(b, publicada_em=leitura.publicada_em or
                                   "2026-11-09T17:30:00-03:00", sha256=CMED_SHA,
                                   url=CMED_URL, arquivo=amostra.name)
              for b in list(cmed.ler(amostra, leitura=leitura))]
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        c.execute("insert into public.config_app (chave, valor) values "
                  "('flag_referencia_teto_cmed', 'on') "
                  "on conflict (chave) do update set valor = 'on'")
        c.execute("insert into public.precos_cmed_versoes (sha256, estado, vigente, "
                  "publicada_em, arquivo, url, linhas, validas, versao_parser) values "
                  "(%s, 'publicado', true, %s, %s, %s, %s, %s, %s) on conflict do nothing",
                  (CMED_SHA, leitura.publicada_em, amostra.name, CMED_URL, len(linhas),
                   len(linhas), cmed.VERSAO_PARSER))
        for l in linhas:
            colunas = [k for k in l if k != "vigente"]
            valores = [Jsonb(l[k]) if k in ("pf", "pmvg") else l[k] for k in colunas]
            c.execute(f"insert into public.precos_cmed_registros ({', '.join(colunas)}, "
                      f"vigente) values ({', '.join(['%s'] * len(colunas))}, true) "
                      "on conflict (registro_id) do nothing", valores)
    return len(linhas)


def gravar_planilha_cotacao_e2e(pasta: Path) -> Path:
    """A planilha da cotação automática de ponta a ponta: dois itens que o
    índice da pilha cobre (um pelo nome, outro por equivalente)."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Código", "Descrição", "Unidade", "Quantidade"])
    ws.append(["", "GASOLINA COMUM", "LITRO", 1000])
    ws.append(["", "PAPEL SULFITE A4 75 G/M2 500 FOLHAS", "RESMA", 50])
    caminho = pasta / "cotacao-automatica-e2e.xlsx"
    wb.save(caminho)
    return caminho


def gravar_demandas_e2e(pasta: Path) -> list[str]:
    """Dois Documentos de Formalização de Demanda em PDF de texto (M4): o
    mesmo envelope pedido por duas secretarias, para a soma aparecer."""
    import pymupdf

    quadros = {
        "dfd-semec.pdf": ("20260101001", "Secretaria de Educação",
                          "370614 ENVELOPE AMARELO 260MMX360MM 50,0000 UNIDADE\n"
                          "133975 PAPEL VERGE CORES VARIADAS 30,0000 PACOTE\n"),
        "dfd-semsa.pdf": ("20260101002", "Secretaria de Saúde",
                          "370614 ENVELOPE AMARELO 260MMX360MM 20,0000 UNIDADE\n"),
    }
    caminhos = []
    for nome, (numero, orgao, linhas) in quadros.items():
        texto = (f"DOCUMENTO DE FORMALIZAÇÃO DE DEMANDA Nº {numero}\nÓRGÃO :\n05  {orgao}\n"
                 f"Código Quant Unidade Descrição\n{linhas}")
        doc = pymupdf.open()
        doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 560, 780), texto, fontsize=9)
        caminho = pasta / nome
        doc.save(caminho)
        doc.close()
        caminhos.append(str(caminho))
    return caminhos


def semear_editor(pilha: Pilha, dono: str = "editor_a") -> dict:
    """Canário do editor de documentos para o tenant de `dono` e um processo
    dele com DFD só no GovDocs (legado) e ETP já com cabeça nativa.

    A cabeça nativa entra direto no banco (a pilha é superusuário): o E2E não
    tem o runtime aprovado do WordCraft nem a credencial documental, e o que
    ele prova é a trava de ativação, o modo de trabalho e a falha fechada."""
    import hashlib

    import psycopg
    from psycopg.types.json import Jsonb

    conta = pilha.contas[dono]
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        c.execute("insert into public.tenant_modulos (tenant_id, modulo, habilitado) values "
                  "(%s, 'wordcraft_editor', true) on conflict (tenant_id, modulo) do update "
                  "set habilitado = true", (conta.tenant_id,))
        processo = str(c.execute(
            "insert into public.processos (tenant_id, secretaria_id, auth_user_id, orgao, objeto, "
            "etapa, dados, documentos, aprovados) values (%s,%s,%s,'Prefeitura','Editor E2E',2,%s,%s,"
            "'{}') returning id",
            (conta.tenant_id, conta.secretaria_id, conta.auth_user_id, Jsonb({"objeto": "Editor E2E"}),
             Jsonb({"dfd": "## DFD\n\nTexto sintético."}))).fetchone()[0])
        etp = str(uuid.uuid5(uuid.NAMESPACE_URL, f"govconnect-document:{processo}:etp"))
        c.execute("insert into public.documentos_editor (id, processo_id, tenant_id, tipo, revision, "
                  "content_hash, status, created_by) values (%s,%s,%s,'etp',1,%s,'rascunho',%s)",
                  (etp, processo, conta.tenant_id, hashlib.sha256(b"etp-sintetico").hexdigest(),
                   conta.auth_user_id))
    return {"processo": processo, "etp": etp,
            "dfd": str(uuid.uuid5(uuid.NAMESPACE_URL, f"govconnect-document:{processo}:dfd"))}


def semear_elaboracao(pilha: Pilha, dono: str = "elaborador_a") -> dict:
    """Dois processos com o Formulário Matriz completo e nenhum documento. O
    objeto do segundo faz o motor falso recusar a primeira chamada."""
    import psycopg
    from psycopg.types.json import Jsonb

    conta = pilha.contas[dono]

    def inserir(c, objeto: str) -> str:
        dados = {"orgao": "Secretaria de Administração", "objeto": objeto,
                 "justificativa": "Reposição do estoque das unidades administrativas.",
                 "modelo_execucao": "Compra direta com entrega única",
                 "itens": [{"descricao": "Papel A4", "unidade": "resma", "quantidade": 10, "valor_unitario": 30}]}
        return str(c.execute(
            "insert into public.processos (tenant_id, secretaria_id, auth_user_id, orgao, objeto, "
            "etapa, dados, documentos, aprovados) values (%s,%s,%s,%s,%s,1,%s,'{}','{}') returning id",
            (conta.tenant_id, conta.secretaria_id, conta.auth_user_id, dados["orgao"], objeto,
             Jsonb(dados))).fetchone()[0])

    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        return {"pronto": inserir(c, "Papel A4 para as unidades administrativas"),
                "falha": inserir(c, "Papel A4 FALHA-MOTOR-E2E")}


def semear_jornada(pilha: Pilha, dono: str = "jornada_7") -> dict:
    """Um processo em cada ponto da sequência documental, para a suíte da
    jornada pedir o documento SEGUINTE. A aprovação é feita no WordCraft, cujo
    runtime a pilha não tem: aqui ela já vem gravada, como o domínio grava."""
    import psycopg
    from psycopg.types.json import Jsonb

    conta = pilha.contas[dono]
    aprovados_ate: dict[str, list[str]] = {"etp": ["dfd"], "tr": ["dfd", "etp"],
                                           "edital": ["dfd", "etp", "tr"]}
    saida = {}
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        c.execute("insert into public.tenant_modulos (tenant_id, modulo, habilitado) values "
                  "(%s, 'wordcraft_editor', true) on conflict (tenant_id, modulo) do update "
                  "set habilitado = true", (conta.tenant_id,))
        for proximo, prontos in aprovados_ate.items():
            objeto = f"Papel A4 fictício, próximo documento {proximo.upper()}"
            dados = {"orgao": "Secretaria Fictícia", "objeto": objeto,
                     "justificativa": "Reposição do estoque das unidades.",
                     "modelo_execucao": "Compra direta com entrega única",
                     "itens": [{"descricao": "Papel A4", "unidade": "resma", "quantidade": 10,
                                "valor_unitario": 30}]}
            saida[proximo] = str(c.execute(
                "insert into public.processos (tenant_id, secretaria_id, auth_user_id, orgao, objeto, "
                "etapa, dados, documentos, aprovados) values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id",
                (conta.tenant_id, conta.secretaria_id, conta.auth_user_id, dados["orgao"], objeto,
                 len(prontos) + 1, Jsonb(dados),
                 Jsonb({t: f"## {t.upper()}\n\nTexto sintético." for t in prontos}),
                 prontos)).fetchone()[0])
    return saida


def semear_larguras(pilha: Pilha, dono: str = "admin_larguras", dono_b: str = "larguras_b") -> dict:
    """O pior caso para a prova de responsividade: nomes compridos, palavra
    sem espaço, valor alto e tabela extensa. Layout que só funciona com o
    texto curto da demonstração reprova aqui."""
    import psycopg
    from psycopg.types.json import Jsonb

    conta = pilha.contas[dono]
    conta_b = pilha.contas[dono_b]
    orgao = "Secretaria Municipal de Planejamento, Orçamento, Gestão e Desenvolvimento Institucional"
    objeto = ("Contratação de empresa especializada no fornecimento continuado de "
              "material-de-expediente-para-todas-as-unidades-administrativas-do-município")
    descricao = ("Papel sulfite A4 75 g/m², alcalino, pacote com 500 folhas, certificação "
                 "ambiental FSC ou equivalente, conforme especificação do item {n}")
    itens = [{"codigo": f"4512{n:02d}", "descricao": descricao.format(n=n), "unidade": "RESMA",
              "quantidade": 12500 + n, "valor_unitario": 1234567.89} for n in range(1, 41)]

    def processo(c, dona, nome_do_objeto) -> str:
        return str(c.execute(
            "insert into public.processos (tenant_id, secretaria_id, auth_user_id, orgao, objeto, "
            "etapa, dados, documentos, aprovados) values (%s,%s,%s,%s,%s,2,%s,%s,'{dfd}') returning id",
            (dona.tenant_id, dona.secretaria_id, dona.auth_user_id, orgao, nome_do_objeto,
             Jsonb({"orgao": orgao, "objeto": nome_do_objeto, "valor_estimado": 49382715600.0,
                    "justificativa": objeto, "itens": itens}),
             Jsonb({"dfd": "## DFD", "etp": "## ETP"}))).fetchone()[0])

    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        pid = processo(c, conta, objeto)
        pesquisa = str(c.execute(
            "insert into public.pesquisas_preco (tenant_id, secretaria_id, auth_user_id, nome, "
            "objeto, estado, valor_global, processo_id, idempotency_key) values (%s,%s,%s,%s,%s,"
            "'review',12345678901234.5678,%s,%s) returning id",
            (conta.tenant_id, conta.secretaria_id, conta.auth_user_id, f"Pesquisa de {objeto}",
             objeto, pid, uuid.uuid4().hex)).fetchone()[0])
        primeiro = None
        # O item 2 leva o caso do print de 383 itens: código de catálogo sem
        # espaço, que não tem onde quebrar. Aparece no navegador de itens da
        # página do item 1 (a que as provas abrem).
        sem_espaco = ("MATERIAL_DE_EXPEDIENTE_PAPEL_SULFITE_A4_75G_ALCALINO_PACOTE_500_FOLHAS_"
                      "CERTIFICACAO_AMBIENTAL_FSC_OU_EQUIVALENTE")
        for i, dado in enumerate(itens, start=1):
            descricao_do_item = sem_espaco if i == 2 else dado["descricao"]
            item = str(c.execute(
                "insert into public.pesquisa_preco_itens (pesquisa_id, tenant_id, numero, codigo, "
                "tipo_catalogo, descricao, unidade, quantidade, estado, metodo, preco_estimado, "
                "preco_total) values (%s,%s,%s,%s,'CATMAT',%s,'RESMA',%s,'review','mediana',"
                "1234567.8900,15432098.6250) returning id",
                (pesquisa, conta.tenant_id, i, dado["codigo"], descricao_do_item,
                 dado["quantidade"])).fetchone()[0])
            primeiro = primeiro or item
        for n in range(1, 7):
            c.execute(
                "insert into public.pesquisa_preco_referencias (item_id, tenant_id, fonte_id, "
                "fonte_nome, fonte_tipo, id_externo, raw_hash, descricao_original, "
                "valor_unitario_original, valor_unitario_normalizado, natureza_valor, status, bruto) "
                "values (%s,%s,'pncp','Portal Nacional de Contratações Públicas','sistema_oficial',"
                "%s,%s,%s,1234567.8900,1234567.8900,'homologado','selected',%s)",
                (primeiro, conta.tenant_id, f"ext-l{n}", f"hl{n}", descricao.format(n=n),
                 Jsonb({"numeroControlePNCP": f"12345678000190-1-{n:06d}/2025"})))
        return {"processo": pid, "pesquisa": pesquisa, "item": primeiro,
                "processo_b": processo(c, conta_b, objeto)}


def principal() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--estado", required=True, type=Path,
                        help="JSON gravado quando a pilha estiver pronta")
    args = parser.parse_args()
    if falta := faltando():
        print(f"variáveis ausentes: {', '.join(falta)}", file=sys.stderr)
        return 2
    parar = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: parar.set())
    with subir() as pilha:
        estado = {"url": pilha.url, "anon": pilha.anon, "servidor": pilha.servidor,
                  "precos": semear_precos(pilha),
                  "coleta": semear_coleta(pilha),
                  "emissao": semear_emissao(pilha, dono="admin_a", concluida=True),
                  # P04e: pesquisa própria para concluir/reabrir (não mexe na
                  # da emissão) e uma planilha XLSX real para importar.
                  "escrita": semear_emissao(pilha, dono="admin_a"),
                  "planilha": str(gravar_planilha_e2e(args.estado.parent)),
                  "aplicacao": semear_aplicacao(pilha, dono="admin_a"),
                  "externa": semear_externa(pilha),
                  "demandas": gravar_demandas_e2e(args.estado.parent),
                  "editor": semear_editor(pilha),
                  "elaboracao": semear_elaboracao(pilha),
                  "jornada": semear_jornada(pilha),
                  "larguras": semear_larguras(pilha),
                  "verificacao": semear_verificacao(pilha),
                  "indice_pncp": semear_indice_pncp(pilha),
                  "sinapi": semear_sinapi(pilha),
                  "sigtap": semear_sigtap(pilha),
                  "sicro": semear_sicro(pilha),
                  "cmed": semear_cmed(pilha),
                  "planilha_cotacao": str(gravar_planilha_cotacao_e2e(args.estado.parent)),
                  "contas": {r: {k: v for k, v in asdict(c).items() if k != "token"}
                             for r, c in pilha.contas.items()}}
        temporario = args.estado.with_suffix(".tmp")
        temporario.write_text(json.dumps(estado, ensure_ascii=False), encoding="utf-8")
        os.chmod(temporario, 0o600)
        temporario.replace(args.estado)   # aparece inteiro, nunca pela metade
        print("pilha pronta", flush=True)
        parar.wait()
    return 0


if __name__ == "__main__":
    raise SystemExit(principal())
