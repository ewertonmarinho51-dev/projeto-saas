"""
`/api/v1/precos` — leitura das pesquisas de preços (P04a).

Esta fatia só LÊ o que o Streamlit já grava nas tabelas da 0021. Coleta,
cesta, decisões e emissão entram nas fatias seguintes; aqui o que se
estabelece é o contrato de dinheiro e de evidência que elas vão herdar:

* **Dinheiro e quantidade são string decimal**, nunca número JSON. O
  banco guarda `numeric(18,4)`; o cliente PostgREST lê como `Decimal`
  (`decimal=True`) e a resposta leva `valor` canônico ("1234.5600") e
  `exibicao` ("R$ 1.234,56"), esta pela MESMA função do relatório
  (`estatistica.brl`, ROUND_HALF_UP no centavo). O navegador não soma nem
  arredonda nada.
* **Link de fonte só se verificável**: `links.resolver`, a mesma regra do
  PDF — https e host oficial (PNCP, Compras.gov). O `bruto` da coleta não
  sai da API; sai o link que se pode conferir e a identificação oficial.
* **RLS decide o que se vê** (0021: `pesquisas_preco_le` etc.), com o
  token do usuário. O `eq.tenant_id` é defesa em profundidade.

Atrás de `PRICE_RESEARCH_ENABLED`, desligada por padrão.
"""

from __future__ import annotations

import base64
import re
import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from src.precos import cotacoes, estatistica, execucao, links, portais

from .erros import ErroApi
from .seguranca import Identidade, exigir_identidade
from .supabase_rest import ClienteRest, RespostaRest

TABELA_PESQUISAS = "pesquisas_preco"
TABELA_ITENS = "pesquisa_preco_itens"
TABELA_REFERENCIAS = "pesquisa_preco_referencias"
TABELA_EVENTOS = "pesquisa_preco_eventos"

_COLUNAS_PESQUISA = ("id,nome,objeto,estado,valor_global,data_base,responsavel,"
                     "local_referencia,processo_id,versao,criado_em,atualizado_em,"
                     "destinatario_secretaria_id,destinatario_externo,auth_user_id")
_COLUNAS_ITEM = ("id,numero,codigo,tipo_catalogo,descricao,unidade,quantidade,"
                 "estado,metodo,preco_estimado,preco_total,justificativa,"
                 "lote,uf,revisao")
# Só o pedaço de `estatisticas` que a tela usa (PostgREST lê dentro do JSON):
# a memória inteira de cada um dos 210 itens não viaja na consulta.
_COLUNAS_ITEM_COM_CV = (_COLUNAS_ITEM + ",desfechos,barreira_cv:estatisticas->barreira_cv"
                        ",pendencias:estatisticas->pendencias")
_COLUNAS_REFERENCIA = (
    "id,fonte_id,fonte_nome,fonte_tipo,id_externo,referencia_externa,"
    "descricao_original,unidade_original,valor_unitario_original,"
    "unidade_normalizada,valor_unitario_normalizado,natureza_valor,orgao,uf,"
    "municipio,fornecedor,data_compra,data_resultado,coletado_em,status,"
    "motivos,bruto,fatores")
LIMITE_ITENS = 2000          # a planilha real tem 210; folga sem ser infinita
LIMITE_REFERENCIAS = 500
# Paginação no servidor (pacote de 14/11/2026, RF-06): 20 por padrão,
# 10/20/50 à escolha; outro valor é 422.
TAMANHO_PADRAO = 20
TAMANHOS_DE_PAGINA = frozenset({10, 20, 50})
LIMITE_AGREGADOS = 20_000    # contadores e mapa: colunas enxutas, sem `bruto`
NA_CESTA = ("selected", "warning")
EM_ATENCAO = ("warning", "manual_review")
ORDENS = {
    "valor_asc": "valor_unitario_normalizado.asc.nullslast,id.asc",
    "valor_desc": "valor_unitario_normalizado.desc.nullslast,id.asc",
    "data_desc": "data_compra.desc.nullslast,data_resultado.desc.nullslast,id.asc",
}


# ---------------------------------------------------------------------------
# Contratos
# ---------------------------------------------------------------------------
class Valor(BaseModel):
    """Dinheiro ou quantidade exatos. `valor` é o canônico, para máquina;
    `exibicao` é o que se mostra, já arredondado pela regra do domínio."""

    valor: str
    exibicao: str


class ResumoPesquisa(BaseModel):
    id: str
    nome: str
    objeto: str
    estado: str
    valor_global: Valor | None
    # Soma dos totais estimados dos itens não retirados. `valor_global` só
    # nasce ao aplicar ao processo: até lá, é este número que diz quanto a
    # cotação já soma. Na lista vem do banco (20261231120000, QA-08); na
    # página, dos itens lidos — a mesma regra.
    soma_dos_itens: Valor | None = None
    atualizado_em: str


class RevisaoPorCV(BaseModel):
    """Barreira do CV da cotação automática (`estatistica.BarreiraCV`)."""

    motivo: str                 # "cv_acima_do_limite" | "cv_indisponivel"
    # "31,25%"; `None` quando a série proposta tem menos de 2 preços.
    cv: str | None
    limite: str                 # "25%"
    quantidade: int             # preços da série proposta
    sugeridas: int              # referências que aguardam revisão
    texto: str


class Item(BaseModel):
    id: str
    numero: int
    codigo: str | None
    tipo_catalogo: str | None
    descricao: str
    unidade: str
    quantidade: Valor | None
    estado: str
    metodo: str | None
    preco_estimado: Valor | None
    preco_total: Valor | None
    justificativa: str
    lote: str | None
    uf: str | None
    # Controle otimista do item (0029); a fatia de escrita o exige de volta.
    revisao: int
    # A última cotação automática segurou sugestões fora da cesta pela regra
    # do coeficiente de variação; `None` quando não há o que revisar.
    revisao_cv: RevisaoPorCV | None = None
    # Desfecho da última busca (`cotacoes.DESFECHOS`: pronto_para_revisao,
    # revisar_cv, amostra_insuficiente…) — o que o servidor precisa fazer.
    pendencia: str = ""
    # Proposta que o "Concluir cotação" aceita junto (`cotacoes.proposta_apta`).
    apta: bool = False


class Destinatario(BaseModel):
    """A quem o relatório se destina (0041) — é o que decide o timbrado.

    `secretaria`: uma secretaria do município (sai com o timbrado dela, ou o
    do município); `externo`: outro órgão (sai sem timbrado); `nenhum`:
    pesquisa anterior à escolha (segue o vínculo de quem emite)."""

    tipo: Literal["secretaria", "externo", "nenhum"]
    secretaria_id: str | None = None
    nome: str = ""


class OrgaoDoMunicipio(BaseModel):
    id: str
    nome: str
    # A prefeitura (identidade padrão do município).
    padrao: bool
    # A secretaria de quem pergunta — o destinatário sugerido na criação.
    vinculo: bool


class Pesquisa(ResumoPesquisa):
    data_base: str | None
    responsavel: str
    local_referencia: str
    processo_id: str | None
    versao: int
    criado_em: str
    destinatario: Destinatario = Destinatario(tipo="nenhum")
    # Quem pergunta pode alterar a pesquisa: o autor ou o administrador —
    # espelha `pode_escrever_pesquisa_preco` (0021). Só decide o que a tela
    # oferece; quem recusa a escrita continua sendo a API e o RLS.
    pode_alterar: bool = False
    itens: list[Item]


class RegistroOriginal(BaseModel):
    """O item exato e o resultado da fonte oficial que deram origem ao preço
    (`links.registro_original`): o que "Consultar registro original" mostra."""

    fonte: str
    numero_controle: str
    numero_item: int | None
    descricao: str
    unidade: str
    quantidade: Valor | None
    valor_unitario: Valor | None
    valor_total: Valor | None
    fornecedor: str
    data_resultado: str
    # a página oficial (a contratação, quando o portal não tem página por
    # item) e o dado oficial exato do resultado; só links oficiais
    pagina_url: str | None
    pagina_rotulo: str
    dados_url: str | None


class Referencia(BaseModel):
    id: str
    fonte: str
    fonte_tipo: str
    natureza_valor: str
    status: str
    descricao_original: str
    unidade_original: str | None
    valor_unitario_original: Valor | None
    unidade_normalizada: str | None
    valor_unitario_normalizado: Valor | None
    orgao: str | None
    uf: str | None
    municipio: str | None
    fornecedor: str | None
    data_compra: str | None
    data_resultado: str | None
    coletado_em: str
    motivos: list[str]
    link_contratacao: str | None
    rotulo_contratacao: str
    link_fonte: str | None
    identificacao: str
    # ORIGEM (portal em que a compra aconteceu) e CANAL (por onde o preço
    # foi lido), separados: "Origem Licitanet · Coleta via PNCP". Vazios
    # quando a fonte não declara origem (`portais.atribuir`).
    origem: str = ""
    canal: str = ""
    rotulo_origem: str = ""
    # Classe de equivalência com o item (`src.precos.equivalencia`): "mesmo
    # item", "equivalente comprovado", "similar para revisão" ou
    # "incompatível", com o comparativo dos atributos essenciais. Vazios
    # quando o item não tem atributo quantificável a comprovar.
    equivalencia: str = ""
    equivalencia_detalhe: str = ""
    registro_original: RegistroOriginal | None = None


class PaginaDePesquisas(BaseModel):
    itens: list[ResumoPesquisa]
    proximo_cursor: str | None


# ---------------------------------------------------------------------------
# Tradução
# ---------------------------------------------------------------------------
def _decimal(valor) -> Decimal | None:
    if valor is None or valor == "":
        return None
    if isinstance(valor, float):
        # Não deveria chegar aqui (o cliente lê com decimal=True). Se
        # chegar, é defeito de quem chamou: falha alto em vez de arredondar.
        raise TypeError("dinheiro chegou como float")
    return Decimal(str(valor))


def valor_monetario(valor) -> Valor | None:
    d = _decimal(valor)
    if d is None:
        return None
    return Valor(valor=format(d, "f"), exibicao=estatistica.brl(d))


def valor_quantidade(valor) -> Valor | None:
    """Quantidade sem arredondar: "1.500" para 1500.0000, "2,5" para 2.5000."""
    d = _decimal(valor)
    if d is None:
        return None
    sinal, (inteiro, _, fracao) = ("-" if d < 0 else ""), format(abs(d), "f").partition(".")
    fracao = fracao.rstrip("0")
    grupos = []
    while inteiro:
        grupos.insert(0, inteiro[-3:])
        inteiro = inteiro[:-3]
    exibicao = sinal + (".".join(grupos) or "0") + (f",{fracao}" if fracao else "")
    return Valor(valor=format(d, "f"), exibicao=exibicao)


def _resumo(linha: dict) -> ResumoPesquisa:
    return ResumoPesquisa(
        id=str(linha["id"]), nome=linha.get("nome") or "",
        objeto=linha.get("objeto") or "", estado=linha.get("estado") or "",
        valor_global=valor_monetario(linha.get("valor_global")),
        soma_dos_itens=valor_monetario(linha.get("pesquisa_soma_dos_itens")),
        atualizado_em=str(linha.get("atualizado_em") or ""))


def _soma_dos_itens(itens: list[dict]) -> Valor | None:
    totais = [t for t in (_decimal(i.get("preco_total")) for i in itens) if t is not None]
    return valor_monetario(sum(totais, Decimal(0))) if totais else None


def _item(linha: dict, pendencia: str = "") -> Item:
    return Item(
        id=str(linha["id"]), numero=int(linha["numero"]),
        codigo=linha.get("codigo"), tipo_catalogo=linha.get("tipo_catalogo"),
        descricao=linha.get("descricao") or "", unidade=linha.get("unidade") or "",
        quantidade=valor_quantidade(linha.get("quantidade")),
        estado=linha.get("estado") or "", metodo=linha.get("metodo"),
        preco_estimado=valor_monetario(linha.get("preco_estimado")),
        preco_total=valor_monetario(linha.get("preco_total")),
        justificativa=linha.get("justificativa") or "",
        lote=linha.get("lote"), uf=linha.get("uf"),
        revisao=int(linha.get("revisao") or 1),
        revisao_cv=_revisao_cv(linha.get("barreira_cv")),
        pendencia=pendencia if pendencia in cotacoes.DESFECHOS else "",
        apta=cotacoes.proposta_apta(linha))


def _revisao_cv(gravado) -> RevisaoPorCV | None:
    """`estatisticas.barreira_cv` do item → contrato; só quando REPROVADA."""
    if not isinstance(gravado, dict) or gravado.get("aprovada", True):
        return None
    try:
        return RevisaoPorCV(
            motivo=str(gravado.get("motivo") or ""),
            cv=_texto(gravado.get("cv_exibicao")),
            limite=estatistica.pct(estatistica.CV_DISPERSAO, 0),
            quantidade=int(gravado.get("quantidade") or 0),
            sugeridas=int(gravado.get("novas") or 0),
            texto=str(gravado.get("texto") or "")[:500])
    except (TypeError, ValueError):
        return None


def _referencia(linha: dict) -> Referencia:
    vinculos = links.resolver(linha)
    motivos = linha.get("motivos") or []
    atribuicao = portais.atribuir(linha.get("fonte_id"), linha.get("bruto"))
    rotulo_eq, detalhe_eq = _equivalencia(linha.get("fatores"))
    return Referencia(
        equivalencia=rotulo_eq, equivalencia_detalhe=detalhe_eq,
        origem=atribuicao.origem if atribuicao else "",
        canal=atribuicao.canal if atribuicao else "",
        rotulo_origem=atribuicao.rotulo if atribuicao else "",
        id=str(linha["id"]),
        fonte=linha.get("fonte_nome") or vinculos.fonte_rotulo or str(linha.get("fonte_id") or ""),
        fonte_tipo=linha.get("fonte_tipo") or "outro",
        natureza_valor=linha.get("natureza_valor") or "outro",
        status=linha.get("status") or "candidate",
        descricao_original=linha.get("descricao_original") or "",
        unidade_original=linha.get("unidade_original"),
        valor_unitario_original=valor_monetario(linha.get("valor_unitario_original")),
        unidade_normalizada=linha.get("unidade_normalizada"),
        valor_unitario_normalizado=valor_monetario(linha.get("valor_unitario_normalizado")),
        orgao=linha.get("orgao"), uf=linha.get("uf"), municipio=linha.get("municipio"),
        fornecedor=linha.get("fornecedor"),
        data_compra=_texto(linha.get("data_compra")),
        data_resultado=_texto(linha.get("data_resultado")),
        coletado_em=str(linha.get("coletado_em") or ""),
        motivos=[str(m) for m in motivos if isinstance(m, (str, int))][:20],
        # Só o que passou por `links.seguro`: https e host oficial.
        link_contratacao=vinculos.contratacao_url,
        rotulo_contratacao=vinculos.contratacao_rotulo,
        link_fonte=links.seguro(vinculos.fonte_url),
        identificacao=vinculos.identificacao,
        registro_original=_registro_original(linha))


def _numero(valor) -> Decimal | None:
    """Número do bruto da fonte (JSON: pode vir float) → Decimal exato do texto."""
    if valor is None or valor == "" or isinstance(valor, bool):
        return None
    try:
        return Decimal(str(valor))
    except (ArithmeticError, ValueError):
        return None


def _registro_original(linha: dict) -> RegistroOriginal | None:
    try:
        dados = links.registro_original(linha)
    except Exception:  # noqa: BLE001 — sem registro, a referência segue
        return None
    if not dados:
        return None
    return RegistroOriginal(
        fonte=str(dados["fonte"])[:200], numero_controle=str(dados["numero_controle"])[:80],
        numero_item=dados["numero_item"], descricao=str(dados["descricao"])[:2000],
        unidade=str(dados["unidade"])[:80],
        quantidade=valor_quantidade(_numero(dados["quantidade"])),
        valor_unitario=valor_monetario(_numero(dados["valor_unitario"])),
        valor_total=valor_monetario(_numero(dados["valor_total"])),
        fornecedor=str(dados["fornecedor"])[:300],
        data_resultado=str(dados["data_resultado"])[:10],
        pagina_url=dados["pagina_url"], pagina_rotulo=str(dados["pagina_rotulo"])[:120],
        dados_url=dados["dados_url"])


def _equivalencia(fatores) -> tuple[str, str]:
    """O fator `equivalencia` gravado pelo matching → (rótulo, detalhe)."""
    from src.precos import equivalencia

    if not isinstance(fatores, list):
        return "", ""
    for fator in fatores:
        if isinstance(fator, dict) and fator.get("nome") == "equivalencia":
            texto = str(fator.get("explicacao") or "")[:500]
            rotulo = texto.split(" — ", 1)[0]
            if rotulo in equivalencia.ROTULO.values():
                return rotulo, texto
    return "", ""


def pode_alterar(eu: Identidade, linha: dict) -> bool:
    """Autor da pesquisa ou administrador do município (0021)."""
    if eu.papel == "admin":
        return True
    return str(linha.get("auth_user_id") or "") == str(eu.auth_user_id)


def destinatario_da_linha(linha: dict) -> Destinatario:
    secretaria = _texto(linha.get("destinatario_secretaria_id"))
    if secretaria:
        return Destinatario(tipo="secretaria", secretaria_id=secretaria)
    externo = " ".join(str(linha.get("destinatario_externo") or "").split())
    if externo:
        return Destinatario(tipo="externo", nome=externo)
    return Destinatario(tipo="nenhum")


def _texto(valor) -> str | None:
    return None if valor in (None, "") else str(valor)


def _cursor(linha: dict) -> str:
    bruto = json.dumps([linha["atualizado_em"], str(linha["id"])])
    return base64.urlsafe_b64encode(bruto.encode()).decode().rstrip("=")


def _ler_cursor(cursor: str) -> tuple[str, str]:
    try:
        bruto = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        momento, ident = json.loads(bruto)
        datetime.fromisoformat(momento)
        return momento, str(uuid.UUID(ident))
    except Exception:  # noqa: BLE001
        raise ErroApi(400, "INVALID_CURSOR", "Cursor inválido") from None


def _ok(resposta: RespostaRest) -> list:
    if resposta.status == 200 and isinstance(resposta.dados, list):
        return resposta.dados
    if resposta.codigo_pg == "42501" or resposta.status == 403:
        raise ErroApi(403, "FORBIDDEN", "Acesso negado")
    raise ErroApi(400, "BAD_REQUEST", "Requisição inválida")


# ---------------------------------------------------------------------------
# Referências: filtro e paginação no banco (pacote de 14/11/2026)
# ---------------------------------------------------------------------------
_SO_TEXTO = re.compile(r"[^0-9A-Za-zÀ-ÿ ]+")


def filtros_de_referencia(*, item_id: str, tenant_id: str, situacao=None,
                          fonte=None, uf=None, preco_min=None, preco_max=None,
                          desde=None, ate=None, q=None) -> list[tuple[str, str]]:
    """
    Parâmetros do PostgREST: tenant e item SEMPRE (o RLS decide de novo),
    depois os filtros — todos no banco, antes da paginação. O texto livre
    vira palavras sem curinga nem sintaxe do PostgREST (`*`, `,`, `()`).
    """
    p: list[tuple[str, str]] = [("item_id", f"eq.{item_id}"),
                                ("tenant_id", f"eq.{tenant_id}")]
    if situacao == "cesta":
        p.append(("status", f"in.({','.join(NA_CESTA)})"))
    elif situacao == "fora":
        p.append(("status", f"not.in.({','.join(NA_CESTA)})"))
    elif situacao == "atencao":
        p.append(("status", f"in.({','.join(EM_ATENCAO)})"))
    if fonte:
        p.append(("fonte_id", f"eq.{fonte}"))
    if uf:
        p.append(("uf", f"eq.{uf.upper()}"))
    if preco_min is not None:
        p.append(("valor_unitario_normalizado", f"gte.{preco_min}"))
    if preco_max is not None:
        p.append(("valor_unitario_normalizado", f"lte.{preco_max}"))
    # data da compra OU do resultado (quem a fonte tiver)
    datas = []
    if desde:
        datas.append(f"or(data_compra.gte.{desde.isoformat()},"
                     f"data_resultado.gte.{desde.isoformat()})")
    if ate:
        datas.append(f"or(data_compra.lte.{ate.isoformat()},"
                     f"data_resultado.lte.{ate.isoformat()})")
    if datas:
        p.append(("and", f"({','.join(datas)})"))
    if q:
        for palavra in _SO_TEXTO.sub(" ", q).split()[:6]:
            if len(palavra) >= 2:
                p.append(("descricao_original", f"ilike.*{palavra}*"))
    return p


def _total_do_intervalo(content_range: str | None) -> int | None:
    """`0-19/1000` ou `*/0` → 1000 / 0; ausente ou `*` → None."""
    if not content_range or "/" not in content_range:
        return None
    total = content_range.rsplit("/", 1)[1]
    return int(total) if total.isdigit() else None


class ContagemPorFonte(BaseModel):
    id: str
    nome: str
    quantidade: int


class ContagemPorUf(BaseModel):
    uf: str
    quantidade: int


class AgregadosDasReferencias(BaseModel):
    total: int
    na_cesta: int
    fora: int
    em_atencao: int
    fontes: list[ContagemPorFonte]
    # Mapa (RF-08): UF do ÓRGÃO COMPRADOR; métrica = quantidade de
    # referências. Sem UF não é "inventado": conta em `sem_uf`.
    base_geografica: Literal["uf_orgao"] = "uf_orgao"
    metrica: Literal["quantidade"] = "quantidade"
    ufs: list[ContagemPorUf]
    sem_uf: int
    preco_min: Valor | None
    preco_max: Valor | None
    truncado: bool


def agregar_referencias(linhas: list[dict]) -> AgregadosDasReferencias:
    fontes: dict[str, list] = {}
    ufs: dict[str, int] = {}
    na_cesta = em_atencao = sem_uf = 0
    precos: list[Decimal] = []
    for l in linhas:
        status = str(l.get("status") or "")
        na_cesta += status in NA_CESTA
        em_atencao += status in EM_ATENCAO
        chave = str(l.get("fonte_id") or "")
        fontes.setdefault(chave, [str(l.get("fonte_nome") or chave), 0])[1] += 1
        uf = str(l.get("uf") or "").strip().upper()
        if len(uf) == 2 and uf.isalpha():
            ufs[uf] = ufs.get(uf, 0) + 1
        else:
            sem_uf += 1
        valor = l.get("valor_unitario_normalizado")
        if valor is not None:
            precos.append(Decimal(str(valor)))
    return AgregadosDasReferencias(
        total=len(linhas), na_cesta=na_cesta, fora=len(linhas) - na_cesta,
        em_atencao=em_atencao,
        fontes=[ContagemPorFonte(id=k, nome=v[0], quantidade=v[1])
                for k, v in sorted(fontes.items(), key=lambda kv: (-kv[1][1], kv[1][0]))],
        ufs=[ContagemPorUf(uf=k, quantidade=v) for k, v in sorted(ufs.items())],
        sem_uf=sem_uf,
        preco_min=valor_monetario(min(precos)) if precos else None,
        preco_max=valor_monetario(max(precos)) if precos else None,
        truncado=len(linhas) >= LIMITE_AGREGADOS)


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------
def exigir_precos_habilitado(request: Request) -> None:
    if not request.app.state.config.precos_habilitado:
        # 404, não 403: com a flag desligada a rota "não existe" para o
        # cliente, e nada se revela sobre o módulo.
        raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")


def rotas() -> APIRouter:
    r = APIRouter(prefix="/precos", tags=["precos"],
                  dependencies=[Depends(exigir_precos_habilitado)])

    def _rest(request: Request) -> ClienteRest:
        rest = getattr(request.app.state, "rest", None)
        if rest is None:
            raise ErroApi(503, "AUTH_UNAVAILABLE", "Autenticação indisponível neste ambiente")
        return rest

    def _obter_pesquisa(rest: ClienteRest, eu: Identidade, pesquisa_id: str) -> dict:
        linhas = _ok(rest.requisitar(eu.token, "GET", TABELA_PESQUISAS, decimal=True, params={
            "select": _COLUNAS_PESQUISA, "id": f"eq.{pesquisa_id}",
            "tenant_id": f"eq.{eu.tenant_id}", "limit": "1"}))
        if not linhas:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")
        return linhas[0]

    @r.get("/pesquisas", response_model=PaginaDePesquisas)
    def listar(request: Request,
               limit: int = Query(20, ge=1, le=100),
               cursor: str | None = Query(None, max_length=512),
               arquivadas: bool = Query(False),
               eu: Identidade = Depends(exigir_identidade)) -> PaginaDePesquisas:
        params: list[tuple[str, str]] = [
            # `pesquisa_soma_dos_itens`: campo calculado (20261231120000), a
            # soma que a página mostra — a lista não a contradiz (QA-08).
            ("select", "id,nome,objeto,estado,valor_global,atualizado_em,pesquisa_soma_dos_itens"),
            ("tenant_id", f"eq.{eu.tenant_id}"),
            ("order", "atualizado_em.desc,id.desc"), ("limit", str(limit + 1))]
        if not arquivadas:
            params.append(("estado", "neq.archived"))
        if cursor:
            momento, ident = _ler_cursor(cursor)
            params.append(("or", f'(atualizado_em.lt."{momento}",'
                                  f'and(atualizado_em.eq."{momento}",id.lt.{ident}))'))
        linhas = _ok(_rest(request).requisitar(eu.token, "GET", TABELA_PESQUISAS,
                                               params=params, decimal=True))
        proximo = _cursor(linhas[limit - 1]) if len(linhas) > limit else None
        return PaginaDePesquisas(itens=[_resumo(l) for l in linhas[:limit]],
                                 proximo_cursor=proximo)

    @r.get("/orgaos-destinatarios", response_model=list[OrgaoDoMunicipio])
    def orgaos_destinatarios(request: Request,
                             eu: Identidade = Depends(exigir_identidade)
                             ) -> list[OrgaoDoMunicipio]:
        """A prefeitura e as secretarias do município, para escolher a quem o
        relatório se destina. Só id e nome: o timbrado (base64) não viaja."""
        linhas = _ok(_rest(request).requisitar(eu.token, "GET", "secretarias", params={
            "select": "id,nome,padrao", "tenant_id": f"eq.{eu.tenant_id}",
            "ativo": "is.true", "order": "padrao.desc,nome.asc", "limit": "200"}))
        return [OrgaoDoMunicipio(id=str(l["id"]), nome=str(l.get("nome") or ""),
                                 padrao=bool(l.get("padrao")),
                                 vinculo=bool(eu.secretaria_id)
                                 and str(l["id"]) == str(eu.secretaria_id))
                for l in linhas]

    @r.get("/pesquisas/{pesquisa_id}", response_model=Pesquisa,
           responses={404: {"description": "Inexistente ou fora do seu acesso"}})
    def consultar(pesquisa_id: uuid.UUID, request: Request,
                  eu: Identidade = Depends(exigir_identidade)) -> Pesquisa:
        rest = _rest(request)
        linha = _obter_pesquisa(rest, eu, str(pesquisa_id))
        # o desfecho da última busca de cada item (trilha), para a lista
        # mostrar propostas e pendências; trilha ilegível não derruba a tela
        buscas = rest.requisitar(eu.token, "GET", TABELA_EVENTOS, params={
            "select": "item_id,criado_em,desfecho:payload->>desfecho",
            "pesquisa_id": f"eq.{pesquisa_id}", "tenant_id": f"eq.{eu.tenant_id}",
            "tipo": "in.(busca_concluida,busca_falhou)", "order": "criado_em.desc",
            "limit": "5000"})
        desfechos = {item: str(l.get("desfecho") or "") for item, l in
                     execucao.ultima_busca_por_item(buscas.dados or []).items()} \
            if buscas.status == 200 else {}
        itens = _ok(rest.requisitar(eu.token, "GET", TABELA_ITENS, decimal=True, params={
            "select": _COLUNAS_ITEM_COM_CV, "pesquisa_id": f"eq.{pesquisa_id}",
            "tenant_id": f"eq.{eu.tenant_id}", "order": "numero.asc",
            # Item retirado da cotação (0029) não some do banco — a 0021
            # não concede DELETE — mas sai da leitura, como no domínio
            # (`cotacoes.py`): mostrá-lo faria a soma divergir do total.
            "removido_em": "is.null",
            "limit": str(LIMITE_ITENS)}))
        resumo = _resumo(linha)
        return Pesquisa(
            **resumo.model_dump(exclude={"soma_dos_itens"}), data_base=_texto(linha.get("data_base")),
            responsavel=linha.get("responsavel") or "",
            local_referencia=linha.get("local_referencia") or "",
            processo_id=_texto(linha.get("processo_id")),
            versao=int(linha.get("versao") or 1),
            criado_em=str(linha.get("criado_em") or ""),
            destinatario=destinatario_da_linha(linha),
            pode_alterar=pode_alterar(eu, linha),
            soma_dos_itens=_soma_dos_itens(itens),
            itens=[_item(i, desfechos.get(str(i["id"]), "")) for i in itens])

    def _item_da_pesquisa(rest: ClienteRest, eu: Identidade, pesquisa_id, item_id) -> None:
        # O item precisa ser DESTA pesquisa: sem isto, um id de item de
        # outra pesquisa do mesmo órgão passaria pela URL de qualquer uma.
        dono = _ok(rest.requisitar(eu.token, "GET", TABELA_ITENS, params={
            "select": "id", "id": f"eq.{item_id}", "pesquisa_id": f"eq.{pesquisa_id}",
            "tenant_id": f"eq.{eu.tenant_id}", "removido_em": "is.null", "limit": "1"}))
        if not dono:
            raise ErroApi(404, "NOT_FOUND", "Recurso não encontrado")

    @r.get("/pesquisas/{pesquisa_id}/itens/{item_id}/referencias",
           response_model=list[Referencia],
           responses={404: {"description": "Inexistente ou fora do seu acesso"},
                      422: {"description": "Página, tamanho ou filtro inválido"}})
    def referencias(pesquisa_id: uuid.UUID, item_id: uuid.UUID, request: Request,
                    response: Response,
                    pagina: int | None = Query(None, ge=1, le=100_000),
                    por_pagina: int = Query(TAMANHO_PADRAO),
                    situacao: Literal["cesta", "fora", "atencao"] | None = Query(None),
                    fonte: str | None = Query(None, max_length=60, pattern=r"^[A-Za-z0-9_.-]+$"),
                    uf: str | None = Query(None, pattern=r"^[A-Za-z]{2}$"),
                    preco_min: Decimal | None = Query(None, ge=0, le=10**12),
                    preco_max: Decimal | None = Query(None, ge=0, le=10**12),
                    desde: date | None = Query(None),
                    ate: date | None = Query(None),
                    q: str | None = Query(None, max_length=120),
                    ordem: Literal["valor_asc", "valor_desc", "data_desc"] = Query("valor_asc"),
                    eu: Identidade = Depends(exigir_identidade)) -> list[Referencia]:
        """
        Referências do item, filtradas e paginadas NO BANCO (pacote de
        14/11/2026, RF-06/RF-07): o filtro vem antes da paginação, a ordem
        desempata pelo id e o total do conjunto filtrado sai em
        `X-Total-Count`. Sem `pagina`, a leitura antiga (até 500) continua
        igual para quem já a usa.
        """
        if por_pagina not in TAMANHOS_DE_PAGINA:
            raise ErroApi(422, "BAD_REQUEST",
                          f"por_pagina deve ser um de {sorted(TAMANHOS_DE_PAGINA)}")
        if preco_min is not None and preco_max is not None and preco_min > preco_max:
            raise ErroApi(422, "BAD_REQUEST", "preco_min maior que preco_max")
        if desde and ate and desde > ate:
            raise ErroApi(422, "BAD_REQUEST", "desde depois de ate")
        rest = _rest(request)
        _item_da_pesquisa(rest, eu, pesquisa_id, item_id)
        params = filtros_de_referencia(
            item_id=str(item_id), tenant_id=str(eu.tenant_id), situacao=situacao,
            fonte=fonte, uf=uf, preco_min=preco_min, preco_max=preco_max,
            desde=desde, ate=ate, q=q)
        params += [("select", _COLUNAS_REFERENCIA), ("order", ORDENS[ordem])]
        if pagina is None:
            params.append(("limit", str(LIMITE_REFERENCIAS)))
        else:
            params += [("limit", str(por_pagina)),
                       ("offset", str((pagina - 1) * por_pagina))]
        resposta = rest.requisitar(eu.token, "GET", TABELA_REFERENCIAS, decimal=True,
                                   params=params, prefer="count=exact")
        # 206: página de um conjunto maior; 416: página além do fim (vazia)
        linhas = ((resposta.dados if isinstance(resposta.dados, list) else [])
                  if resposta.status in (206, 416) else _ok(resposta))
        total = _total_do_intervalo(resposta.cabecalhos.get("content-range"))
        if total is not None:
            response.headers["X-Total-Count"] = str(total)
        return [_referencia(l) for l in linhas]

    @r.get("/pesquisas/{pesquisa_id}/itens/{item_id}/referencias/agregados",
           response_model=AgregadosDasReferencias,
           responses={404: {"description": "Inexistente ou fora do seu acesso"}})
    def agregados(pesquisa_id: uuid.UUID, item_id: uuid.UUID, request: Request,
                  eu: Identidade = Depends(exigir_identidade)) -> AgregadosDasReferencias:
        """
        Contadores, opções de filtro e contagem por UF (o modo Mapa) de
        TODAS as referências do item — leitura enxuta (sem `bruto`), pelo
        JWT do usuário. A UF é a do ÓRGÃO COMPRADOR; sem UF conta à parte.
        """
        rest = _rest(request)
        _item_da_pesquisa(rest, eu, pesquisa_id, item_id)
        linhas = _ok(rest.requisitar(eu.token, "GET", TABELA_REFERENCIAS, decimal=True, params={
            "select": "status,fonte_id,fonte_nome,uf,valor_unitario_normalizado",
            "item_id": f"eq.{item_id}", "tenant_id": f"eq.{eu.tenant_id}",
            "order": "id.asc", "limit": str(LIMITE_AGREGADOS)}))
        return agregar_referencias(linhas)

    return r

