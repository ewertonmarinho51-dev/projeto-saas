"""
Coleta de preços assíncrona (P04c): job no banco, aviso na fila, worker.

O fluxo:

1. `POST /precos/pesquisas/{id}/coleta` (Idempotency-Key) grava o job em
   `api_jobs` (0031) com o token do usuário, conta os itens a processar e
   põe um aviso na fila. Devolve **202** com o job — a requisição não
   espera fonte externa nenhuma.
2. O worker (`fila.py`) chama `processar_job`, que roda o passo
   REENTRANTE do domínio (`cotacoes.pesquisar_em_lote`, um item por vez)
   até não sobrar item. O ponto de retomada é o estado de cada item no
   banco: worker que cai no meio e recomeça não refaz o que já foi feito.
3. `GET /jobs/{id}` devolve estado e `feitos/total`, do banco.

**Por que o token do usuário viaja na fila.** As tabelas de preços (0021)
não dão escrita a mais ninguém, e o worker não tem credencial de servidor
— de propósito. O token vai no aviso com validade igual à dele (`expires`)
e fora do log (`argsrepr`); o Redis fica na rede interna (ADR-007). Quando
o token está para vencer, o job para com `SESSION_EXPIRED` e o usuário
recomeça: o que já foi coletado fica.

**Lote com sessão própria (ADR-012, 28/11/2026).** O LOTE não usa mais o
token de 1 h do pedido: a API abre uma sessão nova do Auth para a mesma
conta, e o worker a renova (`sessao_lote`, `coleta_worker`). O lote segue
com o navegador fechado e a sessão do usuário vencida, em fatias, com um
executor por job e um zelador. Sem a Admin API ou sem Redis, vale o
parágrafo acima.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Callable, Protocol

from fastapi import APIRouter, Body, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from src import db, governanca
from src.precos import compras_gov, cotacoes, pncp
from src.precos import repositorio as repo
from src.precos.execucao import JANELA_MAXIMA_DIAS, modo_da_ultima_busca, precisa_de_busca
from src.streamlit_opcional import sessao_da_requisicao

from .erros import ErroApi
from .precos import TABELA_ITENS, TABELA_PESQUISAS, exigir_precos_habilitado
from .seguranca import Identidade, exigir_identidade
from .supabase_rest import ClienteRest
from . import vigilia as vig

_log = logging.getLogger("govconect_api")

TABELA_JOBS = "api_jobs"
TABELA_EVENTOS = "pesquisa_preco_eventos"
_CHAVE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
# Margem antes do `exp`: não começar um item que o token não vai terminar.
MARGEM_DO_TOKEN_S = 90
ESTADOS_FINAIS = ("succeeded", "failed", "cancelled")


class Job(BaseModel):
    id: str
    tipo: str
    recurso_id: str
    estado: str
    feitos: int
    total: int
    progresso: int          # 0–100, derivado; total 0 é 100 se terminou
    erro_codigo: str
    criado_em: str
    iniciado_em: str | None
    concluido_em: str | None
    # O que o job produziu, para a tela (0032): no relatório, nome,
    # tamanho, SHA-256 e validade do arquivo; na falha, a mensagem do
    # domínio. Só exibição — o download não lê daqui.
    resultado: dict = {}
    # O lote tem sessão própria (ADR-012): continua com o navegador fechado
    # e com a sessão do usuário vencida. A tela usa para dizer isso.
    continua_sem_navegador: bool = False


class FiltrosDaBusca(BaseModel):
    """Os filtros da busca de UM item (o painel "Pesquisar preços" do GovDocs)."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    # Dentro da janela que a busca consulta de fato (`execucao.JANELA_MAXIMA_DIAS`).
    janela_dias: int = Field(default=JANELA_MAXIMA_DIAS, ge=30, le=JANELA_MAXIMA_DIAS)
    uf: str = Field(default="", max_length=2)


class PedidoDeColeta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    modo: str = "manual"
    # Com `item_id`, a coleta é de UM item, mesmo já pesquisado — a busca
    # de novo que o servidor pede, com termo e filtros. Sem ele, o lote.
    item_id: uuid.UUID | None = None
    termo: str = Field(default="", max_length=300)
    filtros: FiltrosDaBusca | None = None
    # Contratação similar CONHECIDA no PNCP (número de controle ou link do
    # edital): os resultados homologados dela entram como referências do
    # item, pelo mesmo pipeline (Lei 14.133, art. 23, § 1º, II). Só com
    # `item_id`. O que viaja para a fila é o endereço REMONTADO a partir dos
    # dígitos (`contratacao_canonica`), nunca o texto digitado.
    contratacao_pncp: str = Field(default="", max_length=300)


def contratacao_canonica(entrada: str) -> str | None:
    """Link público do edital montado só com CNPJ, ano e sequencial lidos da
    entrada — ou `None` se ela não é número de controle nem link do PNCP."""
    controle = pncp.controle_da_entrada(entrada)
    if controle is None:
        return None
    cnpj, ano, sequencial = controle
    return pncp.URL_CONTRATACAO.format(cnpj=cnpj, ano=ano, sequencial=sequencial)


def _fonte_da_contratacao(entrada: str):
    """Ponto único de criação (as provas trocam por um dublê sem rede)."""
    return pncp.PNCPContratacao(entrada)


def _motor_de_termos():
    """Motor de IA para sugerir termos, só com a flag `precos_ia_termos`
    ligada e motor configurado. Falha de leitura = sem IA: a busca segue
    determinística (normalização, catálogo, sinônimos validados)."""
    from src import governanca
    from src.precos import semantica

    try:
        if not db.flag_ativa(governanca.FLAG_PRECOS_IA_TERMOS):
            return None
        return semantica.motor_do_projeto(finalidade="pesquisa_precos")
    except Exception:  # noqa: BLE001 — IA é opcional de verdade
        return None


def _seletor_jev():
    """O seletor do JEV para a cotação AUTOMÁTICA (item avulso e lote), só
    com a flag `jev_price_research` ligada. Regras primeiro; o JEV só nos
    candidatos ambíguos, com teto de consultas e custo, cache por item e
    estado, prazo do gateway e, se cair, as regras locais seguem
    (`precos.seletor.propor`). O parecer vai para a trilha
    (`selecao_sugerida`). Falha de leitura da flag = sem JEV."""
    from src import governanca
    from src.precos import seletor

    try:
        if not db.flag_ativa(governanca.FLAG_JEV_PRECOS):
            return None
    except Exception:  # noqa: BLE001 — IA é opcional de verdade
        return None
    return seletor.seletor_padrao()


def _flag_lida(nome: str) -> bool:
    """Flag LIDA e ligada. Falha de leitura = desligada (nada novo liga
    por acidente)."""
    try:
        return bool(db.flag_ativa(nome))
    except Exception:  # noqa: BLE001
        return False


def job_do_banco(linha: dict) -> Job:
    feitos, total = int(linha.get("feitos") or 0), int(linha.get("total") or 0)
    estado = str(linha.get("estado") or "")
    progresso = (100 if estado == "succeeded" else 0) if total == 0 \
        else min(100, feitos * 100 // total)
    return Job(id=str(linha["id"]), tipo=str(linha.get("tipo") or ""),
               recurso_id=str(linha.get("recurso_id") or ""), estado=estado,
               feitos=feitos, total=total, progresso=progresso,
               erro_codigo=str(linha.get("erro_codigo") or ""),
               criado_em=str(linha.get("criado_em") or ""),
               iniciado_em=linha.get("iniciado_em"), concluido_em=linha.get("concluido_em"),
               resultado=_resultado_exibivel(linha.get("resultado")),
               continua_sem_navegador=(linha.get("parametros") or {}).get("sessao_propria") is True)


_CAMPOS_DO_RESULTADO = {"nome": str, "mimetype": str, "tamanho": int, "sha256": str,
                        "hash_decisorio": str, "registrado": bool, "expira_em": str,
                        "mensagem": str, "documento": str, "bloqueios": int, "avisos": int,
                        "processados": int, "pendentes": int}
# Desfecho por item no lote (`cotacoes.DESFECHOS`) e o item do recorte que
# já estava resolvido quando a vez dele chegou.
JA_RESOLVIDO = "ja_resolvido"
DESFECHOS_DO_LOTE = frozenset(cotacoes.DESFECHOS) | {JA_RESOLVIDO}


# Falha transitória (fonte fora) dentro da MESMA execução: até mais duas
# tentativas por item, com espera crescente. Passou disso, o desfecho fica
# "falha técnica" e a próxima cotação automática volta a ele sozinha.
TENTATIVAS_POR_ITEM = 3
ESPERA_ENTRE_TENTATIVAS_S = (5, 20)
# Rodadas no fim do lote para itens que chegaram com ele rodando.
RODADAS_EXTRAS = 2


# O progresso de CADA item mora no job em forma COMPACTA (28/11/2026): um
# caractere por item, na ordem do recorte (`parametros.item_ids`). A coluna
# `resultado` aceita no máximo 4 KB (`api_jobs_resultado_objeto`); o mapa
# {uuid: desfecho} passava disso por volta do 33º item, o banco recusava a
# gravação e o lote parava. Foi a causa das quedas com 22–34 itens em
# produção (27 e 28/11/2026), antes atribuídas ao token.
_CODIGO = {"pronto_para_revisao": "P", "revisar_similaridade": "S", "revisar_cv": "C",
           "revisar_atipico": "A", "definir_embalagem": "E",
           "amostra_insuficiente": "I",
           "sem_referencia_compativel": "N", "consulta_parcial": "Q", "falha_tecnica": "F",
           JA_RESOLVIDO: "R"}
_DESFECHO = {v: k for k, v in _CODIGO.items()}
DESFECHOS_DO_LOTE_ORDEM = tuple(_CODIGO)
_SEM_DESFECHO = "."


def registro_do_lote(desfechos: dict[str, str],
                     tentativas: dict[str, int] | None = None,
                     ordem: list[str] | None = None,
                     adiados: set[str] | None = None) -> dict:
    """O que o job do lote grava: o desfecho de CADA item (ponto de
    retomada), as tentativas e o resumo que conta cada item uma vez —
    compacto, na `ordem` do recorte, para caber nos 4 KB da coluna. Em
    minúscula, o item que ainda volta na rodada de recuperação (`adiados`)."""
    tentativas = tentativas or {}
    adiados = adiados or set()

    def codigo(item: str) -> str:
        letra = _CODIGO.get(desfechos.get(item, ""), _SEM_DESFECHO)
        return letra.lower() if item in adiados else letra

    resumo: dict[str, int] = {}
    for motivo in desfechos.values():
        resumo[motivo] = resumo.get(motivo, 0) + 1
    ordem = list(ordem or [])
    vistos = set(ordem)
    ordem += [i for i in desfechos if i not in vistos]
    return {"progresso": "".join(codigo(i) for i in ordem),
            "tentativas_por_item": "".join(str(min(9, int(tentativas.get(i, 0))))
                                           for i in ordem),
            "resumo": resumo,
            "processados": len(desfechos),
            "pendentes": sum(1 for m in desfechos.values() if m in cotacoes.PENDENTES)}


def desfechos_do_registro(resultado, ordem: list[str]) -> tuple[dict[str, str], dict[str, int]]:
    """(desfechos, tentativas) gravados no job — o formato compacto ou o
    mapa antigo (job gravado antes de 28/11/2026)."""
    if not isinstance(resultado, dict):
        return {}, {}
    progresso = resultado.get("progresso")
    if isinstance(progresso, str):
        cont = resultado.get("tentativas_por_item")
        cont = cont if isinstance(cont, str) else ""
        desfechos, tentativas = {}, {}
        for posicao, item in enumerate(ordem):
            codigo = (progresso[posicao].upper() if posicao < len(progresso)
                      else _SEM_DESFECHO)
            if codigo in _DESFECHO:
                desfechos[item] = _DESFECHO[codigo]
            if posicao < len(cont) and cont[posicao].isdigit() and cont[posicao] != "0":
                tentativas[item] = int(cont[posicao])
        return desfechos, tentativas
    itens = resultado.get("itens")
    desfechos = ({str(k): str(v) for k, v in itens.items() if str(v) in DESFECHOS_DO_LOTE}
                 if isinstance(itens, dict) else {})
    gravadas = resultado.get("tentativas")
    tentativas = ({str(k): int(v) for k, v in gravadas.items()
                   if isinstance(v, int) and not isinstance(v, bool)}
                  if isinstance(gravadas, dict) else {})
    return desfechos, tentativas


def adiados_do_registro(resultado, ordem: list[str]) -> set[str]:
    """Itens cuja fonte foi cortada pelo prazo e que ainda serão refeitos."""
    progresso = resultado.get("progresso") if isinstance(resultado, dict) else None
    if not isinstance(progresso, str):
        return set()
    return {item for item, letra in zip(ordem, progresso)
            if letra.islower() and letra.upper() in _DESFECHO}


def _resultado_exibivel(bruto) -> dict:
    """Só os campos conhecidos, com o tipo esperado: o dono pode reescrever
    `resultado` pelo PostgREST, e a API não repassa o que não entende."""
    if not isinstance(bruto, dict):
        return {}
    saida = {}
    for chave, tipo in _CAMPOS_DO_RESULTADO.items():
        valor = bruto.get(chave)
        if isinstance(valor, tipo) and not (tipo is int and isinstance(valor, bool)):
            saida[chave] = valor[:500] if isinstance(valor, str) else valor
    vigilia = vig.exibivel(bruto.get("vigilia"))
    if vigilia is not None:
        saida["vigilia"] = vigilia
    pendencias = bruto.get("pendencias")
    if isinstance(pendencias, list):
        saida["pendencias"] = [p[:200] for p in pendencias[:20] if isinstance(p, str)]
    resumo = bruto.get("resumo")
    if isinstance(resumo, dict):
        saida["resumo"] = {k: v for k, v in resumo.items()
                           if k in DESFECHOS_DO_LOTE and isinstance(v, int)
                           and not isinstance(v, bool) and v >= 0}
    return saida


def expiracao_do_token(token: str) -> float | None:
    """`exp` sem verificar assinatura — a API JÁ verificou ao aceitar o
    pedido; aqui só se decide quando parar antes de o token vencer."""
    try:
        carga = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(carga + "=" * (-len(carga) % 4)))["exp"])
    except Exception:  # noqa: BLE001
        return None


class Fila(Protocol):
    def enfileirar(self, *, job_id: str, token: str, tenant_id: str,
                   auth_user_id: str, secretaria_id: str | None,
                   usuario_id: str = "", tarefa: str = "coleta",
                   validade_s: int | None = None) -> None: ...


# ---------------------------------------------------------------------------
# Worker: o que roda fora da requisição
# ---------------------------------------------------------------------------
class ErroTransitorio(Exception):
    """Banco/rede: vale tentar de novo (o worker decide quantas vezes)."""


class ErroGravacaoDoJob(Exception):
    """O banco recusou o conteúdo gravado no job (400/422): não é
    transitório, e tentar de novo não muda o resultado."""


def _agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def atualizar_job(rest: ClienteRest, token, job_id: str, **campos) -> None:
    """`token` é o texto do token ou a `Credencial` do job: com sessão
    própria, um 401 (token que venceu no caminho) renova e tenta UMA vez."""
    credencial = token if hasattr(token, "token") else None
    texto = credencial.token() if credencial else token

    def _patch(com: str):
        return rest.requisitar(com, "PATCH", TABELA_JOBS, params={"id": f"eq.{job_id}"},
                               corpo=campos)

    renovavel = credencial is not None and credencial.propria
    try:
        r = _patch(texto)
    except ErroApi as exc:
        if not (exc.status == 401 and renovavel):
            raise
        r = _patch(credencial.token(forcar=True))
    if r.status == 401 and renovavel:
        r = _patch(credencial.token(forcar=True))
    if r.status in (400, 422):
        # o banco recusou o CONTEÚDO (restrição da tabela): repetir não muda
        # nada — era assim que o lote girava em falso (28/11/2026)
        raise ErroGravacaoDoJob(f"job recusado pelo banco ({r.status})")
    if r.status not in (200, 204):
        raise ErroTransitorio(f"job não atualizado ({r.status})")


# Estado devolvido quando a FATIA do worker acabou e o lote continua num
# aviso novo da fila (o job segue `running`). Não é estado gravado.
CONTINUAR = "continuar"
# Fatia de uma execução do worker: abaixo do `task_soft_time_limit` (59 min)
# do Celery, com folga para o passo em curso terminar. Antes, um lote longo
# era morto pelo limite de 1 h no meio e ficava "running" sem ninguém.
FATIA_S = 45 * 60
# O worker faz uma tarefa por vez: com outro pedido na fila (um relatório,
# outra cotação), o lote cede a vez depois deste tempo e volta em seguida.
# Em 26/12/2026 um relatório de 6 itens esperou atrás de um lote de 383.
CEDER_APOS_S = 60


def processar_job(*, job_id: str, token: str, tenant_id: str, auth_user_id: str,
                  secretaria_id: str | None, rest: ClienteRest,
                  fontes: list | None = None,
                  agora: Callable[[], float] = time.time,
                  dormir: Callable[[float], None] = time.sleep,
                  credencial=None, paralelo: int = 1,
                  fatia_s: float | None = None,
                  ha_espera: Callable[[], bool] | None = None,
                  vigia: vig.Vigia | None = None) -> str:
    """Executa (ou retoma) um job. Devolve o estado final gravado — ou
    `CONTINUAR`, quando a fatia acabou (ou `ha_espera`: outro pedido
    aguarda o worker) e o lote segue em outro aviso.

    `credencial` (`sessao_lote.Credencial`): com sessão própria do lote, o
    token renova sozinho e o lote não depende do navegador nem da sessão
    do usuário. Sem ela, o token fixo do pedido e a parada antes de vencer.
    `paralelo`: itens processados ao mesmo tempo em cada passo do lote.
    `vigia` (`vigilia.Vigia`, só com sessão própria): abre a vigília no fim
    do lote automático e conduz cada conferência dela."""
    from src.streamlit_opcional import trocar_token

    if credencial is None:
        from .sessao_lote import Credencial

        credencial = Credencial(job_id, token)
    propria = credencial.propria
    inicio_da_fatia = agora()
    r = rest.requisitar(credencial.token(), "GET", TABELA_JOBS, params={
        "select": ("id,estado,recurso_id,parametros,tentativas,total,resultado,iniciado_em,"
                   "tenant_id,auth_user_id,criado_em"),
        "id": f"eq.{job_id}"})
    if r.status != 200 or not r.dados:
        # Token vencido no caminho ou job invisível: nada a fazer, e nada
        # a gravar (sem token válido não há como escrever).
        _log.warning("job_inacessivel job=%s status=%s", job_id, r.status)
        return "failed"
    job = r.dados[0]
    # Vigília: decide o registro do COFRE, não a linha do job (que o dono
    # edita pelo PostgREST). Com registro, o aviso é de uma conferência.
    registro = vigia.registro() if vigia is not None and propria else None
    if registro is not None:
        return _vigiar(job=job, registro=registro, vigia=vigia, rest=rest,
                       credencial=credencial, tenant_id=tenant_id,
                       auth_user_id=auth_user_id, secretaria_id=secretaria_id,
                       fontes=fontes, agora=agora, fatia_s=fatia_s,
                       inicio_da_fatia=inicio_da_fatia, ha_espera=ha_espera,
                       paralelo=paralelo)
    if job["estado"] in ESTADOS_FINAIS:
        return job["estado"]      # aviso repetido pela fila: já resolvido
    # Conta revogada depois do pedido: o RLS confere o token, não o cadastro
    # (`verificador` faz isso na API). O lote não grava nada em nome dela —
    # conferido a cada aviso, ou seja, a cada fatia (contrato FL15).
    conta = rest.requisitar(credencial.token(), "GET", "usuarios", params={
        "select": "id,ativo,secretaria_id", "auth_user_id": f"eq.{auth_user_id}", "limit": "1"})
    if conta.status != 200 or not conta.dados or conta.dados[0].get("ativo") is not True:
        atualizar_job(rest, credencial, job_id, estado="failed", erro_codigo="ACCOUNT_REVOKED",
                      concluido_em=_agora_iso(),
                      resultado={"mensagem": "conta desativada: o lote parou sem gravar"})
        return "failed"

    pesquisa_id = str(job["recurso_id"])
    parametros = job.get("parametros") or {}
    modo = parametros.get("modo", "manual")
    total = int(job.get("total") or 0)
    atualizar_job(rest, credencial, job_id, estado="running",
                  iniciado_em=job.get("iniciado_em") or _agora_iso(),
                  tentativas=int(job.get("tentativas") or 0) + 1)

    # Quem pediu, para o registro de consumo de IA (`geracoes`, 0069).
    vinculo = conta.dados[0]
    usuario = {"id": vinculo.get("id"), "auth_user_id": auth_user_id,
               "secretaria_id": vinculo.get("secretaria_id"), "nome": ""}
    ctx = cotacoes.Contexto(auth_user_id=auth_user_id, secretaria_id=secretaria_id)
    tentados: set[str] = set()
    desfechos: dict[str, str] = {}
    tentativas: dict[str, int] = {}
    opcoes = {} if fontes is None else {"fontes": fontes}
    passo_extra = {"paralelo": paralelo} if paralelo > 1 else {}
    marca_do_prazo = None
    nova_vigilia = None
    try:
        with sessao_da_requisicao(credencial.token(), tenant_id, usuario):
            cotacoes._exigir_editavel(repo.obter_pesquisa(pesquisa_id))  # noqa: SLF001
            # A mesma estratégia de expansão no item avulso e no lote; a IA
            # só entra com a flag e motor disponível (`_motor_de_termos`).
            motor = _motor_de_termos()
            if motor is not None:
                from src.precos import expansao

                opcoes["motor_semantico"] = motor
                # um orçamento de IA para a execução inteira do job
                opcoes["orcamento_ia"] = expansao.Orcamento(expansao.ORCAMENTO_IA_POR_LOTE)
            # O JEV no fluxo web (13/11/2026): antes só o Streamlit o passava.
            # Só a cotação AUTOMÁTICA o usa (`cotacoes.pesquisar_item`); a
            # busca manual segue do servidor.
            jev = _seletor_jev()
            if jev is not None:
                opcoes["seletor"] = jev
            if parametros.get("item_id"):
                # UM item, a pedido. O MODO decide a ampliação: a busca
                # manual ("Pesquisar preços") é do servidor — descrição e o
                # termo dele, nada além; a automática gera as variantes
                # sozinha (`expansao.Plano`).
                filtros = dict(parametros.get("filtros") or {})
                filtros.pop("literal", None)
                filtros["uf"] = (filtros.get("uf") or "").upper() or None
                filtros["literal"] = modo == "manual"
                opcoes_do_item = dict(opcoes)
                contratacao = str(parametros.get("contratacao_pncp") or "")
                if contratacao:
                    # As fontes de sempre MAIS a contratação informada: a mesma
                    # compra vista nos dois portais é fundida em `busca`.
                    base = (list(fontes) if fontes is not None
                            else cotacoes._fontes_padrao())  # noqa: SLF001
                    opcoes_do_item["fontes"] = [*base, _fonte_da_contratacao(contratacao)]
                resultado = cotacoes.pesquisar_item(
                    ctx, pesquisa_id, str(parametros["item_id"]), modo=modo,
                    termo=str(parametros.get("termo") or ""), filtros=filtros,
                    **opcoes_do_item)
                atualizar_job(rest, credencial, job_id, estado="succeeded",
                              concluido_em=_agora_iso(), feitos=1,
                              resultado={"mensagem": str(resultado.mensagem)[:500]})
                return "succeeded"
            # O RECORTE da rodada é fixado na LARGADA, pelo critério do
            # domínio (`cotacoes.recorte_do_lote`: o que precisa de busca e o
            # pendente com dado novo), e gravado no job: reentrega da fila ou
            # worker que caiu não muda a rodada. O desfecho de cada item mora
            # no próprio job (`resultado.itens`) e é o ponto de retomada.
            item_ids = parametros.get("item_ids")
            if isinstance(item_ids, list):
                item_ids = [str(i) for i in item_ids]
            else:
                item_ids = cotacoes.recorte_do_lote(pesquisa_id, modo=modo, **opcoes)
                total = len(item_ids)
                atualizar_job(rest, credencial, job_id, total=total,
                              parametros={**parametros, "item_ids": item_ids})
            desfechos, tentativas = desfechos_do_registro(job.get("resultado"), item_ids)
            tentados |= set(desfechos)
            # Compras.gov com prazo por item na passada principal (flag,
            # 14/12/2026); o que ficar adiado volta no fim, sem prazo.
            adiados = adiados_do_registro(job.get("resultado"), item_ids)
            marca_do_prazo = (compras_gov.PRAZO_NO_LOTE.set(compras_gov.PRAZO_NO_LOTE_S)
                              if modo == "automatico" and _flag_lida(
                                  governanca.FLAG_COMPRAS_GOV_PRAZO_NO_LOTE) else None)

            def rodar(alvo: list[str], ja: set[str]) -> str | None:
                while True:
                    if not propria:
                        expira = credencial.expira
                        if expira is not None and expira - agora() < MARGEM_DO_TOKEN_S:
                            atualizar_job(rest, credencial, job_id, estado="failed",
                                          erro_codigo="SESSION_EXPIRED",
                                          concluido_em=_agora_iso(),
                                          resultado=registro_do_lote(desfechos, tentativas, item_ids))
                            return "failed"
                    else:
                        if fatia_s is not None:
                            corrido = agora() - inicio_da_fatia
                            if corrido >= fatia_s or (corrido >= CEDER_APOS_S
                                                      and ha_espera is not None and ha_espera()):
                                # a fatia acabou: o progresso está no job; outro
                                # aviso da fila continua de onde parou
                                return CONTINUAR
                        # token renovado ANTES do passo: as threads do passo
                        # leem o mesmo estado da requisição
                        trocar_token(credencial.token())
                    resultados, restantes = cotacoes.pesquisar_em_lote(
                        ctx, pesquisa_id, modo=modo, tamanho=max(1, paralelo), ja_tentados=ja,
                        item_ids=alvo, **passo_extra, **opcoes)
                    for resultado in resultados:
                        chave = str(resultado.item_id)
                        if getattr(resultado, "fontes_adiadas", None):
                            adiados.add(chave)
                        else:
                            adiados.discard(chave)
                        desfechos[chave] = resultado.desfecho
                        tentativas[chave] = tentativas.get(chave, 0) + 1
                    feitos = min(len(desfechos), total) if total else len(desfechos)
                    atualizar_job(rest, credencial, job_id, feitos=feitos,
                                  resultado=registro_do_lote(desfechos, tentativas, item_ids,
                                                             adiados))
                    if restantes == 0 or not resultados:
                        return None

            parada = rodar(item_ids, tentados)
            if parada:
                return parada
            # Falha transitória: nova tentativa NESTA execução, com espera e
            # limite por item. Item que o servidor concluiu no meio não volta.
            for espera in ESPERA_ENTRE_TENTATIVAS_S:
                falhos = [i for i in item_ids if desfechos.get(i) == "falha_tecnica"
                          and tentativas.get(i, 0) < TENTATIVAS_POR_ITEM]
                if not falhos:
                    break
                dormir(espera)
                parada = rodar(falhos, set())
                if parada:
                    return parada
            # Itens que ENTRARAM com o lote rodando (planilha importada no
            # meio: o pedido devolve o lote vivo em vez de abrir outro). A
            # mesma execução os pega no fim, sem refazer o que já fez.
            for _ in range(RODADAS_EXTRAS if modo == "automatico" else 0):
                ja = set(item_ids) | set(desfechos)
                novos = [i for i in cotacoes.recorte_do_lote(pesquisa_id, modo=modo,
                                                             excluir=ja, **opcoes)
                         if i not in ja]
                if not novos:
                    break
                item_ids = [*item_ids, *novos]
                total = len(item_ids)
                atualizar_job(rest, credencial, job_id, total=total,
                              parametros={**parametros, "item_ids": item_ids})
                parada = rodar(novos, tentados)
                if parada:
                    return parada
            # Rodada de RECUPERAÇÃO: os itens em que o Compras.gov foi
            # cortado pelo prazo, agora sem prazo. Os outros já têm o
            # resultado na tela; estes completam a cesta por último.
            if marca_do_prazo is not None:
                compras_gov.PRAZO_NO_LOTE.reset(marca_do_prazo)
                marca_do_prazo = None
                if adiados:
                    parada = rodar([i for i in item_ids if i in adiados], set())
                    if parada:
                        return parada
            # item do recorte que já não precisava de busca quando a vez dele
            # chegou (concluído pelo servidor no meio do lote): conta uma vez
            for item_id in item_ids or []:
                desfechos.setdefault(item_id, JA_RESOLVIDO)
            # Sobrou item pendente no lote automático: a vigília (flag do
            # tenant, sessão própria com tempo para ao menos uma conferência).
            if (vigia is not None and propria and modo == "automatico"
                    and _flag_lida(governanca.FLAG_VIGILIA_LOTE)):
                aguardando = vig.itens_aguardando(pesquisa_id)
                if aguardando:
                    nova_vigilia = vig.abrir(
                        job_id=job_id, pesquisa_id=pesquisa_id, tenant_id=tenant_id,
                        auth_user_id=auth_user_id, agora=agora(),
                        limite_da_sessao=credencial.limite, aguardando=len(aguardando))
    except cotacoes.CotacaoImutavel:
        atualizar_job(rest, credencial, job_id, estado="failed", erro_codigo="IMMUTABLE",
                      concluido_em=_agora_iso())
        return "failed"
    except cotacoes.ErroCotacao:
        atualizar_job(rest, credencial, job_id, estado="failed", erro_codigo="DOMAIN_RULE",
                      concluido_em=_agora_iso())
        return "failed"
    except db.ErroBanco as exc:
        raise ErroTransitorio("banco") from exc
    finally:
        # O worker é o mesmo processo: o prazo do lote não pode sobrar para a
        # próxima tarefa quando este sai no meio.
        if marca_do_prazo is not None:
            compras_gov.PRAZO_NO_LOTE.reset(marca_do_prazo)
    final = registro_do_lote(desfechos, tentativas, item_ids)
    if nova_vigilia is not None:
        final["vigilia"] = vig.espelho(nova_vigilia, vig.AGUARDANDO)
    atualizar_job(rest, credencial, job_id, estado="succeeded", concluido_em=_agora_iso(),
                  feitos=total if total else len(tentados), resultado=final)
    if nova_vigilia is not None:
        # O lote está gravado como concluído ANTES de a vigília existir: se
        # o cofre falhar aqui, o lote fica como sempre ficou (sem vigília).
        try:
            vigia.guardar(nova_vigilia)
        except Exception:  # noqa: BLE001
            _log.warning("vigilia_sem_cofre job=%s", job_id)
            _espelhar(rest, credencial, job_id, final, nova_vigilia, vig.ENCERRADA, "sem_cofre")
            return "succeeded"
        _log.info("vigilia_aberta job=%s aguardando=%s", job_id, nova_vigilia["aguardando"])
        vigia.agendar(vig.BASE_S)
    return "succeeded"


# ---------------------------------------------------------------------------
# Vigília do lote (`vigilia.py`): uma conferência por aviso
# ---------------------------------------------------------------------------
_CAMPOS_DO_LOTE = {"progresso": str, "tentativas_por_item": str, "resumo": dict,
                   "processados": int, "pendentes": int}


def _espelhar(rest, credencial, job_id: str, resultado, registro: dict, fase: str,
              fim: str | None = None) -> None:
    """O espelho da vigília no job (só exibição). Reescreve só os campos
    conhecidos do lote — a linha é do cliente — e nunca derruba a vigília."""
    base = {k: v for k, v in (resultado if isinstance(resultado, dict) else {}).items()
            if k in _CAMPOS_DO_LOTE and isinstance(v, _CAMPOS_DO_LOTE[k])
            and not isinstance(v, bool)}
    try:
        atualizar_job(rest, credencial, job_id,
                      resultado={**base, "vigilia": vig.espelho(registro, fase, fim)})
    except (ErroGravacaoDoJob, ErroTransitorio, ErroApi):
        _log.warning("vigilia_espelho_nao_gravado job=%s", job_id)


def _guardar(vigia, registro: dict) -> bool:
    """Cofre fora no meio da vigília: ela termina (sem registro não há
    autoridade para a próxima conferência)."""
    try:
        vigia.guardar(registro)
        return True
    except Exception:  # noqa: BLE001
        _log.warning("vigilia_sem_cofre job=%s", vigia.job_id)
        return False


def _lote_mais_novo(rest, credencial, tenant_id: str, pesquisa_id: str, job_id: str) -> bool:
    """Há lote da cotação criado depois deste? O pedido da pessoa ganha.
    Sem leitura, conta como sim: na dúvida, a vigília para."""
    r = rest.requisitar(credencial.token(), "GET", TABELA_JOBS, params={
        "select": "id", "tipo": "eq.coleta_precos", "recurso_id": f"eq.{pesquisa_id}",
        "tenant_id": f"eq.{tenant_id}", "parametros->>item_id": "is.null",
        "order": "criado_em.desc", "limit": "1"})
    if r.status != 200:
        return True
    return bool(r.dados) and str(r.dados[0].get("id")) != str(job_id)


def _vigiar(*, job: dict, registro: dict, vigia, rest, credencial, tenant_id: str,
            auth_user_id: str, secretaria_id, fontes, agora, fatia_s, inicio_da_fatia,
            ha_espera, paralelo: int) -> str:
    """Uma conferência da vigília. Devolve o estado do job (inalterado: a
    vigília não mexe em `estado`) e deixa no `vigia` o que o worker faz."""
    from src.streamlit_opcional import trocar_token

    from .sessao_lote import SessaoEncerrada

    job_id = vigia.job_id
    estado_do_job = str(job.get("estado") or "")

    def encerrar(motivo: str, *, espelhar: bool = True) -> str:
        vigia.apagar()
        vigia.encerrar()
        if espelhar:
            _espelhar(rest, credencial, job_id, job.get("resultado"), registro,
                      vig.ENCERRADA, motivo)
        _log.info("vigilia_encerrada job=%s motivo=%s rodadas=%s melhoraram=%s",
                  job_id, motivo, registro["rodadas"], registro["melhoraram"])
        return estado_do_job

    if not vig.confere(registro, job_id=job_id, job=job, tenant_id=tenant_id,
                       auth_user_id=auth_user_id):
        _log.warning("vigilia_divergente job=%s", job_id)
        return encerrar("divergente", espelhar=False)
    agora_ = agora()
    if agora_ < registro["proxima"] - vig.ADIANTADO_S:
        vigia.manter()      # aviso adiantado (duplicado): a cadeia certa segue
        return estado_do_job
    pesquisa_id = registro["pesquisa_id"]
    try:
        conta = rest.requisitar(credencial.token(), "GET", "usuarios", params={
            "select": "id,ativo,secretaria_id", "auth_user_id": f"eq.{auth_user_id}",
            "limit": "1"})
        if conta.status != 200 or not conta.dados or conta.dados[0].get("ativo") is not True:
            return encerrar("conta_desativada", espelhar=False)
        if agora_ >= registro["ate"]:
            return encerrar("prazo")
        if registro["rodadas"] >= vig.RODADAS_MAX:
            return encerrar("rodadas")
        vinculo = conta.dados[0]
        usuario = {"id": vinculo.get("id"), "auth_user_id": auth_user_id,
                   "secretaria_id": vinculo.get("secretaria_id"), "nome": ""}
        ctx = cotacoes.Contexto(auth_user_id=auth_user_id, secretaria_id=secretaria_id)
        opcoes: dict = {} if fontes is None else {"fontes": fontes}
        passo_extra = {"paralelo": paralelo} if paralelo > 1 else {}
        interrompida = False
        melhoraram = 0
        with sessao_da_requisicao(credencial.token(), tenant_id, usuario):
            if not _flag_lida(governanca.FLAG_VIGILIA_LOTE):
                return encerrar("desligada")
            try:
                cotacoes._exigir_editavel(repo.obter_pesquisa(pesquisa_id))  # noqa: SLF001
            except cotacoes.CotacaoImutavel:
                return encerrar("cotacao_fechada")
            if _lote_mais_novo(rest, credencial, tenant_id, pesquisa_id, job_id):
                return encerrar("lote_novo")
            motor = _motor_de_termos()
            if motor is not None:
                from src.precos import expansao

                opcoes["motor_semantico"] = motor
                opcoes["orcamento_ia"] = expansao.Orcamento(expansao.ORCAMENTO_IA_POR_LOTE)
            jev = _seletor_jev()
            if jev is not None:
                opcoes["seletor"] = jev
            # O recorte é o do domínio, a cada conferência: o que precisa de
            # busca e o pendente com preço pertinente novo no índice (sonda).
            # Item já buscado numa rodada interrompida só volta com preço
            # ainda mais novo que a busca dele.
            inicio = agora()
            alvo = cotacoes.recorte_do_lote(pesquisa_id, modo="automatico", **opcoes)
            feitos: set[str] = set()
            while alvo:
                if fatia_s is not None:
                    corrido = agora() - inicio_da_fatia
                    if corrido >= fatia_s or (corrido >= CEDER_APOS_S
                                              and ha_espera is not None and ha_espera()):
                        interrompida = True
                        break
                trocar_token(credencial.token())
                resultados, restantes = cotacoes.pesquisar_em_lote(
                    ctx, pesquisa_id, modo="automatico", tamanho=max(1, paralelo),
                    ja_tentados=feitos, item_ids=alvo, **passo_extra, **opcoes)
                melhoraram += sum(1 for x in resultados
                                  if x.desfecho == "pronto_para_revisao")
                if restantes == 0 or not resultados:
                    break
                if _lote_mais_novo(rest, credencial, tenant_id, pesquisa_id, job_id):
                    registro["melhoraram"] += melhoraram
                    return encerrar("lote_novo")
            aguardando = vig.itens_aguardando(pesquisa_id)
        duracao = agora() - inicio
    except cotacoes.ErroCotacao:
        return encerrar("regra_do_dominio")
    except db.ErroBanco as exc:
        raise ErroTransitorio("banco") from exc
    except SessaoEncerrada:
        # sem sessão não há com que gravar: o registro sai, a sessão também
        return encerrar("sem_sessao", espelhar=False)

    registro["melhoraram"] += melhoraram
    registro["aguardando"] = len(aguardando)
    agora_ = agora()
    if interrompida:
        registro["proxima"] = agora_ + vig.CONTINUAR_RODADA_S
        if not _guardar(vigia, registro):
            return encerrar("sem_cofre")
        vigia.agendar(vig.CONTINUAR_RODADA_S)
        return estado_do_job
    registro["rodadas"] += 1
    _log.info("vigilia_rodada job=%s reabertos=%s melhoraram=%s aguardando=%s duracao_s=%d",
              job_id, len(alvo), melhoraram, len(aguardando), duracao)
    if not aguardando:
        return encerrar("atendidos")
    espera = vig.proxima_espera(registro["espera_s"], melhoraram, duracao)
    if agora_ + espera >= registro["ate"]:
        return encerrar("prazo")
    registro.update(espera_s=espera, proxima=agora_ + espera)
    if not _guardar(vigia, registro):
        return encerrar("sem_cofre")
    _espelhar(rest, credencial, job_id, job.get("resultado"), registro, vig.AGUARDANDO)
    vigia.agendar(espera)
    return estado_do_job


# ---------------------------------------------------------------------------
# Lote ativo: um por cotação (26/11/2026)
#
# Produção tinha, na mesma cotação, um lote "na fila" desde 16/11 que nunca
# começou e outro rodando em 26/11 — duplo clique ou botão de novo com outra
# chave criava um job novo. O lote da cotação é UM: pedir de novo enquanto
# há um VIVO devolve o mesmo. Vivo = na fila ou rodando, com sinal de vida
# recente (o worker grava a cada item). Parado há mais tempo que isso não
# segura a cotação: o servidor pode recomeçar, e o recorte novo não refaz o
# que já foi feito.
# ---------------------------------------------------------------------------
SINAL_DE_VIDA_S = 15 * 60


def _instante(valor) -> float | None:
    try:
        return datetime.fromisoformat(str(valor).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def job_conferido(request: Request, linha: dict) -> Job:
    """O job para a tela, com a vigília conferida no cofre: o espelho diz
    "aguardando" e o cofre não tem o registro (Redis reiniciado ou perdido,
    sem persistência) = `interrompida`. É DETECÇÃO, não retomada: sem a
    sessão própria não há como conferir em nome do usuário; ele pede a
    cotação automática de novo. O log `vigilia_interrompida` é o alerta."""
    job = job_do_banco(linha)
    espelho = job.resultado.get("vigilia")
    cofre = getattr(request.app.state, "cofre_lote", None)
    if not espelho or espelho.get("fase") != vig.AGUARDANDO or cofre is None:
        return job
    try:
        existe = cofre.ler_vigilia(str(linha["id"])) is not None
    except Exception:  # noqa: BLE001 — cofre ilegível: não afirma nada
        return job
    if not existe:
        _log.warning("vigilia_interrompida job=%s", linha["id"])
        job.resultado["vigilia"] = {**espelho, "fase": vig.INTERROMPIDA, "proxima": None}
    return job


def lote_vivo(linha: dict, agora: float) -> bool:
    """O job é um LOTE (não o item avulso) ativo e com sinal de vida?"""
    if str(linha.get("estado")) not in ("queued", "running"):
        return False
    if (linha.get("parametros") or {}).get("item_id"):
        return False
    visto = _instante(linha.get("atualizado_em") or linha.get("criado_em"))
    return visto is not None and agora - visto <= SINAL_DE_VIDA_S


def lotes_da_cotacao(rest: ClienteRest, token: str, tenant_id: str,
                     pesquisa_id: str) -> list[dict]:
    """Os jobs de coleta da cotação, do mais novo ao mais velho (só lote)."""
    r = rest.requisitar(token, "GET", TABELA_JOBS, params={
        "select": "*", "tipo": "eq.coleta_precos", "recurso_id": f"eq.{pesquisa_id}",
        "tenant_id": f"eq.{tenant_id}", "parametros->>item_id": "is.null",
        "order": "criado_em.desc", "limit": "5"})
    if r.status != 200:
        return []
    return [l for l in (r.dados or []) if not (l.get("parametros") or {}).get("item_id")]


def _abrir_sessao_do_lote(request: Request, eu: Identidade) -> dict | None:
    """O par de tokens da sessão própria do lote, ou None (sem Admin do
    Auth, sem cofre, ou o Auth recusou). Nunca derruba o pedido."""
    admin = getattr(request.app.state, "admin_sessao_lote", None)
    cofre = getattr(request.app.state, "cofre_lote", None)
    config = getattr(request.app.state, "config", None)
    if admin is None or cofre is None or config is None:
        return None
    try:
        return admin.sessao_do_lote(eu.auth_user_id, config.supabase_chave_publica)
    except Exception as exc:  # noqa: BLE001 — sem sessão própria, o lote roda como antes
        _log.warning("sessao_lote_indisponivel erro=%s", type(exc).__name__)
        return None


def _descartar_sessao(request: Request, sessao: dict | None) -> None:
    if not sessao:
        return
    from .sessao_lote import AuthPublico

    config = request.app.state.config
    AuthPublico(config.supabase_url, config.supabase_chave_publica).encerrar(
        sessao["access_token"])


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------
def rotas() -> APIRouter:
    r = APIRouter(tags=["jobs"])

    def _rest(request: Request) -> ClienteRest:
        rest = getattr(request.app.state, "rest", None)
        if rest is None:
            raise ErroApi(503, "AUTH_UNAVAILABLE", "Autenticação indisponível neste ambiente")
        return rest

    @r.post("/precos/pesquisas/{pesquisa_id}/coleta", status_code=202, response_model=Job,
            dependencies=[Depends(exigir_precos_habilitado)],
            responses={200: {"model": Job, "description": "Repetição da mesma Idempotency-Key"},
                       404: {"description": "Inexistente ou fora do seu acesso"},
                       503: {"description": "Fila indisponível"}})
    def iniciar(pesquisa_id: uuid.UUID, request: Request, response: Response,
                pedido: PedidoDeColeta = Body(default_factory=PedidoDeColeta),
                idempotency_key: str = Header(..., alias="Idempotency-Key"),
                eu: Identidade = Depends(exigir_identidade)) -> Job:
        if not _CHAVE.fullmatch(idempotency_key):
            raise ErroApi(400, "INVALID_IDEMPOTENCY_KEY", "Idempotency-Key inválida")
        if pedido.modo not in cotacoes.MODOS:
            raise ErroApi(422, "VALIDATION_ERROR", "Modo de coleta desconhecido")
        rest = _rest(request)

        dono = rest.requisitar(eu.token, "GET", TABELA_PESQUISAS, params={
            "select": "id,auth_user_id,estado", "id": f"eq.{pesquisa_id}",
            "tenant_id": f"eq.{eu.tenant_id}", "limit": "1"})
        if dono.status != 200 or not dono.dados:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        if eu.papel != "admin" and str(dono.dados[0].get("auth_user_id")) != eu.auth_user_id:
            raise ErroApi(403, "FORBIDDEN", "Acesso negado")

        parametros: dict = {"modo": pedido.modo}
        contratacao = None
        if pedido.contratacao_pncp:
            contratacao = contratacao_canonica(pedido.contratacao_pncp)
            if pedido.item_id is None or contratacao is None:
                raise ErroApi(422, "PNCP_CONTRACT_INVALID",
                              "Contratação do PNCP não reconhecida: informe o número de "
                              "controle (00000000000000-1-000000/2026) ou o link do edital, "
                              "na busca de um item.")
        if pedido.item_id is not None:
            alvo = rest.requisitar(eu.token, "GET", TABELA_ITENS, params={
                "select": "id,estado", "id": f"eq.{pedido.item_id}", "pesquisa_id": f"eq.{pesquisa_id}",
                "tenant_id": f"eq.{eu.tenant_id}", "removido_em": "is.null", "limit": "1"})
            if alvo.status != 200 or not alvo.dados:
                raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
            if alvo.dados[0].get("estado") == "complete":
                raise ErroApi(409, "ITEM_COMPLETE",
                              "Item concluído: reabra o item, com o motivo, antes de pesquisar de novo.")
            parametros.update({"item_id": str(pedido.item_id), "termo": pedido.termo,
                               "filtros": (pedido.filtros or FiltrosDaBusca()).model_dump()})
            if contratacao:
                parametros["contratacao_pncp"] = contratacao
            total = 1
        else:
            # O mesmo critério do worker (`execucao.precisa_de_busca`), para a
            # barra não dizer "0 de 0" de um lote que vai trabalhar.
            itens = rest.requisitar(eu.token, "GET", TABELA_ITENS, params={
                "select": "id,estado,preco_estimado,estatisticas", "pesquisa_id": f"eq.{pesquisa_id}",
                "removido_em": "is.null", "limit": "5000"})
            ultimas: dict[str, str] = {}
            if pedido.modo == "automatico":
                buscas = rest.requisitar(eu.token, "GET", TABELA_EVENTOS, params={
                    "select": "item_id,criado_em,modo:payload->>modo", "pesquisa_id": f"eq.{pesquisa_id}",
                    "tipo": "in.(busca_concluida,busca_falhou)", "order": "criado_em.desc", "limit": "5000"})
                ultimas = modo_da_ultima_busca(buscas.dados or []) if buscas.status == 200 else {}
            # Lote vivo na mesma cotação: o mesmo job, sem fila nova.
            for existente in lotes_da_cotacao(rest, eu.token, eu.tenant_id, str(pesquisa_id)):
                if lote_vivo(existente, time.time()):
                    response.status_code = 200
                    response.headers["Coleta-Em-Andamento"] = "true"
                    return job_do_banco(existente)
            # ESTIMATIVA para a barra não dizer "0 de 0": o recorte final (que
            # inclui o pendente com dado novo) é fixado pelo worker na largada.
            total = (sum(1 for i in itens.dados or []
                         if precisa_de_busca(i, pedido.modo, ultimas.get(str(i.get("id")))))
                     if itens.status == 200 else 0)

        # Sessão própria do LOTE (ADR-012): o lote não pode depender da aba
        # aberta nem do token de 1 h do usuário. Item avulso é curto e segue
        # com o token do pedido. Sem a sessão (Admin do Auth ou cofre fora),
        # o lote roda como antes — e a tela não promete o que não há.
        sessao = None
        if pedido.item_id is None:
            sessao = _abrir_sessao_do_lote(request, eu)
            if sessao is not None:
                parametros["sessao_propria"] = True
        criado = rest.requisitar(eu.token, "POST", TABELA_JOBS, prefer="return=representation",
                                 corpo={"tenant_id": eu.tenant_id, "auth_user_id": eu.auth_user_id,
                                        "tipo": "coleta_precos", "recurso_id": str(pesquisa_id),
                                        "parametros": parametros, "total": total,
                                        "idempotency_key": idempotency_key})
        if criado.status == 409 and criado.codigo_pg == "23505":
            _descartar_sessao(request, sessao)
            existente = rest.requisitar(eu.token, "GET", TABELA_JOBS, params={
                "select": "*", "idempotency_key": f"eq.{idempotency_key}",
                "tenant_id": f"eq.{eu.tenant_id}", "limit": "1"})
            linha = (existente.dados or [None])[0] if existente.status == 200 else None
            if not linha or str(linha.get("recurso_id")) != str(pesquisa_id):
                raise ErroApi(409, "IDEMPOTENCY_KEY_REUSED",
                              "Idempotency-Key já usada com outro conteúdo")
            response.status_code = 200
            response.headers["Idempotent-Replayed"] = "true"
            return job_do_banco(linha)
        if criado.status != 201 or not criado.dados:
            _descartar_sessao(request, sessao)
            raise ErroApi(400, "BAD_REQUEST", "Não foi possível registrar a coleta")
        linha = criado.dados[0]

        fila: Fila | None = getattr(request.app.state, "fila", None)
        token_da_fila, validade = eu.token, None
        if sessao is not None:
            from .sessao_lote import DURACAO_MAXIMA_S, guardar_sessao_nova

            try:
                guardar_sessao_nova(request.app.state.cofre_lote, str(linha["id"]), sessao,
                                    secretaria_id=eu.secretaria_id)
                token_da_fila, validade = sessao["access_token"], DURACAO_MAXIMA_S
            except Exception:  # noqa: BLE001 — cofre fora: o lote roda como antes
                _log.warning("sessao_lote_sem_cofre job=%s", linha["id"])
                _descartar_sessao(request, sessao)
        try:
            if fila is None:
                raise RuntimeError("sem fila")
            # `validade_s` só com sessão própria: o aviso de antes continua
            # com os mesmos campos (o worker e as provas da pilha o repassam).
            fila.enfileirar(job_id=str(linha["id"]), token=token_da_fila, tenant_id=eu.tenant_id,
                            auth_user_id=eu.auth_user_id, secretaria_id=eu.secretaria_id,
                            **({"validade_s": validade} if validade else {}))
        except Exception:  # noqa: BLE001 — qualquer falha da fila é a mesma para o usuário
            _log.warning("fila_indisponivel job=%s", linha["id"])
            atualizar_job(rest, eu.token, str(linha["id"]), estado="failed",
                          erro_codigo="QUEUE_UNAVAILABLE", concluido_em=_agora_iso())
            raise ErroApi(503, "QUEUE_UNAVAILABLE",
                          "Coleta indisponível no momento. Tente de novo em instantes.") from None
        response.headers["Location"] = f"/api/v1/jobs/{linha['id']}"
        return job_do_banco(linha)

    @r.get("/precos/pesquisas/{pesquisa_id}/coleta/atual", response_model=Job,
           dependencies=[Depends(exigir_precos_habilitado)],
           responses={404: {"description": "Sem lote nesta cotação (ou fora do seu acesso)"}})
    def atual(pesquisa_id: uuid.UUID, request: Request,
              eu: Identidade = Depends(exigir_identidade)) -> Job:
        """O lote mais recente da cotação: quem sai e volta encontra o
        progresso (ou o resumo) sem precisar do `?job=` na URL."""
        lotes = lotes_da_cotacao(_rest(request), eu.token, eu.tenant_id, str(pesquisa_id))
        if not lotes:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        agora = time.time()
        vivo = next((l for l in lotes if lote_vivo(l, agora)), None)
        if vivo is not None:
            return job_conferido(request, vivo)
        # Lote "na fila" ou "rodando" SEM sinal de vida foi abandonado (worker
        # caiu, aviso perdido): não volta para a tela, senão o botão de
        # coletar ficaria travado num job que não anda. Vale o último que
        # terminou; o pedido novo não é segurado por ele (`lote_vivo`).
        terminado = next((l for l in lotes if str(l.get("estado")) in ESTADOS_FINAIS), None)
        if terminado is None:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        return job_conferido(request, terminado)

    @r.get("/jobs/{job_id}", response_model=Job,
           responses={404: {"description": "Inexistente ou de outra pessoa"}})
    def consultar(job_id: uuid.UUID, request: Request,
                  eu: Identidade = Depends(exigir_identidade)) -> Job:
        r_ = _rest(request).requisitar(eu.token, "GET", TABELA_JOBS, params={
            "select": "*", "id": f"eq.{job_id}", "tenant_id": f"eq.{eu.tenant_id}", "limit": "1"})
        if r_.status != 200 or not r_.dados:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        return job_conferido(request, r_.dados[0])

    return r
