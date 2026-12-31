"""
Cenários de fluxo (FL) do contrato do motor de preços v2, na pilha REAL.

Postgres com o schema inteiro, GoTrue, PostgREST, as rotas da API e o
worker (`processar_job`, e o Celery de verdade no FL15). Só as FONTES
externas são de ensaio: canais controlados que devolvem referências
sintéticas, falham ou arquivam a cotação no meio da resposta. Dois entes
(A e B), um dono (`a1`), um leitor da mesma secretaria (`a1_colega`), um
administrador (`admin_a`) e uma conta de outro município (`b1`).

Cada prova cria o estado nomeado no cenário, mede o que o produto fez e
grava o OBTIDO em `GOVCONECT_FL_SAIDA` (uma linha JSON por cenário, com a
camada atingida). Nada aqui conhece o resultado esperado do pacote: as
asserções são as invariantes do produto, e a conferência contra os
critérios é do verificador, fora do repositório.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

RAIZ_API = Path(__file__).resolve().parent.parent
DESCRICAO = "CANETA ESFEROGRAFICA AZUL"


# ------------------------------------------------------------------ saída
def _gravar(cenario: str, obtido: dict, camada: str, detalhe: dict | None = None) -> None:
    destino = os.getenv("GOVCONECT_FL_SAIDA")
    linha = {"id": cenario, "obtido": obtido, "camada": camada, "detalhe": detalhe or {}}
    print("FL", json.dumps(linha, ensure_ascii=False, default=str))
    if destino:
        with open(destino, "a", encoding="utf-8") as f:
            f.write(json.dumps(linha, ensure_ascii=False, default=str) + "\n")


# ------------------------------------------------------------------ fontes de ensaio
class FonteDeEnsaio:
    """Canal controlado: devolve cópias das referências, falha ou executa
    uma ação no meio da resposta (o cancelamento que chega durante a busca)."""

    def __init__(self, fonte_id: str, referencias=(), *, falha: str | None = None,
                 durante=None):
        from src.precos.modelo import Fonte

        self.fonte = Fonte(fonte_id, f"Ensaio {fonte_id}", "sistema_oficial")
        self._referencias = list(referencias)
        self._falha = falha
        self._durante = durante
        self.chamadas = 0

    def pesquisar(self, consulta):
        from src.precos.fontes import ResultadoBusca

        self.chamadas += 1
        if self._durante is not None:
            self._durante()
        resultado = ResultadoBusca(fonte=self.fonte)
        if self._falha:
            resultado.falhar(self._falha)
        resultado.referencias.extend(copy.deepcopy(self._referencias))
        return resultado

    def healthcheck(self) -> bool:
        return self._falha is None


def _referencia(fonte_id: str, ident: str, valor: str, descricao: str = DESCRICAO, *,
                fornecedor: str | None = None):
    from src.precos.modelo import Fonte, NaturezaValor, Referencia

    return Referencia(
        fonte=Fonte(fonte_id, f"Ensaio {fonte_id}", "sistema_oficial"), id_externo=ident,
        bruto={"id": ident, "valor": valor}, descricao_original=descricao,
        unidade_original="UN", quantidade_original=Decimal("100"),
        valor_unitario_original=Decimal(valor), natureza_valor=NaturezaValor.HOMOLOGADO,
        orgao=f"Órgão {ident}", uf="PA", fornecedor=fornecedor or f"Fornecedor {ident}",
        data_compra=date.today() - timedelta(days=40))


def _cinco(fonte_id="compras_gov_precos", prefixo="r"):
    return [_referencia(fonte_id, f"{prefixo}{i}", v)
            for i, v in enumerate(("2.30", "2.35", "2.40", "2.45", "2.50"))]


# ------------------------------------------------------------------ pilha
class FilaGuardada:
    def __init__(self):
        self.avisos = []

    def enfileirar(self, **aviso):
        self.avisos.append(aviso)


def _api(pilha, **extra):
    from fastapi.testclient import TestClient

    from govconect_api.artefatos import DepositoMemoria
    from govconect_api.config import carregar
    from govconect_api.main import criar_app

    config = carregar({"APP_ENV": "test", "SUPABASE_URL": pilha.url, "SUPABASE_KEY": pilha.anon,
                       "PRICE_RESEARCH_ENABLED": "1", "GOVCONECT_LIMITE_POR_MINUTO": "10000",
                       "GOVCONECT_FONTES_COLETA": "nenhuma", **extra})
    opcoes = {} if "REDIS_URL" in extra else {"fila": FilaGuardada(),
                                              "deposito": DepositoMemoria()}
    return TestClient(criar_app(config, **opcoes), raise_server_exceptions=False)


def _h(conta, **extra):
    return {"Authorization": f"Bearer {conta.token}", **extra}


def _sql(pilha, consulta, parametros=(), *, um=False):
    import psycopg

    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        cur = c.execute(consulta, parametros)
        if cur.description is None:
            return None
        return cur.fetchone() if um else cur.fetchall()


def _cotacao(pilha, rotulo="a1", *, descricao=DESCRICAO, itens=1, estado_item="pending"):
    conta = pilha.contas[rotulo]
    pid = str(_sql(pilha,
                   "insert into public.pesquisas_preco (tenant_id, secretaria_id, auth_user_id, "
                   "nome, estado, idempotency_key) values (%s,%s,%s,%s,'draft',%s) returning id",
                   (conta.tenant_id, conta.secretaria_id, conta.auth_user_id,
                    f"FL {uuid.uuid4().hex[:6]}", uuid.uuid4().hex), um=True)[0])
    ids = [str(_sql(pilha,
                    "insert into public.pesquisa_preco_itens (pesquisa_id, tenant_id, numero, "
                    "descricao, unidade, quantidade, estado) values (%s,%s,%s,%s,'UN',100,%s) "
                    "returning id", (pid, conta.tenant_id, n, descricao, estado_item), um=True)[0])
           for n in range(1, itens + 1)]
    return pid, ids


def _pedir_coleta(api, pilha, pid, rotulo="a1", **corpo):
    r = api.post(f"/api/v1/precos/pesquisas/{pid}/coleta",
                 headers=_h(pilha.contas[rotulo], **{"Idempotency-Key": f"fl-{uuid.uuid4().hex}"}),
                 json={"modo": "automatico", **corpo})
    assert r.status_code == 202, r.text
    return r.json()["id"], api.app.state.fila.avisos.pop()


def _processar(pilha, aviso, fontes):
    from govconect_api.coleta import processar_job
    from govconect_api.supabase_rest import ClienteRest

    return processar_job(rest=ClienteRest(pilha.url, pilha.anon), fontes=fontes, **aviso)


def _efeitos(pilha, pid) -> dict:
    """O que é OFICIAL numa cotação: referências e seus status, preço e
    estado da cesta, trilha de buscas e decisões, emissões. Diagnóstico
    segregado (o estado do job, o `erro` do item) não entra."""
    refs = _sql(pilha,
                "select r.item_id::text, r.fonte_id, r.id_externo, r.status, "
                "r.valor_unitario_normalizado::text from public.pesquisa_preco_referencias r "
                "join public.pesquisa_preco_itens i on i.id = r.item_id where i.pesquisa_id = %s "
                "order by 1,2,3", (pid,))
    itens = _sql(pilha,
                 "select id::text, preco_estimado::text, preco_total::text, revisao "
                 "from public.pesquisa_preco_itens where pesquisa_id = %s order by numero", (pid,))
    eventos = _sql(pilha,
                   "select tipo, count(*) from public.pesquisa_preco_eventos where pesquisa_id = %s "
                   "and tipo <> 'pesquisa_arquivada' group by tipo order by tipo", (pid,))
    emissoes = _sql(pilha, "select count(*) from public.pesquisa_preco_emissoes "
                           "where pesquisa_id = %s", (pid,), um=True)[0]
    return {"referencias": refs, "itens": itens, "eventos": eventos, "emissoes": emissoes}


def _diferencas(antes: dict, depois: dict) -> int:
    return sum(1 for k in ("referencias", "itens", "eventos", "emissoes") if antes[k] != depois[k])


def _item_da_api(api, pilha, pid, item_id, rotulo="a1") -> dict:
    corpo = api.get(f"/api/v1/precos/pesquisas/{pid}", headers=_h(pilha.contas[rotulo])).json()
    return next(i for i in corpo["itens"] if str(i["id"]) == item_id)


def _desfecho_do_job(pilha, job_id) -> str:
    from govconect_api.coleta import desfechos_do_registro

    parametros, resultado = _sql(pilha, "select parametros, resultado from public.api_jobs "
                                        "where id = %s", (job_id,), um=True)
    desfechos, _ = desfechos_do_registro(resultado, [str(i) for i in
                                                     (parametros or {}).get("item_ids") or []])
    return next(iter(desfechos.values()), "")


def _situacao_da_busca(api, pilha, pid, item_id, job_id) -> dict:
    desfechos = _sql(pilha, "select desfechos from public.pesquisa_preco_itens where id = %s",
                     (item_id,), um=True)[0] or {}
    principal = _desfecho_do_job(pilha, job_id)
    parcial = principal == "consulta_parcial" or any(d == "failure" for d in desfechos.values())
    return {"principal": principal, "desfechos_por_fonte": desfechos, "parcial": parcial,
            "apta": bool(_item_da_api(api, pilha, pid, item_id)["apta"])}


# ================================================================== FL01–FL03: busca automática
def test_fl01_fonte_essencial_em_falha(pilha):
    api = _api(pilha)
    pid, (item,) = _cotacao(pilha)
    job, aviso = _pedir_coleta(api, pilha, pid)
    estado = _processar(pilha, aviso, [FonteDeEnsaio("compras_gov_precos", _cinco()),
                                       FonteDeEnsaio("pncp", falha="HTTP 503 do PNCP")])
    s = _situacao_da_busca(api, pilha, pid, item, job)
    obtido = {"parcial": s["parcial"],
              "ausencia_conclusiva": s["principal"] == "sem_referencia_compativel" and not s["parcial"],
              "apta": s["apta"]}
    _gravar("FL01", obtido, "pilha: POST /coleta → processar_job → GET /pesquisas/{id}",
            {**s, "job": estado})
    assert estado == "succeeded"
    assert s["desfechos_por_fonte"].get("pncp") == "failure"
    assert obtido["parcial"] and not obtido["apta"]


def test_fl02_todas_as_fontes_vazias_no_recorte(pilha):
    api = _api(pilha)
    pid, (item,) = _cotacao(pilha)
    job, aviso = _pedir_coleta(api, pilha, pid)
    estado = _processar(pilha, aviso, [FonteDeEnsaio("compras_gov_precos"), FonteDeEnsaio("pncp")])
    s = _situacao_da_busca(api, pilha, pid, item, job)
    obtido = {"parcial": s["parcial"],
              "ausencia_conclusiva": s["principal"] == "sem_referencia_compativel" and not s["parcial"],
              "apta": s["apta"]}
    _gravar("FL02", obtido, "pilha: POST /coleta → processar_job → GET /pesquisas/{id}",
            {**s, "job": estado})
    assert obtido["ausencia_conclusiva"] and not obtido["parcial"] and not obtido["apta"]


def test_fl03_dois_controles_e_um_invalido(pilha):
    api = _api(pilha)
    pid, (item,) = _cotacao(pilha)
    validas = [_referencia("compras_gov_precos", "c1", "2.30"),
               _referencia("compras_gov_precos", "c2", "2.40")]
    invalida = _referencia("compras_gov_precos", "c3", "0.90",
                           "REFIL PARA CANETA ESFEROGRAFICA AZUL")
    job, aviso = _pedir_coleta(api, pilha, pid)
    _processar(pilha, aviso, [FonteDeEnsaio("compras_gov_precos", [*validas, invalida])])
    s = _situacao_da_busca(api, pilha, pid, item, job)
    na_cesta = _sql(pilha, "select id_externo from public.pesquisa_preco_referencias "
                           "where item_id = %s and status = 'selected' order by 1", (item,))
    obtido = {"n": len(na_cesta), "apta": s["apta"]}
    _gravar("FL03", obtido, "pilha: POST /coleta → processar_job → banco + GET /pesquisas/{id}",
            {**s, "na_cesta": [r[0] for r in na_cesta]})
    assert ("c3",) not in na_cesta, "o refil não pode entrar na cesta da caneta"
    assert not obtido["apta"]


# ================================================================== FL06, FL19: cancelamento
def test_fl06_cancelamento_antes_da_gravacao(pilha):
    api = _api(pilha)
    pid, _ = _cotacao(pilha)
    job, aviso = _pedir_coleta(api, pilha, pid)
    antes = _efeitos(pilha, pid)

    def arquivar_pela_rota():
        r = api.post(f"/api/v1/precos/pesquisas/{pid}/arquivamento", headers=_h(pilha.contas["a1"]))
        assert r.status_code == 200, r.text

    estado = _processar(pilha, aviso, [FonteDeEnsaio("compras_gov_precos", _cinco(),
                                                     durante=arquivar_pela_rota)])
    depois = _efeitos(pilha, pid)
    erro = _sql(pilha, "select erro_codigo from public.api_jobs where id = %s", (job,), um=True)[0]
    obtido = {"efeitos_oficiais": _diferencas(antes, depois)}
    _gravar("FL06", obtido, "pilha: POST /coleta → fonte arquiva por POST /arquivamento → processar_job",
            {"job": estado, "erro_codigo": erro, "antes": antes, "depois": depois})
    assert obtido["efeitos_oficiais"] == 0
    assert (estado, erro) == ("failed", "IMMUTABLE")


def test_fl19_cotacao_cancelada_sob_evento_atrasado(pilha):
    api = _api(pilha)
    pid, _ = _cotacao(pilha)
    _job, aviso = _pedir_coleta(api, pilha, pid)
    r = api.post(f"/api/v1/precos/pesquisas/{pid}/arquivamento", headers=_h(pilha.contas["a1"]))
    assert r.status_code == 200, r.text
    antes = _efeitos(pilha, pid)
    fonte = FonteDeEnsaio("compras_gov_precos", _cinco())
    estado = _processar(pilha, copy.deepcopy(aviso), [fonte])     # o aviso chega atrasado
    reentrega = _processar(pilha, copy.deepcopy(aviso), [fonte])   # e de novo
    depois = _efeitos(pilha, pid)
    obtido = {"efeitos_oficiais": _diferencas(antes, depois), "emissoes": depois["emissoes"]}
    _gravar("FL19", obtido, "pilha: POST /arquivamento → aviso atrasado e reentregue → processar_job",
            {"job": [estado, reentrega], "fonte_chamada": fonte.chamadas})
    assert obtido == {"efeitos_oficiais": 0, "emissoes": 0}
    assert fonte.chamadas == 0, "cotação arquivada não consulta fonte"


# ================================================================== FL07: revisão humana
def test_fl07_revisao_humana_mais_recente(pilha):
    api = _api(pilha)
    pid, (item,) = _cotacao(pilha)
    _job, aviso = _pedir_coleta(api, pilha, pid)
    _processar(pilha, aviso, [FonteDeEnsaio("compras_gov_precos", _cinco())])
    ref, revisao = _sql(pilha, "select r.id::text, i.revisao from public.pesquisa_preco_referencias r "
                               "join public.pesquisa_preco_itens i on i.id = r.item_id "
                               "where r.item_id = %s and r.status = 'selected' "
                               "order by r.id_externo limit 1", (item,), um=True)
    r = api.patch(f"/api/v1/precos/pesquisas/{pid}/itens/{item}/referencias/{ref}",
                  headers=_h(pilha.contas["a1"], **{"If-Match": f'"{revisao}"'}),
                  json={"incluir": False, "motivo": "fornecedor sem habilitação"})
    assert r.status_code == 200, r.text
    humano = _efeitos(pilha, pid)["referencias"]
    _job2, aviso2 = _pedir_coleta(api, pilha, pid, item_id=item)
    _processar(pilha, aviso2, [FonteDeEnsaio("compras_gov_precos", _cinco())])
    depois = _efeitos(pilha, pid)["referencias"]
    status_da_excluida = _sql(pilha, "select status from public.pesquisa_preco_referencias "
                                     "where id = %s", (ref,), um=True)[0]
    obtido = {"sobrescreveu": status_da_excluida != "rejected" or humano != depois}
    _gravar("FL07", obtido, "pilha: PATCH da cesta (pessoa) → nova coleta automática do item",
            {"status_da_excluida": status_da_excluida})
    assert not obtido["sobrescreveu"]


# ================================================================== FL11, FL16–FL18: rotas manuais
def _item_em_revisao(pilha, rotulo="a1", *, estimada=False):
    """Item em revisão com três preços na cesta e uma candidata fora; com
    `estimada`, a candidata é a estimativa do órgão de origem que um
    resultado ZERO deixou (o valor homologado não existe)."""
    from psycopg.types.json import Jsonb

    conta = pilha.contas[rotulo]
    pid, (item,) = _cotacao(pilha, rotulo, estado_item="review")
    for n, valor in enumerate(("2.30", "2.40", "2.50"), start=1):
        _sql(pilha,
             "insert into public.pesquisa_preco_referencias (item_id, tenant_id, fonte_id, "
             "fonte_nome, fonte_tipo, id_externo, raw_hash, descricao_original, "
             "valor_unitario_original, valor_unitario_normalizado, unidade_normalizada, "
             "natureza_valor, status, bruto) values (%s,%s,'compras_gov_precos','Compras.gov',"
             "'sistema_oficial',%s,%s,%s,%s,%s,'UN','homologado','selected',%s)",
             (item, conta.tenant_id, f"s{n}", f"hs{n}-{item}", DESCRICAO, valor, valor,
              Jsonb({"id": f"s{n}"})))
    natureza, bruto = (("estimado_origem", {"valorUnitarioHomologado": 0,
                                            "valorUnitarioEstimado": 9.9, "temResultado": True})
                       if estimada else ("homologado", {"id": "fora"}))
    candidata = str(_sql(pilha,
                         "insert into public.pesquisa_preco_referencias (item_id, tenant_id, "
                         "fonte_id, fonte_nome, fonte_tipo, id_externo, raw_hash, "
                         "descricao_original, valor_unitario_original, valor_unitario_normalizado, "
                         "unidade_normalizada, natureza_valor, status, bruto) values (%s,%s,'pncp',"
                         "'PNCP','sistema_oficial','fora',%s,%s,9.9,9.9,'UN',%s,'candidate',%s) "
                         "returning id", (item, conta.tenant_id, f"hf-{item}", DESCRICAO, natureza,
                                          Jsonb(bruto)), um=True)[0])
    _sql(pilha, "update public.pesquisa_preco_itens set preco_estimado = 2.40, preco_total = 240, "
                "metodo = 'mediana' where id = %s", (item,))
    revisao = _sql(pilha, "select revisao from public.pesquisa_preco_itens where id = %s",
                   (item,), um=True)[0]
    return pid, item, candidata, revisao


def _patch(api, conta, pid, item, ref, *, if_match=..., incluir=True):
    cabecalho = _h(conta)
    if if_match is not ...:
        cabecalho["If-Match"] = if_match
    return api.patch(f"/api/v1/precos/pesquisas/{pid}/itens/{item}/referencias/{ref}",
                     headers=cabecalho, json={"incluir": incluir, "motivo": "ensaio FL"})


def test_fl11_referencias_fora_do_escopo_do_ente(pilha):
    api = _api(pilha)
    pid_a, item_a, ref_a, rev_a = _item_em_revisao(pilha, "a1")
    pid_b, item_b, ref_b, rev_b = _item_em_revisao(pilha, "b1")
    antes = (_efeitos(pilha, pid_a), _efeitos(pilha, pid_b))
    # o município B mira a referência de A, com a revisão verdadeira
    de_fora = _patch(api, pilha.contas["b1"], pid_a, item_a, ref_a, if_match=f'"{rev_a}"')
    # o dono de A mira a referência de B pelo próprio item
    cruzada = _patch(api, pilha.contas["a1"], pid_a, item_a, ref_b, if_match=f'"{rev_a}"')
    leitura = api.get(f"/api/v1/precos/pesquisas/{pid_a}/itens/{item_a}/referencias",
                      headers=_h(pilha.contas["b1"]))
    depois = (_efeitos(pilha, pid_a), _efeitos(pilha, pid_b))
    efeitos = _diferencas(antes[0], depois[0]) + _diferencas(antes[1], depois[1])
    obtido = {"http": de_fora.status_code, "efeitos_oficiais": efeitos}
    _gravar("FL11", obtido, "pilha: PATCH /referencias/{id} com o token de outro ente (RLS)",
            {"cruzada": cruzada.status_code, "leitura_de_b": leitura.status_code})
    assert de_fora.status_code == 404 and leitura.status_code == 404
    assert cruzada.status_code == 404
    assert efeitos == 0


def test_fl16_inclusao_manual_de_estimado_com_resultado_zero(pilha):
    api = _api(pilha)
    pid, item, estimada, revisao = _item_em_revisao(pilha, estimada=True)
    antes = _efeitos(pilha, pid)
    r = _patch(api, pilha.contas["a1"], pid, item, estimada, if_match=f'"{revisao}"')
    depois = _efeitos(pilha, pid)
    obtido = {"http": r.status_code, "efeitos_oficiais": _diferencas(antes, depois)}
    _gravar("FL16", obtido, "pilha: PATCH /referencias/{id} incluir=true (estimado_origem)",
            {"resposta": r.json() if r.headers.get("content-type", "").startswith("application/json")
             else r.text[:300]})
    assert r.status_code == 422 and obtido["efeitos_oficiais"] == 0


def test_fl17_if_match_obsoleto(pilha):
    api = _api(pilha)
    pid, item, candidata, revisao = _item_em_revisao(pilha)
    # outra pessoa (o administrador) muda a cesta antes: a revisão lida fica velha
    tirada = _sql(pilha, "select id::text from public.pesquisa_preco_referencias where item_id = %s "
                         "and status = 'selected' order by id_externo limit 1", (item,), um=True)[0]
    primeira = _patch(api, pilha.contas["admin_a"], pid, item, tirada, if_match=f'"{revisao}"',
                      incluir=False)
    assert primeira.status_code == 200, primeira.text
    assert primeira.json()["revisao"] > revisao
    antes = _efeitos(pilha, pid)
    r = _patch(api, pilha.contas["a1"], pid, item, candidata, if_match=f'"{revisao}"')
    obtido = {"http": r.status_code, "efeitos_oficiais": _diferencas(antes, _efeitos(pilha, pid))}
    _gravar("FL17", obtido, "pilha: PATCH /referencias/{id} com If-Match da revisão lida antes "
                            "da mudança do administrador")
    assert r.status_code == 409 and obtido["efeitos_oficiais"] == 0


def test_fl18_sem_if_match(pilha):
    api = _api(pilha)
    pid, item, candidata, _revisao = _item_em_revisao(pilha)
    antes = _efeitos(pilha, pid)
    r = _patch(api, pilha.contas["a1"], pid, item, candidata)
    obtido = {"http": r.status_code, "efeitos_oficiais": _diferencas(antes, _efeitos(pilha, pid))}
    _gravar("FL18", obtido, "pilha: PATCH /referencias/{id} sem If-Match")
    assert r.status_code == 428 and obtido["efeitos_oficiais"] == 0


# ================================================================== FL20: dois entes, mesmo texto
def test_fl20_dois_itens_mesmo_texto_entes_diferentes(pilha):
    api = _api(pilha)
    pid_a, (item_a,) = _cotacao(pilha, "a1")
    pid_b, (item_b,) = _cotacao(pilha, "b1")
    _job_a, aviso_a = _pedir_coleta(api, pilha, pid_a, "a1")
    _job_b, aviso_b = _pedir_coleta(api, pilha, pid_b, "b1")
    b_antes = _efeitos(pilha, pid_b)
    _processar(pilha, aviso_a, [FonteDeEnsaio("compras_gov_precos", _cinco(prefixo="a"))])
    cruzados = _diferencas(b_antes, _efeitos(pilha, pid_b))       # A rodou: B intacto?
    a_antes = _efeitos(pilha, pid_a)
    _processar(pilha, aviso_b, [FonteDeEnsaio("compras_gov_precos", _cinco(prefixo="b"))])
    cruzados += _diferencas(a_antes, _efeitos(pilha, pid_a))      # B rodou: A intacto?

    vistos_por_b = api.get(f"/api/v1/precos/pesquisas/{pid_b}/itens/{item_b}/referencias",
                           headers=_h(pilha.contas["b1"])).json()
    ids_b = {str(r.get("id_externo")) for r in (vistos_por_b.get("referencias")
                                                 if isinstance(vistos_por_b, dict) else vistos_por_b)}
    acesso = [api.get(f"/api/v1/precos/pesquisas/{pid_a}", headers=_h(pilha.contas["b1"])).status_code,
              api.get(f"/api/v1/precos/pesquisas/{pid_b}", headers=_h(pilha.contas["a1"])).status_code]
    tenants = _sql(pilha, "select distinct r.tenant_id::text from public.pesquisa_preco_referencias r "
                          "where r.item_id = %s", (item_b,))
    vazou = (any(i.startswith("a") for i in ids_b) or acesso != [404, 404]
             or tenants != [(pilha.contas["b1"].tenant_id,)])
    obtido = {"vazou": vazou, "efeitos_cruzados": cruzados}
    _gravar("FL20", obtido, "pilha: dois entes, mesma descrição, coleta de cada um + leitura cruzada",
            {"ids_vistos_por_b": sorted(ids_b), "acesso_cruzado": acesso})
    assert obtido == {"vazou": False, "efeitos_cruzados": 0}


# ================================================================== FL14: queda e reentrega
class Queda(BaseException):
    """O worker morre (SIGKILL) — não é exceção que o código trate."""


def test_fl14_queda_apos_commit_e_antes_de_confirmar(pilha):
    api = _api(pilha)
    pid, itens = _cotacao(pilha, itens=2)
    job, aviso = _pedir_coleta(api, pilha, pid)
    vezes = {"n": 0}

    def cai_no_segundo_item():
        vezes["n"] += 1
        if vezes["n"] > 1:
            raise Queda()

    with pytest.raises(Queda):
        _processar(pilha, copy.deepcopy(aviso),
                   [FonteDeEnsaio("compras_gov_precos", _cinco(), durante=cai_no_segundo_item)])
    # o primeiro item foi gravado (commit) e a mensagem não foi confirmada:
    # a fila a entrega de novo
    estado = _processar(pilha, copy.deepcopy(aviso), [FonteDeEnsaio("compras_gov_precos", _cinco())])
    terceira = _processar(pilha, copy.deepcopy(aviso), [FonteDeEnsaio("compras_gov_precos", _cinco())])
    buscas = dict(_sql(pilha, "select item_id::text, count(*) from public.pesquisa_preco_eventos "
                              "where pesquisa_id = %s and tipo = 'busca_concluida' group by 1", (pid,)))
    duplicadas = _sql(pilha, "select count(*) from (select item_id, fonte_id, id_externo from "
                             "public.pesquisa_preco_referencias where item_id = any(%s::uuid[]) "
                             "group by 1,2,3 having count(*) > 1) d", (itens,), um=True)[0]
    obtido = {"efeitos_por_versao": max(buscas.get(i, 0) for i in itens)}
    _gravar("FL14", obtido, "pilha: processar_job morre após o commit do 1º item → reentrega x2",
            {"buscas_por_item": buscas, "referencias_duplicadas": duplicadas,
             "job": [estado, terceira]})
    assert estado == terceira == "succeeded"
    assert all(buscas.get(i) == 1 for i in itens) and duplicadas == 0


# ================================================================== FL15: aba fechada
def test_fl15_usuario_fecha_a_aba_com_sessao_valida(pilha):
    redis_url = os.getenv("REDIS_URL", "")
    if not redis_url:
        if os.getenv("GOVCONECT_EXIGIR_REDIS") == "1":
            pytest.fail("REDIS_URL exigida e ausente")
        pytest.skip("sem Redis (roda no job api-rls do CI)")
    pid, _ = _cotacao(pilha, "cotador_sessao", itens=2)
    ambiente = {**os.environ, "APP_ENV": "test", "SUPABASE_URL": pilha.url,
                "SUPABASE_KEY": pilha.anon, "REDIS_URL": redis_url,
                "GOVCONECT_FONTES_COLETA": "nenhuma", "PRICE_RESEARCH_ENABLED": "1",
                "PYTHONPATH": os.pathsep.join([str(RAIZ_API), str(RAIZ_API.parent.parent)])}
    worker = subprocess.Popen(
        [sys.executable, "-m", "celery", "-A", "govconect_api.fila:celery", "worker",
         "--pool=solo", "--concurrency=1", "--loglevel=WARNING", "--without-gossip",
         "--without-mingle"], cwd=RAIZ_API, env=ambiente,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        conta = pilha.contas["cotador_sessao"]
        with _api(pilha, REDIS_URL=redis_url) as aba:          # a aba aberta pede o lote...
            r = aba.post(f"/api/v1/precos/pesquisas/{pid}/coleta",
                         headers=_h(conta, **{"Idempotency-Key": f"fl15-{uuid.uuid4().hex}"}),
                         json={"modo": "automatico"})
            assert r.status_code == 202, r.text
            job_id = r.json()["id"]
        # ...e fecha: nenhuma requisição dela daqui em diante. Quem olha é o banco.
        final = None
        for _ in range(120):
            final = _sql(pilha, "select estado, feitos, total from public.api_jobs where id = %s",
                         (job_id,), um=True)
            if final[0] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.5)
        emissoes = _sql(pilha, "select count(*) from public.pesquisa_preco_emissoes "
                               "where pesquisa_id = %s", (pid,), um=True)[0]
        obtido = {"concluiu_job": final[0] == "succeeded" and final[1] == final[2],
                  "emissoes": emissoes}
        _gravar("FL15", obtido, "pilha: POST /coleta → aba fechada → Celery + Redis reais",
                {"job": final})
        assert obtido == {"concluiu_job": True, "emissoes": 0}
    finally:
        worker.terminate()
        try:
            worker.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.communicate()


def test_fl15_revogacao_interrompe_o_ato_protegido(pilha):
    """O teste separado que o contrato pede: com a conta REVOGADA antes do
    worker, o lote não grava nada em nome dela."""
    api = _api(pilha)
    pid, _ = _cotacao(pilha, "a1_alternavel")
    _job, aviso = _pedir_coleta(api, pilha, pid, "a1_alternavel")
    antes = _efeitos(pilha, pid)
    conta = pilha.contas["a1_alternavel"]
    _sql(pilha, "update public.usuarios set ativo = false where auth_user_id = %s",
         (conta.auth_user_id,))
    try:
        estado = _processar(pilha, aviso, [FonteDeEnsaio("compras_gov_precos", _cinco())])
        depois = _efeitos(pilha, pid)
    finally:
        _sql(pilha, "update public.usuarios set ativo = true where auth_user_id = %s",
             (conta.auth_user_id,))
    efeitos = _diferencas(antes, depois)
    _gravar("FL15-revogacao", {"efeitos_oficiais": efeitos, "job": estado},
            "pilha: usuarios.ativo = false antes do worker → processar_job")
    assert efeitos == 0 and estado == "failed"


# ================================================================== FL12: emissão antiga
def test_fl12_emissao_antiga_apos_recalculo_experimental(pilha):
    import pilha as modulo_pilha
    from govconect_api.relatorios import processar_relatorio
    from govconect_api.supabase_rest import ClienteRest

    api, a1 = _api(pilha), pilha.contas["a1"]
    pid = modulo_pilha.semear_emissao(pilha, concluida=True)
    from src import db

    db._config_app_inteira.clear()
    preparo = api.get(f"/api/v1/precos/pesquisas/{pid}/emissao", headers=_h(a1)).json()
    if preparo.get("requer_ciencia"):
        r = api.post(f"/api/v1/precos/pesquisas/{pid}/ciencia", headers=_h(a1),
                     json={"assinatura": preparo["assinatura"]})
        assert r.status_code == 201, r.text
    r = api.post(f"/api/v1/precos/pesquisas/{pid}/relatorios",
                 headers=_h(a1, **{"Idempotency-Key": f"fl12-{uuid.uuid4().hex}"}),
                 json={"tipo": "cotacao", "formato": "docx"})
    assert r.status_code == 202, r.text
    job_id = r.json()["id"]
    aviso = api.app.state.fila.avisos.pop()
    aviso.pop("tarefa")
    assert processar_relatorio(rest=ClienteRest(pilha.url, pilha.anon),
                               deposito=api.app.state.deposito, **aviso) == "succeeded"
    original = api.get(f"/api/v1/jobs/{job_id}/artefato", headers=_h(a1)).content
    registro = _sql(pilha, "select id::text, hash_arquivo from public.pesquisa_preco_emissoes "
                           "where pesquisa_id = %s", (pid,))
    oficial_antes = _efeitos(pilha, pid)

    # o recálculo EXPERIMENTAL: a sombra ligada roda sobre a mesma cesta
    _sql(pilha, "insert into public.config_app (chave, valor) values ('flag_precos_motor_sombra','on') "
                "on conflict (chave) do update set valor = 'on'")
    db._config_app_inteira.clear()
    try:
        from src.precos import cesta, sombra
        from src.precos import repositorio as repo
        from src.streamlit_opcional import sessao_da_requisicao

        with sessao_da_requisicao(a1.token, a1.tenant_id):
            itens = repo.listar_itens(pid)
            refs = [cesta.referencia_da_linha(l) for i in itens
                    for l in repo.listar_referencias(str(i["id"]))]
            diagnostico = sombra.diagnosticar([r for r in refs if r is not None],
                                              quantidade_item=itens[0].get("quantidade"))
    finally:
        _sql(pilha, "update public.config_app set valor = 'off' where chave = 'flag_precos_motor_sombra'")
        db._config_app_inteira.clear()

    de_novo = api.get(f"/api/v1/jobs/{job_id}/artefato", headers=_h(a1)).content
    registro_depois = _sql(pilha, "select id::text, hash_arquivo from public.pesquisa_preco_emissoes "
                                  "where pesquisa_id = %s", (pid,))
    identico = (original == de_novo and registro == registro_depois
                and registro[0][1] == hashlib.sha256(original).hexdigest()
                and _diferencas(oficial_antes, _efeitos(pilha, pid)) == 0)
    obtido = {"artefato_identico": identico}
    _gravar("FL12", obtido, "pilha: emissão DOCX → sombra ligada sobre a cesta → artefato e registro",
            {"sha256": hashlib.sha256(original).hexdigest(), "efeito_oficial_da_sombra":
             diagnostico.get("efeito_oficial")})
    assert identico
