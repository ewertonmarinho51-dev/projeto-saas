"""
Cotação externa: o fornecedor responde por um convite, sem conta (0068).

DOIS LADOS, dois roteadores:

* `rotas_do_fornecedor()` — SEM identidade, de propósito e nominalmente
  (`tests/test_rotas_privadas.py` guarda a lista). Só chama as duas funções
  que a 0068 abre ao `anon`, com o segredo do convite no CORPO: nunca em URL,
  que vai para log de proxy.
* `rotas()` — do servidor: cria e revoga convite, baixa o anexo e decide
  cada preço. Quem autoriza é o banco, com o token dele.

O aceite entra na cesta pelo MESMO caminho da cotação direta
(`precos.cotacao.montar` + `registrar`). A referência leva a identidade da
resposta, então repetir o aceite regrava a mesma linha, não outra.

Desligada (`flag_precos_cotacao_externa`), o banco responde "indisponível"
e estas rotas, 404.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from src import arquivo_isolado, db
from src.arquivo_seguro import ArquivoRecusado
from src.precos import cesta, cotacao, cotacoes
from src.precos import repositorio as repo
from src.precos.perfil import obter as obter_perfil
from src.streamlit_opcional import sessao_da_requisicao

from .erros import ErroApi
from .precos import TABELA_PESQUISAS, exigir_precos_habilitado, pode_alterar
from .seguranca import Identidade, exigir_identidade
from .supabase_rest import ClienteRest

FLAG = "precos_cotacao_externa"
LIMITE_DO_ANEXO = 5 * 1024 * 1024          # o mesmo da 0068
_BASE64_MAXIMO = 4 * math.ceil(LIMITE_DO_ANEXO / 3)
# Belém não tem horário de verão: a data do recibo é a do órgão.
_FUSO = timezone(timedelta(hours=-3))
_EXTENSAO = {"application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg"}

Segredo = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]
_INDISPONIVEL = "Convite inexistente, vencido ou cancelado. Fale com o órgão que o enviou."


class _Pedido(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AbrirConvite(_Pedido):
    segredo: Segredo


class ItemDoConvite(BaseModel):
    id: str
    numero: int | None = None
    descricao: str
    unidade: str
    quantidade: str | None = None


class ConviteAberto(BaseModel):
    estado: Literal["aberto", "respondido"]
    orgao: str = ""
    fornecedor: str = ""
    solicitacao: str = ""
    expira_em: str = ""
    itens: list[ItemDoConvite] = []
    protocolo: str = ""
    recebida_em: str = ""


class PrecoCotado(_Pedido):
    item_id: uuid.UUID
    valor_unitario: Decimal = Field(gt=0, lt=1_000_000_000, max_digits=13, decimal_places=4)
    unidade: str = Field(min_length=1, max_length=40)
    valida_ate: date
    marca: str = Field(default="", max_length=120)
    observacao: str = Field(default="", max_length=1000)


class Resposta(_Pedido):
    segredo: Segredo
    chave: uuid.UUID
    cnpj: str = Field(min_length=14, max_length=20)
    respondente: str = Field(min_length=3, max_length=200)
    itens: list[PrecoCotado] = Field(min_length=1, max_length=300)
    anexo_nome: str = Field(default="", max_length=120)
    anexo_base64: str = Field(default="", max_length=_BASE64_MAXIMO)


class Recibo(BaseModel):
    estado: Literal["recebido", "respondido"]
    protocolo: str
    recebida_em: str


class NovoConvite(_Pedido):
    fornecedor: str = Field(min_length=2, max_length=200)
    cnpj: str = Field(min_length=14, max_length=20)
    solicitacao: str = Field(min_length=5, max_length=300)
    justificativa: str = Field(min_length=15, max_length=2000)
    prazo_dias: int = Field(ge=1, le=60)
    itens: list[uuid.UUID] = Field(min_length=1, max_length=300)


class ConviteCriado(BaseModel):
    id: str
    # Mostrado UMA vez: o banco guarda só o SHA-256.
    segredo: str


class RespostaDoItem(BaseModel):
    id: str
    item_id: str
    numero: int | None
    descricao: str
    valor_unitario: str
    unidade: str
    valida_ate: str
    marca: str
    observacao: str
    decisao: str
    motivo: str


class Convite(BaseModel):
    id: str
    fornecedor: str
    cnpj: str
    solicitacao: str
    criado_em: str
    expira_em: str
    situacao: Literal["aguardando", "vencido", "cancelado", "respondido"]
    itens: int
    resposta_id: str | None = None
    protocolo: str = ""
    recebida_em: str = ""
    respondente: str = ""
    anexo_nome: str = ""
    precos: list[RespostaDoItem] = []


class Convites(BaseModel):
    # Desligada: a tela não mostra a seção.
    ligada: bool
    convites: list[Convite] = []


class Motivo(_Pedido):
    motivo: str = Field(min_length=5, max_length=1000)


class Decisao(Motivo):
    decisao: Literal["aceita", "recusada"]


class Feito(BaseModel):
    situacao: str


def _rest(request: Request) -> ClienteRest:
    rest = getattr(request.app.state, "rest", None)
    if rest is None:
        raise ErroApi(503, "AUTH_UNAVAILABLE", "Autenticação indisponível neste ambiente")
    return rest


def _digitos(cnpj: str) -> str:
    digitos = re.sub(r"\D", "", cnpj)
    if not cotacao.cnpj_valido(digitos):
        raise ErroApi(422, "DOMAIN_RULE", "CNPJ inválido. Confira os 14 dígitos.")
    return digitos


def _limitar(request: Request, segredo: str) -> None:
    """Por convite e no total. O limite por IP é do web: aqui o IP visto é o dele."""
    limitador = request.app.state.limitador_externo
    chaves = ("*", hashlib.sha256(segredo.encode()).hexdigest())
    for balde, chave in zip(limitador, chaves):
        espera = balde.consumir(chave)
        if espera > 0:
            raise ErroApi(429, "RATE_LIMITED", "Muitas tentativas. Aguarde um minuto e tente de novo.",
                          {"Retry-After": str(max(1, math.ceil(espera)))})


def _publica(rest: ClienteRest, funcao: str, corpo: dict) -> dict:
    resposta = rest.chamar_sem_conta(funcao, corpo)
    dados = resposta.dados
    if resposta.status == 404:              # 0068 ainda não aplicada
        raise ErroApi(404, "NOT_FOUND", _INDISPONIVEL)
    if resposta.status != 200 or not isinstance(dados, dict):
        # Item fora do convite, base64 torto: o banco desfez tudo. O texto
        # dele fica no servidor.
        raise ErroApi(422, "DOMAIN_RULE", "Resposta recusada. Confira os itens e envie de novo.")
    if dados.get("estado") == "indisponivel":
        raise ErroApi(404, "NOT_FOUND", _INDISPONIVEL)
    return dados


def _conferir_anexo(nome: str, dados: bytes) -> str:
    """Tipo pelo CONTEÚDO, lido no processo isolado."""
    try:
        return arquivo_isolado.executar("anexo", dados, nome)
    except ArquivoRecusado as exc:
        raise ErroApi(422, "DOMAIN_RULE", str(exc)) from None


def rotas_do_fornecedor() -> APIRouter:
    r = APIRouter(prefix="/api/v1/cotacao-externa", tags=["cotação externa"],
                  dependencies=[Depends(exigir_precos_habilitado)])

    @r.post("/convite", response_model=ConviteAberto)
    def abrir(pedido: AbrirConvite, request: Request) -> ConviteAberto:
        _limitar(request, pedido.segredo)
        dados = _publica(_rest(request), "cotacao_externa_abrir", {"p_segredo": pedido.segredo})
        return ConviteAberto(**dados)

    @r.post("/resposta", response_model=Recibo)
    def responder(pedido: Resposta, request: Request) -> Recibo:
        _limitar(request, pedido.segredo)
        cnpj = _digitos(pedido.cnpj)
        if len({i.item_id for i in pedido.itens}) != len(pedido.itens):
            raise ErroApi(422, "DOMAIN_RULE", "Há item repetido na resposta.")
        rest = _rest(request)
        if pedido.anexo_base64:
            # Só quem tem convite aberto ocupa o leitor de arquivos.
            _publica(rest, "cotacao_externa_abrir", {"p_segredo": pedido.segredo})
            try:
                anexo = base64.b64decode(pedido.anexo_base64, validate=True)
            except (binascii.Error, ValueError):
                raise ErroApi(422, "DOMAIN_RULE", "O anexo chegou incompleto. Envie de novo.") from None
            _conferir_anexo(pedido.anexo_nome, anexo)
        dados = _publica(rest, "cotacao_externa_responder", {
            "p_segredo": pedido.segredo, "p_chave": str(pedido.chave), "p_cnpj": cnpj,
            "p_respondente": pedido.respondente,
            "p_itens": [i.model_dump(mode="json") for i in pedido.itens],
            "p_anexo_nome": pedido.anexo_nome or None,
            "p_anexo_base64": pedido.anexo_base64 or None})
        if dados["estado"] == "recusado":
            raise ErroApi(422, "DOMAIN_RULE", {
                "cnpj": "O CNPJ não é o do convite.",
                "validade": "A validade da proposta deve ser de hoje até um ano à frente.",
            }.get(dados.get("erro"), "Confira os dados e envie de novo."))
        return Recibo(estado=dados["estado"], protocolo=dados["protocolo"],
                      recebida_em=dados["recebida_em"])

    return r


# ---------------------------------------------------------------------------
# Lado do servidor
# ---------------------------------------------------------------------------
_COLUNAS = (
    "id,criado_em,fornecedor,cnpj,solicitacao,expira_em,revogado_em,"
    "cotacao_convite_itens(item_id,numero,descricao),"
    "cotacao_respostas(id,recebida_em,respondente,protocolo,anexo_nome,"
    "cotacao_resposta_itens(id,item_id,valor_unitario,unidade,valida_ate,marca,observacao,decisao,motivo))")


def _um(valor) -> dict:
    """O PostgREST devolve objeto ou lista de um, conforme lê a chave única."""
    return (valor[0] if valor else {}) if isinstance(valor, list) else (valor or {})


def _instante(texto: str) -> datetime:
    return datetime.fromisoformat(texto.replace("Z", "+00:00"))


def _convite(linha: dict) -> Convite:
    pedidos = {str(i["item_id"]): i for i in linha.get("cotacao_convite_itens") or []}
    resposta = _um(linha.get("cotacao_respostas"))
    situacao = ("respondido" if resposta else "cancelado" if linha.get("revogado_em")
                else "vencido" if _instante(linha["expira_em"]) <= datetime.now(timezone.utc)
                else "aguardando")
    precos = [RespostaDoItem(
        id=str(p["id"]), item_id=str(p["item_id"]),
        numero=pedidos.get(str(p["item_id"]), {}).get("numero"),
        descricao=str(pedidos.get(str(p["item_id"]), {}).get("descricao") or ""),
        valor_unitario=format(Decimal(str(p["valor_unitario"])), "f"), unidade=p["unidade"],
        valida_ate=p["valida_ate"], marca=p.get("marca") or "", observacao=p.get("observacao") or "",
        decisao=p["decisao"], motivo=p.get("motivo") or "")
        for p in resposta.get("cotacao_resposta_itens") or []]
    return Convite(
        id=str(linha["id"]), fornecedor=linha["fornecedor"], cnpj=linha["cnpj"],
        solicitacao=linha["solicitacao"], criado_em=linha["criado_em"], expira_em=linha["expira_em"],
        situacao=situacao, itens=len(pedidos), resposta_id=str(resposta["id"]) if resposta else None,
        protocolo=resposta.get("protocolo") or "", recebida_em=resposta.get("recebida_em") or "",
        respondente=resposta.get("respondente") or "", anexo_nome=resposta.get("anexo_nome") or "",
        precos=sorted(precos, key=lambda p: (p.numero or 0, p.id)))


def _comprovante(resposta: dict, preco: dict) -> cotacao.Comprovante:
    """O anexo do fornecedor; sem ele, o próprio registro da resposta, que o
    banco não deixa alterar e que se recalcula a partir dele."""
    if resposta.get("anexo_sha256"):
        return cotacao.Comprovante(nome=resposta["anexo_nome"], sha256=resposta["anexo_sha256"],
                                   bytes=int(resposta["anexo_bytes"]))
    registro = json.dumps({
        "protocolo": resposta["protocolo"], "respondente": resposta["respondente"],
        "recebida_em": resposta["recebida_em"], "item_id": str(preco["item_id"]),
        "valor_unitario": format(Decimal(str(preco["valor_unitario"])), "f"),
        "unidade": preco["unidade"], "valida_ate": preco["valida_ate"],
        "marca": preco.get("marca") or "", "observacao": preco.get("observacao") or "",
    }, ensure_ascii=False, sort_keys=True).encode()
    return cotacao.Comprovante.de(f"resposta-{resposta['protocolo']}.json", registro)


def rotas() -> APIRouter:
    r = APIRouter(prefix="/precos", tags=["cotação externa"],
                  dependencies=[Depends(exigir_precos_habilitado)])

    def _ligada(eu: Identidade) -> bool:
        with sessao_da_requisicao(eu.token, eu.tenant_id):
            return bool(db.flag_ativa(FLAG))

    def _exigir_ligada(eu: Identidade) -> None:
        if not _ligada(eu):
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")

    def _pesquisa(rest: ClienteRest, eu: Identidade, pesquisa_id, *, escrever: bool) -> None:
        resposta = rest.requisitar(eu.token, "GET", TABELA_PESQUISAS, params={
            "select": "id,auth_user_id", "id": f"eq.{pesquisa_id}",
            "tenant_id": f"eq.{eu.tenant_id}", "limit": "1"})
        if resposta.status != 200 or not resposta.dados:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        if escrever and not pode_alterar(eu, resposta.dados[0]):
            raise ErroApi(403, "FORBIDDEN", "Só quem criou a pesquisa (ou o administrador) pode alterá-la.")

    def _funcao(rest: ClienteRest, eu: Identidade, nome: str, corpo: dict):
        resposta = rest.requisitar(eu.token, "POST", f"rpc/{nome}", corpo=corpo)
        if resposta.codigo_pg == "42501":
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        if resposta.status != 200:
            raise ErroApi(422, "DOMAIN_RULE", "O pedido não foi aceito. Confira a pesquisa e os itens.")
        return resposta.dados

    @r.get("/pesquisas/{pesquisa_id}/convites", response_model=Convites)
    def listar(pesquisa_id: uuid.UUID, request: Request,
               eu: Identidade = Depends(exigir_identidade)) -> Convites:
        rest = _rest(request)
        _pesquisa(rest, eu, pesquisa_id, escrever=False)
        if not _ligada(eu):
            return Convites(ligada=False)
        resposta = rest.requisitar(eu.token, "GET", "cotacao_convites", decimal=True, params={
            "select": _COLUNAS, "pesquisa_id": f"eq.{pesquisa_id}",
            "order": "criado_em.desc", "limit": "100"})
        if resposta.status != 200:
            raise ErroApi(503, "DATABASE_UNAVAILABLE", "Banco de dados indisponível")
        return Convites(ligada=True, convites=[_convite(x) for x in resposta.dados or []])

    @r.post("/pesquisas/{pesquisa_id}/convites", status_code=201, response_model=ConviteCriado)
    def criar(pesquisa_id: uuid.UUID, pedido: NovoConvite, request: Request, response: Response,
              eu: Identidade = Depends(exigir_identidade)) -> ConviteCriado:
        rest = _rest(request)
        _exigir_ligada(eu)
        _pesquisa(rest, eu, pesquisa_id, escrever=True)
        cnpj = _digitos(pedido.cnpj)
        segredo = secrets.token_urlsafe(32)
        convite = _funcao(rest, eu, "cotacao_convite_criar", {
            "p_pesquisa": str(pesquisa_id), "p_fornecedor": pedido.fornecedor, "p_cnpj": cnpj,
            "p_solicitacao": pedido.solicitacao, "p_justificativa": pedido.justificativa,
            "p_expira_em": (datetime.now(timezone.utc) + timedelta(days=pedido.prazo_dias)
                            - timedelta(minutes=1)).isoformat(),
            "p_segredo_sha256": hashlib.sha256(segredo.encode()).hexdigest(),
            "p_itens": sorted({str(i) for i in pedido.itens})})
        response.headers["Cache-Control"] = "no-store"
        return ConviteCriado(id=str(convite), segredo=segredo)

    @r.post("/convites/{convite_id}/revogacao", response_model=Feito)
    def revogar(convite_id: uuid.UUID, pedido: Motivo, request: Request,
                eu: Identidade = Depends(exigir_identidade)) -> Feito:
        _exigir_ligada(eu)
        if _funcao(_rest(request), eu, "cotacao_convite_revogar",
                   {"p_convite": str(convite_id), "p_motivo": pedido.motivo}) is not True:
            raise ErroApi(409, "CONFLICT", "O convite já foi respondido, cancelado ou não é seu.")
        return Feito(situacao="cancelado")

    @r.get("/respostas/{resposta_id}/anexo", response_class=Response)
    def anexo(resposta_id: uuid.UUID, request: Request,
              eu: Identidade = Depends(exigir_identidade)) -> Response:
        _exigir_ligada(eu)
        rest = _rest(request)
        linha = rest.requisitar(eu.token, "GET", "cotacao_respostas", params={
            "select": "protocolo,anexo_nome", "id": f"eq.{resposta_id}", "limit": "1"})
        conteudo = _funcao(rest, eu, "cotacao_resposta_anexo", {"p_resposta": str(resposta_id)})
        if linha.status != 200 or not linha.dados or not conteudo:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        dados = base64.b64decode(conteudo)
        # De novo, na saída: a função do banco é pública para quem tem o
        # convite, e por ela o anexo entraria sem passar pela rota acima.
        tipo = _conferir_anexo(linha.dados[0]["anexo_nome"], dados)
        nome = re.sub(r"[^A-Za-z0-9-]", "", linha.dados[0]["protocolo"])
        return Response(dados, media_type=tipo, headers={
            "Content-Disposition": f'attachment; filename="proposta-{nome}.{_EXTENSAO[tipo]}"',
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})

    @r.post("/respostas-itens/{preco_id}/decisao", response_model=Feito)
    def decidir(preco_id: uuid.UUID, pedido: Decisao, request: Request,
                eu: Identidade = Depends(exigir_identidade)) -> Feito:
        _exigir_ligada(eu)
        rest = _rest(request)

        def ler() -> dict:
            resposta = rest.requisitar(eu.token, "GET", "cotacao_resposta_itens", decimal=True, params={
                "select": "id,item_id,valor_unitario,unidade,valida_ate,marca,observacao,decisao,"
                          "cotacao_respostas(protocolo,respondente,recebida_em,anexo_nome,anexo_sha256,"
                          "anexo_bytes,cotacao_convites(pesquisa_id,fornecedor,cnpj,solicitacao,justificativa))",
                "id": f"eq.{preco_id}", "limit": "1"})
            if resposta.status != 200 or not resposta.dados:
                raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
            return resposta.dados[0]

        preco = ler()
        resposta = _um(preco["cotacao_respostas"])
        convite = _um(resposta["cotacao_convites"])
        _pesquisa(rest, eu, convite["pesquisa_id"], escrever=True)
        if preco["decisao"] == pedido.decisao:
            return Feito(situacao=pedido.decisao)        # clique repetido
        if preco["decisao"] != "pendente":
            raise ErroApi(409, "CONFLICT", f"Este preço já foi decidido: {preco['decisao']}.")

        referencia = f"cotext-{preco_id}" if pedido.decisao == "aceita" else None
        if referencia:
            _incluir(eu, preco, resposta, convite, referencia, pedido.motivo)
        gravou = _funcao(rest, eu, "cotacao_resposta_decidir", {
            "p_resposta_item": str(preco_id), "p_decisao": pedido.decisao,
            "p_motivo": pedido.motivo, "p_referencia": referencia})
        if gravou is not True:
            # Outra pessoa decidiu entre a leitura e a gravação: vale a dela.
            outra = ler()["decisao"]
            if outra == pedido.decisao:
                return Feito(situacao=outra)
            if referencia:
                _retirar(eu, preco, convite, referencia)
            raise ErroApi(409, "CONFLICT", f"Outra pessoa já decidiu este preço: {outra}.")
        return Feito(situacao=pedido.decisao)

    return r


def _incluir(eu: Identidade, preco: dict, resposta: dict, convite: dict,
             id_externo: str, motivo: str) -> None:
    recebida = _instante(resposta["recebida_em"]).astimezone(_FUSO).date()
    hoje = datetime.now(_FUSO).date()
    if date.fromisoformat(preco["valida_ate"]) < hoje:
        raise ErroApi(422, "DOMAIN_RULE", "A proposta venceu em "
                      f"{date.fromisoformat(preco['valida_ate']):%d/%m/%Y}. Peça uma nova ao fornecedor.")
    try:
        with sessao_da_requisicao(eu.token, eu.tenant_id):
            pesquisa = cotacoes._exigir_editavel(repo.obter_pesquisa(convite["pesquisa_id"]))
            item = repo.obter_item(str(preco["item_id"]))
            if not item or item.get("removido_em"):
                raise cotacao.ErroCotacao("o item saiu da pesquisa")
            if str(item.get("estado")) not in cesta.ESTADOS_RECALCULAVEIS:
                raise cotacao.ErroCotacao("o item está concluído ou sem pesquisa; reabra-o antes de aceitar")
            # O convite sai DE DENTRO da pesquisa: a resposta é sempre
            # posterior à data-base dela. Os 6 meses do inciso IV contam da
            # resposta, que é a data do orçamento.
            referencia = cotacao.montar(
                item, fornecedor=convite["fornecedor"], cnpj=convite["cnpj"], data_cotacao=recebida,
                valor_unitario=Decimal(str(preco["valor_unitario"])), unidade=preco["unidade"],
                solicitacao=convite["solicitacao"], justificativa=convite["justificativa"],
                comprovante=_comprovante(resposta, preco), data_base=hoje,
                registrado_por=eu.auth_user_id)
            referencia.id_externo = id_externo
            referencia.bruto.update(protocolo=resposta["protocolo"], respondente=resposta["respondente"],
                                    valida_ate=preco["valida_ate"], marca=preco.get("marca") or "",
                                    observacao=preco.get("observacao") or "")
            referencia = referencia.com_motivo(f"resposta {resposta['protocolo']} aceita: {motivo}")
            cotacao.registrar(pesquisa, item, referencia, repo,
                              perfil=obter_perfil(pesquisa.get("perfil_normativo")), ator=eu.auth_user_id)
    except (cotacao.ErroCotacao, cotacoes.ErroCotacao) as exc:
        raise ErroApi(422, "DOMAIN_RULE", f"Preço não incluído: {exc}.") from None
    except repo.ConflitoDeVersao:
        raise ErroApi(409, "VERSION_CONFLICT",
                      "O item mudou desde a sua leitura. Recarregue e refaça.") from None
    except db.ErroBanco:
        raise ErroApi(503, "DATABASE_UNAVAILABLE", "Banco de dados indisponível") from None


def _retirar(eu: Identidade, preco: dict, convite: dict, id_externo: str) -> None:
    item_id = str(preco["item_id"])
    try:
        with sessao_da_requisicao(eu.token, eu.tenant_id):
            alvo = next((x for x in repo.listar_referencias(item_id)
                         if x.get("id_externo") == id_externo), None)
            if alvo:
                cotacoes.alterar_status_referencia(
                    cotacoes.Contexto(auth_user_id=eu.auth_user_id, secretaria_id=eu.secretaria_id),
                    convite["pesquisa_id"], item_id, str(alvo["id"]), incluir=False,
                    motivo="a resposta do fornecedor foi recusada por outra pessoa")
    except (db.ErroBanco, cotacoes.ErroCotacao, repo.ConflitoDeVersao):
        raise ErroApi(409, "CONFLICT", "O preço foi recusado por outra pessoa, mas continua na cesta "
                      "do item. Retire-o por lá.") from None
