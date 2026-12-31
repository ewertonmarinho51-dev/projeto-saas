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
import math
import re
import secrets
import unicodedata
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from src import arquivo_isolado, db, proposta_fornecedor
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
_PDF = "application/pdf"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_BASE64_DA_PLANILHA = 4 * math.ceil(proposta_fornecedor.LIMITE_DA_PLANILHA / 3)
_POR_PAGINA = 50

Email = Annotated[str, StringConstraints(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)]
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
    cargo: str = Field(min_length=2, max_length=120)
    email: Email
    telefone: str = Field(default="", max_length=40)
    condicoes: str = Field(default="", max_length=1000)
    # O fornecedor confirma o que está enviando; sem isso não há resposta.
    confirmado: Literal[True]
    itens: list[PrecoCotado] = Field(min_length=1, max_length=300)
    anexo_nome: str = Field(min_length=5, max_length=120)
    anexo_base64: str = Field(min_length=8, max_length=_BASE64_MAXIMO)


class PlanilhaPreenchida(_Pedido):
    segredo: Segredo
    planilha_base64: str = Field(min_length=8, max_length=_BASE64_DA_PLANILHA)


class PrecoLido(BaseModel):
    item_id: str
    valor_unitario: str


class ErroDaPlanilha(BaseModel):
    linha: int
    numero: int | None = None
    item_id: str | None = None
    mensagem: str


class PlanilhaLida(BaseModel):
    precos: list[PrecoLido]
    nao_cotados: list[str]
    erros: list[ErroDaPlanilha]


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


class PrecoDaProposta(BaseModel):
    id: str
    item_id: str
    numero: int | None
    descricao: str
    unidade_pedida: str
    quantidade: str | None
    valor_unitario: str
    total: str | None
    unidade: str
    valida_ate: str
    marca: str
    observacao: str
    avisos: list[str]
    decisao: str
    motivo: str
    decidido_em: str
    decidido_por_mim: bool


class ItemNaoCotado(BaseModel):
    numero: int | None
    descricao: str


Assinatura = Literal["manuscrita", "digital_nao_validada", "nao_localizada"]


class Conferencia(BaseModel):
    assinatura: Assinatura
    observacao: str
    criado_em: str
    por_mim: bool


class Convite(BaseModel):
    id: str
    origem: Literal["convite", "manual"]
    fornecedor: str
    cnpj: str
    solicitacao: str
    criado_em: str
    expira_em: str
    situacao: Literal["aguardando", "vencida", "cancelada", "pendente", "aceita", "recusada"]
    itens: int
    cotados: int = 0
    pendentes: int = 0
    aceitos: int = 0
    recusados: int = 0
    protocolo: str = ""
    recebida_em: str = ""


class Convites(BaseModel):
    # Desligada: a tela não mostra a seção.
    ligada: bool
    # Sobre TODOS os convites da pesquisa, não sobre a página.
    contadores: dict[str, int] = {}
    convites: list[Convite] = []
    total: int = 0
    pagina: int = 1
    paginas: int = 1


class PropostaDetalhada(Convite):
    pesquisa_id: str
    pode_alterar: bool
    resposta_id: str | None = None
    respondente: str = ""
    cargo: str = ""
    email: str = ""
    telefone: str = ""
    condicoes: str = ""
    data_proposta: str = ""
    anexo_nome: str = ""
    anexo_sha256: str = ""
    motivo_cancelamento: str = ""
    total_cotado: str | None = None
    precos: list[PrecoDaProposta] = []
    nao_cotados: list[ItemNaoCotado] = []
    conferencias: list[Conferencia] = []


class CotacaoManual(_Pedido):
    chave: uuid.UUID
    fornecedor: str = Field(min_length=2, max_length=200)
    cnpj: str = Field(min_length=14, max_length=20)
    meio: Literal["E-mail", "Ofício", "Protocolo", "Outro"]
    referencia: str = Field(min_length=3, max_length=250)
    justificativa: str = Field(min_length=15, max_length=2000)
    data: date
    respondente: str = Field(min_length=3, max_length=200)
    cargo: str = Field(default="", max_length=120)
    email: Email | Literal[""] = ""
    telefone: str = Field(default="", max_length=40)
    condicoes: str = Field(default="", max_length=1000)
    itens: list[PrecoCotado] = Field(min_length=1, max_length=300)
    anexo_nome: str = Field(min_length=5, max_length=120)
    anexo_base64: str = Field(min_length=8, max_length=_BASE64_MAXIMO)


class CotacaoRegistrada(BaseModel):
    estado: Literal["registrada", "duplicada"]
    convite_id: str
    protocolo: str = ""


class NovaConferencia(_Pedido):
    assinatura: Assinatura
    precos_conferem: Literal[True]
    avisos_vistos: Literal[True]
    observacao: str = Field(default="", max_length=1000)


class Motivo(_Pedido):
    motivo: str = Field(min_length=5, max_length=1000)


class Decisao(_Pedido):
    decisao: Literal["aceita", "recusada"]
    # Opcional: autor, horário e decisão ficam gravados de qualquer jeito.
    motivo: str = Field(default="", max_length=1000)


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


def _conferir_pdf(nome: str, dados: bytes) -> None:
    """PDF pelo CONTEÚDO e sem parte ativa, lido no processo isolado. Diz que
    o documento é seguro de guardar, não que a assinatura vale."""
    try:
        if len(dados) > LIMITE_DO_ANEXO:
            raise ArquivoRecusado(f"O arquivo passa de {LIMITE_DO_ANEXO // (1024 * 1024)} MB.")
        if arquivo_isolado.executar("anexo", dados, nome) != _PDF:
            raise ArquivoRecusado("Envie a proposta assinada em PDF.")
    except ArquivoRecusado as exc:
        raise ErroApi(422, "DOMAIN_RULE", str(exc)) from None


def _de_base64(texto: str) -> bytes:
    try:
        return base64.b64decode(texto, validate=True)
    except (binascii.Error, ValueError):
        raise ErroApi(422, "DOMAIN_RULE", "O arquivo chegou incompleto. Envie de novo.") from None


def _sem_repetir(itens: list[PrecoCotado]) -> None:
    if len({i.item_id for i in itens}) != len(itens):
        raise ErroApi(422, "DOMAIN_RULE", "Há item repetido na resposta.")


_DEFEITOS = {
    "cnpj": "O CNPJ não é o do convite.",
    "validade": "A validade da proposta deve ser de até um ano, a contar da data dela.",
    "pdf": "Envie a proposta assinada em PDF.",
    "confirmacao": "Confirme os dados antes de enviar.",
    "data": "A data da proposta não pode ser futura.",
}


def _defeito(dados: dict) -> ErroApi:
    return ErroApi(422, "DOMAIN_RULE",
                   _DEFEITOS.get(str(dados.get("erro")), "Confira os dados e envie de novo."))


def rotas_do_fornecedor() -> APIRouter:
    r = APIRouter(prefix="/api/v1/cotacao-externa", tags=["cotação externa"],
                  dependencies=[Depends(exigir_precos_habilitado)])

    @r.post("/convite", response_model=ConviteAberto)
    def abrir(pedido: AbrirConvite, request: Request) -> ConviteAberto:
        _limitar(request, pedido.segredo)
        dados = _publica(_rest(request), "cotacao_externa_abrir", {"p_segredo": pedido.segredo})
        return ConviteAberto(**dados)

    def _aberto(rest: ClienteRest, segredo: str) -> dict:
        """Só quem tem convite ABERTO ocupa o leitor de arquivos."""
        dados = _publica(rest, "cotacao_externa_abrir", {"p_segredo": segredo})
        if dados.get("estado") != "aberto":
            raise ErroApi(409, "CONFLICT", "Este pedido já foi respondido.")
        return dados

    @r.post("/planilha", response_class=Response,
            responses={200: {"description": "Modelo com só o preço editável", "content": {_XLSX: {}}}})
    def planilha(pedido: AbrirConvite, request: Request) -> Response:
        _limitar(request, pedido.segredo)
        dados = _aberto(_rest(request), pedido.segredo)
        conteudo = proposta_fornecedor.gerar_planilha(dados["orgao"], dados["solicitacao"], dados["itens"])
        return Response(conteudo, media_type=_XLSX, headers={
            "Content-Disposition": 'attachment; filename="proposta-de-precos.xlsx"',
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})

    @r.post("/planilha/leitura", response_model=PlanilhaLida)
    def ler_planilha(pedido: PlanilhaPreenchida, request: Request) -> PlanilhaLida:
        """Prévia: nada é gravado. O envio confere tudo de novo."""
        _limitar(request, pedido.segredo)
        dados = _aberto(_rest(request), pedido.segredo)
        try:
            linhas = arquivo_isolado.executar("planilha_da_proposta", _de_base64(pedido.planilha_base64))
            return PlanilhaLida(**proposta_fornecedor.conferir_planilha(linhas, dados["itens"]))
        except ArquivoRecusado as exc:
            raise ErroApi(422, "DOMAIN_RULE", str(exc)) from None

    @r.post("/resposta", response_model=Recibo)
    def responder(pedido: Resposta, request: Request) -> Recibo:
        _limitar(request, pedido.segredo)
        cnpj = _digitos(pedido.cnpj)
        _sem_repetir(pedido.itens)
        rest = _rest(request)
        # O banco decide o reenvio (mesma chave recebe o mesmo recibo): aqui
        # só se evita ocupar o leitor de arquivos sem convite.
        if _publica(rest, "cotacao_externa_abrir", {"p_segredo": pedido.segredo}).get("estado") == "aberto":
            _conferir_pdf(pedido.anexo_nome, _de_base64(pedido.anexo_base64))
        dados = _publica(rest, "cotacao_externa_responder", {
            "p_segredo": pedido.segredo, "p_chave": str(pedido.chave), "p_cnpj": cnpj,
            "p_respondente": pedido.respondente,
            "p_contato": {"cargo": pedido.cargo, "email": pedido.email, "telefone": pedido.telefone},
            "p_condicoes": pedido.condicoes or None, "p_confirmado": True,
            "p_itens": [i.model_dump(mode="json") for i in pedido.itens],
            "p_anexo_nome": pedido.anexo_nome, "p_anexo_base64": pedido.anexo_base64})
        if dados["estado"] == "recusado":
            raise _defeito(dados)
        return Recibo(estado=dados["estado"], protocolo=dados["protocolo"],
                      recebida_em=dados["recebida_em"])

    return r


# ---------------------------------------------------------------------------
# Lado do servidor
# ---------------------------------------------------------------------------
_COLUNAS_DA_LISTA = (
    "id,criado_em,origem,fornecedor,cnpj,solicitacao,expira_em,revogado_em,"
    "cotacao_convite_itens(item_id),"
    "cotacao_respostas(id,recebida_em,protocolo,cotacao_resposta_itens(decisao))")
_COLUNAS_DO_DETALHE = (
    "id,criado_em,origem,fornecedor,cnpj,solicitacao,expira_em,revogado_em,motivo_revogacao,pesquisa_id,"
    "cotacao_convite_itens(item_id,numero,descricao,unidade,quantidade),"
    "cotacao_respostas(id,recebida_em,respondente,cargo,email,telefone,condicoes,data_proposta,protocolo,"
    "anexo_nome,anexo_sha256,cotacao_conferencias(assinatura,observacao,criado_em,autor),"
    "cotacao_resposta_itens(id,item_id,valor_unitario,unidade,valida_ate,marca,observacao,decisao,motivo,"
    "decidido_em,decidido_por))")
SITUACOES = ("pendente", "aceita", "recusada", "aguardando", "vencida", "cancelada")
_ORDENS = {
    "criada": lambda c: c.criado_em, "prazo": lambda c: c.expira_em, "recebida": lambda c: c.recebida_em,
    "empresa": lambda c: c.fornecedor.casefold(), "itens": lambda c: c.cotados}


def um(valor) -> dict:
    """O PostgREST devolve objeto ou lista de um, conforme lê a chave única."""
    return (valor[0] if valor else {}) if isinstance(valor, list) else (valor or {})


def _instante(texto: str) -> datetime:
    return datetime.fromisoformat(texto.replace("Z", "+00:00"))


def data_local(texto: str) -> str:
    return f"{_instante(texto).astimezone(_FUSO):%d/%m/%Y %H:%M}"


def _resumo(linha: dict) -> dict:
    resposta = um(linha.get("cotacao_respostas"))
    decisoes = [p["decisao"] for p in resposta.get("cotacao_resposta_itens") or []]
    situacao = (
        ("pendente" if "pendente" in decisoes else "aceita" if "aceita" in decisoes else "recusada")
        if resposta else "cancelada" if linha.get("revogado_em")
        else "vencida" if _instante(linha["expira_em"]) <= datetime.now(timezone.utc) else "aguardando")
    return {
        "id": str(linha["id"]), "origem": linha.get("origem") or "convite",
        "fornecedor": linha["fornecedor"], "cnpj": linha["cnpj"], "solicitacao": linha["solicitacao"],
        "criado_em": linha["criado_em"], "expira_em": linha["expira_em"], "situacao": situacao,
        "itens": len(linha.get("cotacao_convite_itens") or []), "cotados": len(decisoes),
        "pendentes": decisoes.count("pendente"), "aceitos": decisoes.count("aceita"),
        "recusados": decisoes.count("recusada"),
        "protocolo": resposta.get("protocolo") or "", "recebida_em": resposta.get("recebida_em") or ""}


def _achar(convites: list[Convite], q: str) -> list[Convite]:
    """Razão social por palavra, sem acento nem caixa; CNPJ só por dígitos."""
    def plano(texto: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFD", texto.casefold())
                       if not unicodedata.combining(c))

    digitos = re.sub(r"\D", "", q)
    if digitos and not re.search(r"[^\W\d]", q):
        return [c for c in convites if digitos in c.cnpj]
    palavras = plano(q).split()
    return [c for c in convites if all(p in plano(c.fornecedor) for p in palavras)]


def _texto_decimal(valor) -> str:
    return format(Decimal(str(valor)), "f")


def _detalhe(linha: dict, eu: Identidade, altera: bool) -> PropostaDetalhada:
    pedidos = {str(i["item_id"]): i for i in linha.get("cotacao_convite_itens") or []}
    resposta = um(linha.get("cotacao_respostas"))
    precos, soma, soma_completa = [], Decimal(0), True
    for p in resposta.get("cotacao_resposta_itens") or []:
        pedido = pedidos.get(str(p["item_id"]), {})
        quantidade = pedido.get("quantidade")
        total = None if quantidade is None else (
            Decimal(str(p["valor_unitario"])) * Decimal(str(quantidade))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)
        soma, soma_completa = soma + (total or 0), soma_completa and total is not None
        avisos = []
        if p["unidade"].strip().casefold() != str(pedido.get("unidade") or "").strip().casefold():
            avisos.append(f"Unidade diferente da pedida ({pedido.get('unidade') or 'não informada'})")
        if not p.get("marca"):
            avisos.append("Marca não informada")
        if p["decisao"] == "pendente" and date.fromisoformat(p["valida_ate"]) < datetime.now(_FUSO).date():
            avisos.append("Validade da proposta vencida")
        precos.append(PrecoDaProposta(
            id=str(p["id"]), item_id=str(p["item_id"]), numero=pedido.get("numero"),
            descricao=str(pedido.get("descricao") or ""), unidade_pedida=str(pedido.get("unidade") or ""),
            quantidade=None if quantidade is None else _texto_decimal(quantidade),
            valor_unitario=_texto_decimal(p["valor_unitario"]),
            total=None if total is None else format(total, "f"), unidade=p["unidade"],
            valida_ate=p["valida_ate"], marca=p.get("marca") or "", observacao=p.get("observacao") or "",
            avisos=avisos, decisao=p["decisao"], motivo=p.get("motivo") or "",
            decidido_em=p.get("decidido_em") or "",
            decidido_por_mim=str(p.get("decidido_por") or "") == eu.auth_user_id))
    cotados = {p.item_id for p in precos}
    ordem = lambda i: (i.numero or 0, i.descricao)  # noqa: E731
    return PropostaDetalhada(
        **_resumo(linha), pesquisa_id=str(linha["pesquisa_id"]), pode_alterar=altera,
        resposta_id=str(resposta["id"]) if resposta else None,
        **{k: str(resposta.get(k) or "") for k in (
            "respondente", "cargo", "email", "telefone", "condicoes", "data_proposta", "anexo_nome",
            "anexo_sha256")},
        motivo_cancelamento=linha.get("motivo_revogacao") or "",
        total_cotado=format(soma, "f") if precos and soma_completa else None,
        precos=sorted(precos, key=ordem),
        nao_cotados=sorted((ItemNaoCotado(numero=i.get("numero"), descricao=str(i.get("descricao") or ""))
                            for k, i in pedidos.items() if resposta and k not in cotados), key=ordem),
        conferencias=[Conferencia(assinatura=f["assinatura"], observacao=f.get("observacao") or "",
                                  criado_em=f["criado_em"], por_mim=str(f["autor"]) == eu.auth_user_id)
                      for f in sorted(resposta.get("cotacao_conferencias") or [],
                                      key=lambda f: f["criado_em"], reverse=True)])


def rotas() -> APIRouter:
    r = APIRouter(prefix="/precos", tags=["cotação externa"],
                  dependencies=[Depends(exigir_precos_habilitado)])

    def _ligada(eu: Identidade) -> bool:
        with sessao_da_requisicao(eu.token, eu.tenant_id):
            return bool(db.flag_ativa(FLAG))

    def _exigir_ligada(eu: Identidade) -> None:
        if not _ligada(eu):
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")

    def _pesquisa(rest: ClienteRest, eu: Identidade, pesquisa_id, *, escrever: bool) -> bool:
        """Se a pessoa pode alterar a pesquisa; 404 se nem a lê."""
        resposta = rest.requisitar(eu.token, "GET", TABELA_PESQUISAS, params={
            "select": "id,auth_user_id", "id": f"eq.{pesquisa_id}",
            "tenant_id": f"eq.{eu.tenant_id}", "limit": "1"})
        if resposta.status != 200 or not resposta.dados:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        altera = pode_alterar(eu, resposta.dados[0])
        if escrever and not altera:
            raise ErroApi(403, "FORBIDDEN", "Só quem criou a pesquisa (ou o administrador) pode alterá-la.")
        return altera

    def _funcao(rest: ClienteRest, eu: Identidade, nome: str, corpo: dict):
        resposta = rest.requisitar(eu.token, "POST", f"rpc/{nome}", corpo=corpo)
        if resposta.codigo_pg == "42501":
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        if resposta.status != 200:
            raise ErroApi(422, "DOMAIN_RULE", "O pedido não foi aceito. Confira a pesquisa e os itens.")
        return resposta.dados

    @r.get("/pesquisas/{pesquisa_id}/convites", response_model=Convites)
    def listar(pesquisa_id: uuid.UUID, request: Request,
               situacao: Literal["pendente", "aceita", "recusada", "aguardando", "vencida",
                                 "cancelada"] | None = Query(None),
               origem: Literal["convite", "manual"] | None = Query(None),
               q: str = Query("", max_length=100),
               ordenar: Literal["criada", "prazo", "recebida", "empresa", "itens"] = Query("criada"),
               direcao: Literal["asc", "desc"] = Query("desc"),
               pagina: int = Query(1, ge=1, le=100),
               eu: Identidade = Depends(exigir_identidade)) -> Convites:
        rest = _rest(request)
        _pesquisa(rest, eu, pesquisa_id, escrever=False)
        if not _ligada(eu):
            return Convites(ligada=False)
        # Dezenas de fornecedores por pesquisa: contar e filtrar aqui, sobre
        # todos, sai mais barato do que uma função no banco para cada filtro.
        resposta = rest.requisitar(eu.token, "GET", "cotacao_convites", params={
            "select": _COLUNAS_DA_LISTA, "pesquisa_id": f"eq.{pesquisa_id}",
            "order": "criado_em.desc,id", "limit": "1000"})
        if resposta.status != 200:
            raise ErroApi(503, "DATABASE_UNAVAILABLE", "Banco de dados indisponível")
        todos = [Convite(**_resumo(x)) for x in resposta.dados or []]
        contadores = {"todas": len(todos), **{s: sum(c.situacao == s for c in todos) for s in SITUACOES}}
        vistos = [c for c in _achar(todos, q)
                  if (not situacao or c.situacao == situacao) and (not origem or c.origem == origem)]
        vistos.sort(key=_ORDENS[ordenar], reverse=direcao == "desc")
        paginas = max(1, math.ceil(len(vistos) / _POR_PAGINA))
        pagina = min(pagina, paginas)
        return Convites(ligada=True, contadores=contadores, total=len(vistos), pagina=pagina, paginas=paginas,
                        convites=vistos[(pagina - 1) * _POR_PAGINA:pagina * _POR_PAGINA])

    @r.get("/convites/{convite_id}", response_model=PropostaDetalhada)
    def detalhar(convite_id: uuid.UUID, request: Request,
                 eu: Identidade = Depends(exigir_identidade)) -> PropostaDetalhada:
        _exigir_ligada(eu)
        rest = _rest(request)
        resposta = rest.requisitar(eu.token, "GET", "cotacao_convites", decimal=True, params={
            "select": _COLUNAS_DO_DETALHE, "id": f"eq.{convite_id}",
            "tenant_id": f"eq.{eu.tenant_id}", "limit": "1"})
        if resposta.status != 200 or not resposta.dados:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        linha = resposta.dados[0]
        return _detalhe(linha, eu, _pesquisa(rest, eu, linha["pesquisa_id"], escrever=False))

    @r.post("/pesquisas/{pesquisa_id}/cotacoes-manuais", response_model=CotacaoRegistrada)
    def registrar_manual(pesquisa_id: uuid.UUID, pedido: CotacaoManual, request: Request,
                         eu: Identidade = Depends(exigir_identidade)) -> CotacaoRegistrada:
        """Proposta recebida por outro meio: mesma exigência de PDF, entra pendente."""
        rest = _rest(request)
        _exigir_ligada(eu)
        _pesquisa(rest, eu, pesquisa_id, escrever=True)
        cnpj = _digitos(pedido.cnpj)
        _sem_repetir(pedido.itens)
        _conferir_pdf(pedido.anexo_nome, _de_base64(pedido.anexo_base64))
        dados = _funcao(rest, eu, "cotacao_manual_registrar", {
            "p_pesquisa": str(pesquisa_id), "p_chave": str(pedido.chave), "p_fornecedor": pedido.fornecedor,
            "p_cnpj": cnpj, "p_origem": f"{pedido.meio}: {pedido.referencia}",
            "p_justificativa": pedido.justificativa, "p_data": pedido.data.isoformat(),
            "p_respondente": pedido.respondente,
            "p_contato": {"cargo": pedido.cargo, "email": pedido.email, "telefone": pedido.telefone},
            "p_condicoes": pedido.condicoes or None,
            "p_itens": [i.model_dump(mode="json") for i in pedido.itens],
            "p_anexo_nome": pedido.anexo_nome, "p_anexo_base64": pedido.anexo_base64})
        if dados["estado"] == "recusado" and dados.get("erro") == "duplicada":
            return CotacaoRegistrada(estado="duplicada", convite_id=str(dados["convite_id"]))
        if dados["estado"] == "recusado":
            raise _defeito(dados)
        return CotacaoRegistrada(estado="registrada", convite_id=str(dados["convite_id"]),
                                 protocolo=dados["protocolo"])

    @r.post("/respostas/{resposta_id}/conferencia", response_model=Feito)
    def conferir(resposta_id: uuid.UUID, pedido: NovaConferencia, request: Request,
                 eu: Identidade = Depends(exigir_identidade)) -> Feito:
        """O que a PESSOA viu no PDF. O sistema não valida certificado."""
        _exigir_ligada(eu)
        rest = _rest(request)
        linha = rest.requisitar(eu.token, "GET", "cotacao_respostas", params={
            "select": "anexo_sha256", "id": f"eq.{resposta_id}", "limit": "1"})
        if linha.status != 200 or not linha.dados:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        _funcao(rest, eu, "cotacao_resposta_conferir", {
            "p_resposta": str(resposta_id), "p_assinatura": pedido.assinatura,
            "p_observacao": pedido.observacao or None, "p_anexo_sha256": linha.dados[0]["anexo_sha256"]})
        return Feito(situacao="conferida")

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
        _conferir_pdf(linha.dados[0]["anexo_nome"], dados)
        nome = re.sub(r"[^A-Za-z0-9-]", "", linha.dados[0]["protocolo"])
        return Response(dados, media_type=_PDF, headers={
            "Content-Disposition": f'attachment; filename="proposta-{nome}.pdf"',
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})

    @r.post("/respostas-itens/{preco_id}/decisao", response_model=Feito)
    def decidir(preco_id: uuid.UUID, pedido: Decisao, request: Request,
                eu: Identidade = Depends(exigir_identidade)) -> Feito:
        _exigir_ligada(eu)
        rest = _rest(request)

        def ler() -> dict:
            resposta = rest.requisitar(eu.token, "GET", "cotacao_resposta_itens", decimal=True, params={
                "select": "id,item_id,valor_unitario,unidade,valida_ate,marca,observacao,decisao,"
                          "cotacao_respostas(protocolo,respondente,recebida_em,data_proposta,anexo_nome,"
                          "anexo_sha256,anexo_bytes,cotacao_conferencias(assinatura,criado_em),cotacao_convites(pesquisa_id,fornecedor,cnpj,solicitacao,justificativa))",
                "id": f"eq.{preco_id}", "limit": "1"})
            if resposta.status != 200 or not resposta.dados:
                raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
            return resposta.dados[0]

        preco = ler()
        resposta = um(preco["cotacao_respostas"])
        convite = um(resposta["cotacao_convites"])
        _pesquisa(rest, eu, convite["pesquisa_id"], escrever=True)
        if preco["decisao"] == pedido.decisao:
            return Feito(situacao=pedido.decisao)        # clique repetido
        if preco["decisao"] != "pendente":
            raise ErroApi(409, "CONFLICT", f"Este preço já foi decidido: {preco['decisao']}.")

        referencia = f"cotext-{preco_id}" if pedido.decisao == "aceita" else None
        if referencia:
            conferencias = sorted(resposta.get("cotacao_conferencias") or [], key=lambda f: f["criado_em"])
            if not conferencias:
                raise ErroApi(422, "DOMAIN_RULE", "Confira a proposta antes de aceitar.")
            if conferencias[-1]["assinatura"] == "nao_localizada":
                raise ErroApi(422, "DOMAIN_RULE", "A proposta foi conferida sem assinatura. Peça ao "
                              "fornecedor o PDF assinado, ou recuse.")
            _incluir(eu, preco, resposta, convite, referencia, pedido.motivo)
        try:
            gravou = _funcao(rest, eu, "cotacao_resposta_decidir", {
                "p_resposta_item": str(preco_id), "p_decisao": pedido.decisao,
                "p_motivo": pedido.motivo or None, "p_referencia": referencia})
        except ErroApi:
            # A resposta pode ter se perdido DEPOIS de o banco gravar: quem diz
            # é o banco. Tirar da cesta um preço aceito não teria conserto (a
            # decisão não se refaz); deixar um pendente tem: basta repetir.
            try:
                gravada = ler()["decisao"]
            except ErroApi:
                raise ErroApi(503, "DATABASE_UNAVAILABLE", "Não deu para confirmar a decisão. "
                              "Atualize a página e confira este preço antes de seguir.") from None
            if gravada == pedido.decisao:
                return Feito(situacao=gravada)
            if referencia:
                _retirar(eu, preco, convite, referencia)
            raise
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
    recebida = (date.fromisoformat(resposta["data_proposta"]) if resposta.get("data_proposta")
                else _instante(resposta["recebida_em"]).astimezone(_FUSO).date())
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
                comprovante=cotacao.Comprovante(
                    nome=resposta["anexo_nome"], sha256=resposta["anexo_sha256"],
                    bytes=int(resposta["anexo_bytes"])), data_base=hoje,
                registrado_por=eu.auth_user_id)
            referencia.id_externo = id_externo
            referencia.bruto.update(protocolo=resposta["protocolo"], respondente=resposta["respondente"],
                                    valida_ate=preco["valida_ate"], marca=preco.get("marca") or "",
                                    observacao=preco.get("observacao") or "")
            referencia = referencia.com_motivo(f"resposta {resposta['protocolo']} aceita" + (f": {motivo}" if motivo else ""))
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
                    motivo="a resposta do fornecedor não foi aceita")
    except (db.ErroBanco, cotacoes.ErroCotacao, repo.ConflitoDeVersao):
        raise ErroApi(409, "CONFLICT", "O preço não foi aceito, mas continua na cesta "
                      "do item. Retire-o por lá.") from None
