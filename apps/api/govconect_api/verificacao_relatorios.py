"""
Verificação externa dos relatórios de preços (ADR-013).

Duas audiências, dois roteadores:

* PÚBLICO (`/publico/v1/verificacao/{codigo}`), sem sessão — quem tem o papel
  na mão. Diz a situação, o órgão, o tipo, as datas e os hashes; cala objeto,
  valores, nome da pesquisa, responsável, motivo da revogação e o código da
  emissão que substituiu. Código malformado e inexistente têm a MESMA
  resposta, e "não consegui consultar" (503) nunca vira "não existe" (404).
* INTERNO (`/api/v1`), com sessão — histórico, trilha, revogação, liberação do
  arquivo e download do original. Tudo com o token do usuário: quem decide é
  o RLS e as funções do banco.

A API não é publicada na internet: quem chama as rotas públicas é o servidor
do site, que repassa o IP do visitante em `X-Visitante`. O limite contra
varredura de códigos é daqui: por visitante e no total.
"""

from __future__ import annotations

import ipaddress
import math
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from src.precos import verificacao

from .erros import ErroApi
from .precos import TABELA_PESQUISAS, exigir_precos_habilitado
from .relatorios import resposta_de_arquivo
from .seguranca import Identidade, exigir_identidade
from .supabase_rest import ClienteRest, RespostaRest

POR_CLIENTE = 30        # consultas por minuto, por visitante
TOTAL = 600             # e no processo inteiro
TABELA = "relatorios_emitidos"
TRILHA = "relatorio_emitido_eventos"
_SEM_CACHE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}

Situacao = Literal["valido", "substituido", "revogado"]


class VerificacaoPublica(BaseModel):
    codigo: str
    situacao: Situacao
    tipo: str
    formato: str
    numero: int
    versao: int
    emitido_em: str
    orgao: str
    sha256: str
    # Só o começo: é o que o documento imprime, e basta para comparar.
    identificador: str
    tamanho: int
    substituido_em: str | None
    revogado_em: str | None
    download: bool


class RelatorioEmitido(BaseModel):
    id: str
    codigo: str
    situacao: Situacao
    tipo: str
    formato: str
    numero: int
    versao: int
    emitido_em: str
    emitido_por: str
    nome: str
    tamanho: int
    sha256: str
    acesso_publico: bool
    substituido_em: str | None
    revogado_em: str | None
    motivo_revogacao: str | None


class HistoricoDeEmissoes(BaseModel):
    # Pode revogar e liberar: dono da pesquisa ou administrador.
    pode_gerir: bool
    itens: list[RelatorioEmitido]


class EventoDoRelatorio(BaseModel):
    quando: str
    tipo: str


class PedidoDeRevogacao(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    motivo: str = Field(min_length=5, max_length=500)


class PedidoDeAcesso(BaseModel):
    model_config = ConfigDict(extra="forbid")
    publico: bool


# ---------------------------------------------------------------------------
# Público
# ---------------------------------------------------------------------------
def _visitante(request: Request) -> str:
    try:
        ip = ipaddress.ip_address((request.headers.get("x-visitante") or "").strip())
    except ValueError:
        return "sem-ip"
    # IPv6: a rede /64 é uma casa; o endereço inteiro daria cota nova a cada um.
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def limitar_publico(request: Request) -> None:
    for limitador, chave in ((request.app.state.limitador_publico, _visitante(request)),
                             (request.app.state.limitador_publico_total, "total")):
        espera = limitador.consumir(chave)
        if espera > 0:
            raise ErroApi(429, "RATE_LIMITED", "Muitas consultas. Aguarde um instante.",
                          {"Retry-After": str(max(1, math.ceil(espera)))})


def _servidor(request: Request) -> verificacao.ServidorDeVerificacao:
    servidor = getattr(request.app.state, "servidor_de_verificacao", None)
    if servidor is None:
        raise ErroApi(503, "VERIFICATION_UNAVAILABLE", "Verificação indisponível no momento")
    return servidor


def _nao_encontrado() -> ErroApi:
    return ErroApi(404, "NOT_FOUND", "Nenhum relatório com este código")


def _indisponivel() -> ErroApi:
    return ErroApi(503, "VERIFICATION_UNAVAILABLE", "Verificação indisponível no momento")


def rotas_publicas() -> APIRouter:
    r = APIRouter(prefix="/publico/v1", tags=["publico"], dependencies=[Depends(limitar_publico)])
    respostas = {404: {"description": "Código inexistente ou malformado (mesma resposta)"},
                 429: {"description": "Consultas demais"},
                 503: {"description": "Não foi possível consultar — não significa inexistente"}}

    @r.get("/verificacao/{codigo}", response_model=VerificacaoPublica, responses=respostas)
    def consultar(codigo: str, request: Request, response: Response) -> VerificacaoPublica:
        # A disponibilidade ANTES do formato: sem serviço, nenhum código é
        # "inexistente", nem o malformado.
        servidor = _servidor(request)
        normalizado = verificacao.normalizar(codigo)
        if normalizado is None:
            raise _nao_encontrado()
        try:
            linhas = servidor.rpc("relatorio_consultar", {"p_codigo": normalizado})
        except (verificacao.VerificacaoIndisponivel, verificacao.RegistroRecusado):
            raise _indisponivel() from None
        if not linhas:
            raise _nao_encontrado()
        l = linhas[0]
        response.headers.update(_SEM_CACHE)
        return VerificacaoPublica(
            codigo=verificacao.legivel(l["codigo"]), situacao=l["estado"], tipo=l["tipo"],
            formato=l["formato"], numero=l["numero"], versao=l["versao"],
            emitido_em=l["emitido_em"], orgao=l["orgao"], sha256=l["hash_arquivo"],
            identificador=l["hash_decisorio"][:16], tamanho=l["tamanho_bytes"],
            substituido_em=l["substituido_em"], revogado_em=l["revogado_em"],
            download=bool(l["download"]))

    @r.get("/verificacao/{codigo}/arquivo",
           responses={**respostas, 200: {"description": "O arquivo original",
                                         "content": {m: {} for m in verificacao.MIME.values()}}})
    def baixar(codigo: str, request: Request) -> Response:
        servidor = _servidor(request)
        normalizado = verificacao.normalizar(codigo)
        if normalizado is None:
            raise _nao_encontrado()
        try:
            linhas = servidor.rpc("relatorio_arquivo_publico", {"p_codigo": normalizado})
            if not linhas:
                # Inexistente, revogado ou não liberado: a mesma resposta.
                raise _nao_encontrado()
            l = linhas[0]
            conteudo = servidor.ler(l["caminho"], l["hash_arquivo"])
        except (verificacao.VerificacaoIndisponivel, verificacao.RegistroRecusado):
            raise _indisponivel() from None
        # O nome original carrega o nome da pesquisa: para fora, só o código.
        return resposta_de_arquivo(conteudo, f"relatorio-{normalizado}.{l['formato']}",
                                   verificacao.MIME[l["formato"]], l["hash_arquivo"])

    return r


# ---------------------------------------------------------------------------
# Interno
# ---------------------------------------------------------------------------
_COLUNAS = ("id,codigo,estado,tipo,formato,numero,versao_pesquisa,emitido_em,emitido_por_nome,"
            "nome_arquivo,tamanho_bytes,hash_arquivo,acesso_publico,substituido_em,revogado_em,"
            "motivo_revogacao")
_ERROS = {403: {"description": "Só o dono da pesquisa ou o administrador"},
          404: {"description": "Inexistente ou fora do seu acesso"},
          503: {"description": "Banco indisponível"}}


def rotas() -> APIRouter:
    r = APIRouter(tags=["precos"], dependencies=[Depends(exigir_precos_habilitado)])

    def _rest(request: Request) -> ClienteRest:
        rest = getattr(request.app.state, "rest", None)
        if rest is None:
            raise ErroApi(503, "AUTH_UNAVAILABLE", "Autenticação indisponível neste ambiente")
        return rest

    def _ler(resposta: RespostaRest) -> list[dict]:
        if resposta.status != 200:
            raise ErroApi(503, "DATABASE_UNAVAILABLE", "Banco de dados indisponível")
        return list(resposta.dados or [])

    def _visivel(rest: ClienteRest, eu: Identidade, relatorio_id: uuid.UUID) -> dict:
        linhas = _ler(rest.requisitar(eu.token, "GET", TABELA, params={
            "select": _COLUNAS, "id": f"eq.{relatorio_id}", "tenant_id": f"eq.{eu.tenant_id}",
            "limit": "1"}))
        if not linhas:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        return linhas[0]

    def _agir(rest: ClienteRest, eu: Identidade, relatorio_id: uuid.UUID, rpc: str,
              parametros: dict) -> RelatorioEmitido:
        _visivel(rest, eu, relatorio_id)      # 404 para quem nem vê
        resposta = rest.requisitar(eu.token, "POST", f"rpc/{rpc}",
                                   corpo={"p_id": str(relatorio_id), **parametros})
        if resposta.status not in (200, 204):
            if resposta.codigo_pg == "42501":
                raise ErroApi(403, "FORBIDDEN", "Só quem criou a pesquisa (ou o administrador) "
                                                "pode fazer isto.")
            if resposta.codigo_pg == "PT409":
                raise ErroApi(409, "REPORT_REVOKED", "Este relatório já foi revogado.")
            if resposta.codigo_pg == "22023":
                raise ErroApi(422, "VALIDATION_ERROR", "Informe um motivo de 5 a 500 caracteres.")
            raise ErroApi(503, "DATABASE_UNAVAILABLE", "Banco de dados indisponível")
        return _emitido(_visivel(rest, eu, relatorio_id))

    @r.get("/precos/pesquisas/{pesquisa_id}/relatorios-emitidos",
           response_model=HistoricoDeEmissoes, responses={404: _ERROS[404], 503: _ERROS[503]})
    def listar(pesquisa_id: uuid.UUID, request: Request,
               eu: Identidade = Depends(exigir_identidade)) -> HistoricoDeEmissoes:
        rest = _rest(request)
        pesquisas = _ler(rest.requisitar(eu.token, "GET", TABELA_PESQUISAS, params={
            "select": "id,raiz_id,auth_user_id", "id": f"eq.{pesquisa_id}",
            "tenant_id": f"eq.{eu.tenant_id}", "limit": "1"}))
        if not pesquisas:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        p = pesquisas[0]
        # A cotação INTEIRA, com as revisões: é a revisão que substitui.
        resposta = rest.requisitar(eu.token, "GET", TABELA, params={
            "select": _COLUNAS, "raiz_id": f"eq.{p.get('raiz_id') or p['id']}",
            "tenant_id": f"eq.{eu.tenant_id}", "order": "numero.desc", "limit": "200"})
        # Imagem nova antes da migração: a tabela não existe, e nada foi emitido.
        linhas = [] if resposta.codigo_pg == "PGRST205" else _ler(resposta)
        return HistoricoDeEmissoes(
            pode_gerir=eu.papel == "admin" or str(p.get("auth_user_id") or "") == eu.auth_user_id,
            itens=[_emitido(l) for l in linhas])

    @r.get("/precos/relatorios-emitidos/{relatorio_id}/eventos",
           response_model=list[EventoDoRelatorio],
           responses={404: _ERROS[404], 503: _ERROS[503]})
    def eventos(relatorio_id: uuid.UUID, request: Request,
                eu: Identidade = Depends(exigir_identidade)) -> list[EventoDoRelatorio]:
        rest = _rest(request)
        _visivel(rest, eu, relatorio_id)
        return [EventoDoRelatorio(quando=e["criado_em"], tipo=e["tipo"])
                for e in _ler(rest.requisitar(eu.token, "GET", TRILHA, params={
                    "select": "criado_em,tipo", "relatorio_id": f"eq.{relatorio_id}",
                    "order": "id.desc", "limit": "200"}))]

    @r.post("/precos/relatorios-emitidos/{relatorio_id}/revogacao",
            response_model=RelatorioEmitido,
            responses={**_ERROS, 409: {"description": "Já revogado"}})
    def revogar(relatorio_id: uuid.UUID, corpo: PedidoDeRevogacao, request: Request,
                eu: Identidade = Depends(exigir_identidade)) -> RelatorioEmitido:
        return _agir(_rest(request), eu, relatorio_id, "relatorio_revogar",
                     {"p_motivo": corpo.motivo})

    @r.post("/precos/relatorios-emitidos/{relatorio_id}/acesso",
            response_model=RelatorioEmitido,
            responses={**_ERROS, 409: {"description": "Relatório revogado"}})
    def definir_acesso(relatorio_id: uuid.UUID, corpo: PedidoDeAcesso, request: Request,
                       eu: Identidade = Depends(exigir_identidade)) -> RelatorioEmitido:
        return _agir(_rest(request), eu, relatorio_id, "relatorio_definir_acesso",
                     {"p_publico": corpo.publico})

    @r.get("/precos/relatorios-emitidos/{relatorio_id}/arquivo",
           responses={404: _ERROS[404], 503: {"description": "Arquivo original indisponível"},
                      200: {"description": "O arquivo original",
                            "content": {m: {} for m in verificacao.MIME.values()}}})
    def baixar_original(relatorio_id: uuid.UUID, request: Request,
                        eu: Identidade = Depends(exigir_identidade)) -> Response:
        servidor = _servidor(request)
        # Quem autoriza é o banco, com o token do usuário; o caminho vem dele.
        # A credencial de servidor só busca os bytes desse caminho.
        resposta = _rest(request).requisitar(eu.token, "POST", "rpc/relatorio_download_interno",
                                             corpo={"p_id": str(relatorio_id)})
        if resposta.codigo_pg == "42501":
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        linhas = _ler(resposta)
        if not linhas:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        l = linhas[0]
        try:
            conteudo = servidor.ler(l["caminho"], l["hash_arquivo"])
        except verificacao.VerificacaoIndisponivel:
            raise ErroApi(503, "STORAGE_UNAVAILABLE", "Arquivo original indisponível") from None
        return resposta_de_arquivo(conteudo, l["nome_arquivo"], verificacao.MIME[l["formato"]],
                                   l["hash_arquivo"])

    return r


def _emitido(l: dict) -> RelatorioEmitido:
    return RelatorioEmitido(
        id=l["id"], codigo=verificacao.legivel(l["codigo"]), situacao=l["estado"], tipo=l["tipo"],
        formato=l["formato"], numero=l["numero"], versao=l["versao_pesquisa"],
        emitido_em=l["emitido_em"], emitido_por=l["emitido_por_nome"], nome=l["nome_arquivo"],
        tamanho=l["tamanho_bytes"], sha256=l["hash_arquivo"], acesso_publico=l["acesso_publico"],
        substituido_em=l["substituido_em"], revogado_em=l["revogado_em"],
        motivo_revogacao=l["motivo_revogacao"])
