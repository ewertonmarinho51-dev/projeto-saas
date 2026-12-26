"""
Apresentação comercial — o conteúdo vendido, provado dos dois lados.

O defeito (pacote de engenharia 2.0): `unidades.fator_de_conversao`
devolvia fator 1 quando a sigla da fonte e a do item eram a mesma
embalagem ("PCT" e "PACOTE") e a fonte não informava a capacidade. Três
pacotes de 100 folhas a R$ 10,00 viravam R$ 10,00 "por pacote de 500",
com CV de 2% — preço cinco vezes menor, estatística perfeita.

Regra: quando o pedido declara o conteúdo da apresentação (500 folhas,
100 unidades), a referência só entra com o conteúdo da FONTE provado na
mesma dimensão, e a política do pedido decide o que fazer com a
diferença:

* `exata` — a apresentação é requisito: conteúdo diferente demonstrado
  pelo texto ou pelo campo é VETO; conteúdo não informado é revisão;
* `conversivel` — a conversão é admitida com prova quantitativa: campo
  estruturado (`capacidadeUnidadeFornecimento`) ou trecho de texto quando
  a política homologa a extração textual; sem prova, revisão;
* `indefinida` (padrão, quando o pedido não decidiu) — mudança material
  vai para revisão; conteúdo igual segue direto.

Campo e texto divergentes (capacidade 500, texto "pacote de 100") são
revisão: não há preferência silenciosa por um dos dois. Siglas iguais
("UN" e "UNIDADE") não provam conteúdo igual. "Rende" e "equivale a" não
provam o conteúdo vendido.

O fator é orientado: `f = conteúdo_origem / conteúdo_destino` e
`p_destino = p_origem / f`. Nenhum fator prova, por si, que o produto
atende ao requisito — isso é da equivalência (`requisitos`).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

VERSAO = "2026-12-17.apresentacao.1"

EXATA = "exata"
CONVERSIVEL = "conversivel"
INDEFINIDA = "indefinida"
POLITICAS = (EXATA, CONVERSIVEL, INDEFINIDA)

DIRETA = "direta"
CONVERTER = "converter"
REVISAO = "revisao"
VETO = "veto"

# contagem interna da apresentação (o que a embalagem contém)
_CONTAGEM = re.compile(
    r"(?<![\w.,])(\d{1,6}(?:[.,]\d+)?)\s*"
    r"(FOLHAS|FOLHA|FLS|FL|UNIDADES|UNIDADE|UNID|UNDS|UND|UNS|UN|PECAS|PECA|"
    r"PCS|FRASCOS|SACHES|SACHETS|ROLOS|CAPSULAS|COMPRIMIDOS)(?![\w])")
_DIMENSAO = {"FOLHAS": "folhas", "FOLHA": "folhas", "FLS": "folhas",
             "FL": "folhas"}
# trecho que fala de rendimento/equivalência não prova o conteúdo vendido
_RENDIMENTO = re.compile(r"(RENDE|RENDIMENTO|EQUIVALE\w*|SUFICIENTE PARA|"
                         r"PARA PREPARAR|DILUI\w*)[^,;.]*")


def _norm(texto) -> str:
    base = unicodedata.normalize("NFKD", str(texto or "").upper())
    return "".join(c for c in base if not unicodedata.combining(c))


@dataclass(frozen=True)
class Conteudo:
    """Quantos itens a apresentação contém, e de onde veio a prova."""

    valor: Decimal
    dimensao: str           # "folhas" | "unidades"
    prova: str              # "campo" | "texto"
    trecho: str = ""

    def para_registro(self) -> dict:
        return {"valor": format(self.valor, "f"), "dimensao": self.dimensao,
                "prova": self.prova, "trecho": self.trecho}


# Produto em que "100 FLS" é o que ele FAZ ou É, não o que vem na
# embalagem: capacidade do grampeador, folhas do caderno. Quem confere é
# `especificacao._contagem`. Em 22/12/2026 o grampeador "capacidade: 100"
# caía aqui como "não informa o conteúdo da apresentação (100 folhas)".
_FOLHA_E_ATRIBUTO = frozenset({
    "GRAMPEADOR", "PERFURADOR", "FURADOR", "ESPIRAL", "CADERNO", "LIVRO", "PASTA",
    "AGENDA", "EXTRATOR", "FICHARIO", "ENCADERNADORA", "FRAGMENTADORA"})


def _folha_e_atributo(pedido: str) -> bool:
    """Só dispensa a conferência daqui quando a de lá acontece: a contagem
    lê o NOME do item. Capacidade escrita só na especificação continua
    conferida aqui, como sempre foi (24/12/2026: perfurador de 20 folhas
    concorria ao item de 100). No espiral quem define é o diâmetro, e o
    pacote tem conferência própria (`estatistica._barreira_de_conteudo`)."""
    from . import especificacao

    nome = especificacao.nome_do_item(_norm(pedido))
    produto = especificacao.singular(especificacao._cabeca(nome))
    return produto in _FOLHA_E_ATRIBUTO and (
        produto == "ESPIRAL" or especificacao.le_folhas(nome))


def conteudo_do_texto(texto: str | None, *, folhas: bool = True) -> Conteudo | None:
    """O conteúdo declarado no texto ("PACOTE DE 100 FOLHAS"), ou `None`.

    Ignora o que vem depois de "rende"/"equivale a": rendimento não é o
    conteúdo vendido. Dois conteúdos diferentes no mesmo texto não provam
    nenhum dos dois — `None`."""
    limpo = _RENDIMENTO.sub(" ", _norm(texto))
    achados = {}
    trechos = {}
    for numero, sigla in _CONTAGEM.findall(limpo):
        if "," in numero and "." in numero:
            continue
        valor = Decimal(numero.replace(",", "."))
        if valor <= 0:
            continue
        dimensao = _DIMENSAO.get(sigla, "unidades")
        if dimensao == "folhas" and not folhas:
            continue
        achados.setdefault(dimensao, set()).add(valor)
        trechos.setdefault(dimensao, f"{numero} {sigla}")
    for dimensao in ("folhas", "unidades"):
        valores = achados.get(dimensao)
        if valores and len(valores) == 1:
            return Conteudo(next(iter(valores)), dimensao, "texto",
                            trechos[dimensao])
    return None


@dataclass(frozen=True)
class Decisao:
    decisao: str                        # DIRETA | CONVERTER | REVISAO | VETO
    politica: str
    fator: Decimal | None = None        # conteúdo_origem / conteúdo_destino
    origem: Conteudo | None = None
    destino: Conteudo | None = None
    motivo: str = ""

    @property
    def admite_preco(self) -> bool:
        return self.decisao in (DIRETA, CONVERTER)

    def preco_no_destino(self, preco_origem: Decimal) -> Decimal | None:
        if not self.admite_preco or self.fator is None:
            return None
        return preco_origem / self.fator

    def para_registro(self) -> dict:
        return {"versao": VERSAO, "decisao": self.decisao,
                "politica": self.politica,
                "fator": None if self.fator is None else format(self.fator, "f"),
                "origem": None if self.origem is None else self.origem.para_registro(),
                "destino": (None if self.destino is None
                            else self.destino.para_registro()),
                "motivo": self.motivo}


def _politica(valor) -> str:
    valor = str(valor or "").strip().lower()
    return valor if valor in POLITICAS else INDEFINIDA


def _exibir(c: Conteudo) -> str:
    numero = format(c.valor.normalize(), "f")
    return f"{numero} {c.dimensao}"


def avaliar(*, pedido: str, descricao_fonte: str,
            capacidade: Decimal | None, politica: str | None,
            prova_textual_homologada: bool = False) -> Decisao | None:
    """
    A decisão sobre a apresentação, ou `None` quando o pedido não declara
    conteúdo (aí não há requisito de apresentação a provar e a unidade
    simples segue a conversão de grandeza de sempre).
    """
    politica = _politica(politica)
    folhas = not _folha_e_atributo(pedido)
    destino = conteudo_do_texto(pedido, folhas=folhas)
    if destino is None:
        return None
    do_texto = conteudo_do_texto(descricao_fonte, folhas=folhas)
    if do_texto is not None and do_texto.dimensao != destino.dimensao:
        do_texto = None
    do_campo = None
    if capacidade is not None and capacidade > 0:
        do_campo = Conteudo(Decimal(capacidade), destino.dimensao, "campo",
                            f"capacidade informada {format(Decimal(capacidade).normalize(), 'f')}")

    def decisao(tipo, motivo, origem=None, fator=None):
        return Decisao(tipo, politica, fator, origem, destino, motivo)

    if do_campo is not None and do_texto is not None \
            and do_campo.valor != do_texto.valor:
        return decisao(REVISAO,
                       f"a fonte se contradiz: o campo informa {_exibir(do_campo)} "
                       f"e o texto diz {_exibir(do_texto)} — conferir antes de usar",
                       do_campo)
    origem = do_campo or do_texto
    if origem is None:
        return decisao(REVISAO,
                       "a fonte não informa o conteúdo da apresentação "
                       f"(o pedido exige {_exibir(destino)}) — omissão material, "
                       "requer conferência")
    if origem.valor == destino.valor:
        return decisao(DIRETA, f"mesma apresentação: {_exibir(origem)}",
                       origem, Decimal(1))
    diferenca = (f"{_exibir(origem)} na fonte, {_exibir(destino)} no pedido")
    if politica == EXATA:
        return decisao(VETO, f"apresentação exata exigida: {diferenca}", origem)
    if politica == INDEFINIDA:
        return decisao(REVISAO,
                       f"apresentação diferente ({diferenca}) e o pedido não "
                       "decidiu se admite conversão — requer decisão", origem)
    if origem.prova == "texto" and not prova_textual_homologada:
        return decisao(REVISAO,
                       f"conversão admitida, mas o conteúdo da fonte só consta do "
                       f"texto ({origem.trecho}) e a política não homologa essa "
                       "prova — requer conferência", origem)
    fator = origem.valor / destino.valor
    return decisao(CONVERTER,
                   f"conversão autorizada: {diferenca}, fator "
                   f"{format(fator.normalize(), 'f')}", origem, fator)


# ---------------------------------------------------------------------------
# Preço na unidade de destino a partir da linha comercial
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PrecoNormalizado:
    valor: Decimal | None
    motivo: str = ""


def preco_no_destino(*, embalagens: Decimal | int | None,
                     conteudo_por_embalagem: Decimal | int | None,
                     conversao_autorizada: bool,
                     preco_total: Decimal | None = None,
                     preco_por_embalagem: Decimal | None = None,
                     indice: Decimal | None = None,
                     frete_por_unidade: Decimal | None = None,
                     frete_incluso: bool = False) -> PrecoNormalizado:
    """
    Preço por unidade de destino a partir da linha comercial.

    Total divisível vira preço por embalagem UMA vez (`total / embalagens`);
    o preço por embalagem vira preço por unidade pelo conteúdo. Quantidade
    da linha não é capacidade: um preço já unitário não se divide pela
    quantidade comprada. O ajuste temporal (`indice`) e o frete por
    unidade entram uma vez, nessa ordem, na unidade de destino. Frete
    somado a preço que já o inclui é sobreposição — retém.
    """
    if not conversao_autorizada:
        return PrecoNormalizado(None, "conversão não autorizada")
    if frete_incluso and frete_por_unidade:
        return PrecoNormalizado(None, "frete já incluso no preço e frete "
                                "avulso informado — sobreposição, retém")
    conteudo = Decimal(conteudo_por_embalagem or 0)
    if conteudo <= 0:
        return PrecoNormalizado(None, "conteúdo por embalagem não informado")
    if preco_total is not None and preco_por_embalagem is not None:
        return PrecoNormalizado(None, "total e preço por embalagem ao mesmo "
                                "tempo — informe um só")
    if preco_total is not None:
        qtd = Decimal(embalagens or 0)
        if qtd <= 0 or preco_total <= 0:
            return PrecoNormalizado(None, "total sem quantidade de embalagens")
        por_embalagem = Decimal(preco_total) / qtd
    elif preco_por_embalagem is not None and preco_por_embalagem > 0:
        por_embalagem = Decimal(preco_por_embalagem)
    else:
        return PrecoNormalizado(None, "preço ausente ou não positivo")
    valor = por_embalagem / conteudo
    if indice is not None:
        if indice <= 0:
            return PrecoNormalizado(None, "índice de ajuste não positivo")
        valor = valor * Decimal(indice)
    if frete_por_unidade:
        valor = valor + Decimal(frete_por_unidade)
    return PrecoNormalizado(valor)
