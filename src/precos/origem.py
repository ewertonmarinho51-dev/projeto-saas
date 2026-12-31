"""
Origem atômica do preço — UMA decisão para valor, campo e natureza.

O defeito que motivou este módulo (pacote de engenharia 2.0, 16/12/2026):
o adapter de itens do Compras.gov escolhia a NATUREZA por um teste
(`homologado is not None`) e o VALOR por outro (`homologado or estimado`).
`Decimal("0")` é falso em Python, então um resultado homologado de zero
virava "R$ 10,00 homologado" — o valor da estimativa com o rótulo do
resultado. Duas decisões sobre o mesmo número divergiram em silêncio.

Aqui a leitura é uma só e devolve, junto, o valor utilizável, o campo de
onde ele saiu, a natureza, a situação da leitura e os motivos. Quem
consome a decisão não reinterpreta nada.

Regras (tabela "Seleção atômica do valor" do pacote):

* ausente, nulo ou branco → resultado indisponível; a estimativa, quando
  há, fica em evidência separada e NUNCA ocupa o lugar do resultado;
* zero (numérico ou textual), negativo, booleano, malformado ou não
  finito → valor original e motivo registrados, nenhum preço;
* vírgula decimal simples ("10,10") é aceita; separadores ambíguos
  ("1.234,56", "1,234.56", "1.2.3") são recusados;
* resultado positivo em conflito com o próprio registro (sem resultado
  declarado, quantidade do resultado nula) → conflito preservado, sem
  inclusão automática;
* a conversão para `Decimal` nunca passa por ponto flutuante binário.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from .modelo import NaturezaValor

VERSAO = "2026-12-17.origem.1"

# situação da leitura de um campo financeiro
VALIDO = "valido"
AUSENTE = "ausente"          # a chave não veio
NULO = "nulo"                # veio null
BRANCO = "branco"            # texto vazio ou só espaços
ZERO = "zero"
NEGATIVO = "negativo"
BOOLEANO = "booleano"
MALFORMADO = "malformado"
NAO_FINITO = "nao_finito"
AMBIGUO = "ambiguo"          # separadores de milhar/decimal indecidíveis

INDISPONIVEIS = frozenset({AUSENTE, NULO, BRANCO})

_PONTO = re.compile(r"[+-]?\d+(?:\.\d+)?")
_VIRGULA = re.compile(r"[+-]?\d+,\d+")
_NAO_FINITOS = frozenset({"nan", "+nan", "-nan", "snan", "inf", "+inf", "-inf",
                          "infinity", "+infinity", "-infinity"})


@dataclass(frozen=True)
class Leitura:
    """O que um campo financeiro disse, e se o número serve."""

    situacao: str
    valor: Decimal | None = None      # só quando `situacao == VALIDO`
    original: str | None = None       # o texto exato recebido (auditoria)

    @property
    def valida(self) -> bool:
        return self.situacao == VALIDO

    def para_registro(self) -> dict:
        return {"situacao": self.situacao, "original": self.original,
                "valor": None if self.valor is None else format(self.valor, "f")}


def _original(valor: Any) -> str:
    if isinstance(valor, bool):
        return "true" if valor else "false"
    return str(valor)


def ler_decimal(registro: dict | None, campo: str) -> Leitura:
    """
    Lê `registro[campo]` como número positivo, sem coerção.

    Distingue chave ausente de valor nulo: a diferença importa para a
    trilha ("a fonte não informou" × "a fonte informou que não há").
    """
    if not isinstance(registro, dict) or campo not in registro:
        return Leitura(AUSENTE)
    return ler_valor(registro[campo])


def ler_valor(valor: Any) -> Leitura:
    """Lê um valor já extraído. Ver `ler_decimal`."""
    if valor is None:
        return Leitura(NULO)
    original = _original(valor)
    if isinstance(valor, bool):
        # bool é subclasse de int: True viraria 1 sem esta guarda
        return Leitura(BOOLEANO, original=original)
    if isinstance(valor, int):
        numero = Decimal(valor)
    elif isinstance(valor, float):
        if not math.isfinite(valor):
            return Leitura(NAO_FINITO, original=original)
        # repr do float é a menor representação que volta ao mesmo float:
        # 10.1 → "10.1", sem o erro binário de Decimal(10.1)
        numero = Decimal(repr(valor))
    elif isinstance(valor, Decimal):
        if not valor.is_finite():
            return Leitura(NAO_FINITO, original=original)
        numero = valor
    elif isinstance(valor, str):
        texto = valor.strip()
        if not texto:
            return Leitura(BRANCO, original=original)
        if texto.lower() in _NAO_FINITOS:
            return Leitura(NAO_FINITO, original=original)
        if _PONTO.fullmatch(texto):
            numero = Decimal(texto)
        elif _VIRGULA.fullmatch(texto):
            numero = Decimal(texto.replace(",", "."))
        elif re.fullmatch(r"[+-]?[\d.,]+", texto):
            return Leitura(AMBIGUO, original=original)
        else:
            return Leitura(MALFORMADO, original=original)
    else:
        return Leitura(MALFORMADO, original=original)
    try:
        if not numero.is_finite():
            return Leitura(NAO_FINITO, original=original)
    except InvalidOperation:          # pragma: no cover - defensivo
        return Leitura(MALFORMADO, original=original)
    if numero == 0:
        return Leitura(ZERO, original=original)
    if numero < 0:
        return Leitura(NEGATIVO, original=original)
    return Leitura(VALIDO, numero, original)


_ROTULO_SITUACAO = {
    AUSENTE: "não informado", NULO: "informado como nulo",
    BRANCO: "informado em branco", ZERO: "informado como zero",
    NEGATIVO: "negativo", BOOLEANO: "booleano, não numérico",
    MALFORMADO: "texto não numérico", NAO_FINITO: "não finito",
    AMBIGUO: "com separadores decimais ambíguos",
}

# desfecho da decisão
ADMISSIVEL = "admissivel"        # número utilizável, natureza registrada
INDISPONIVEL = "indisponivel"    # o resultado não veio (nada a usar)
INVALIDO = "invalido"            # veio, mas não é preço utilizável
CONFLITO = "conflito"            # o próprio registro se contradiz
ESTIMADO = "estimado"            # só a expectativa do órgão (não compõe sozinha)


@dataclass(frozen=True)
class DecisaoValor:
    """
    A decisão indivisível sobre o número de uma referência.

    `valor` é o que a cesta pode usar (ou mostrar, no caso da estimativa,
    cuja natureza a mantém fora da composição automática). `estimativa` é
    a evidência separada da expectativa do órgão, quando veio — guardada,
    nunca promovida a resultado.
    """

    desfecho: str
    natureza: NaturezaValor
    valor: Decimal | None = None
    campo: str | None = None
    estimativa: Decimal | None = None
    quantidade: Decimal | None = None
    campo_quantidade: str | None = None
    leituras: dict = field(default_factory=dict)
    motivos: tuple[str, ...] = ()

    @property
    def admissivel(self) -> bool:
        return self.desfecho == ADMISSIVEL

    def para_registro(self) -> dict:
        return {
            "versao": VERSAO, "desfecho": self.desfecho,
            "natureza": self.natureza.value,
            "valor": None if self.valor is None else format(self.valor, "f"),
            "campo": self.campo,
            "estimativa": (None if self.estimativa is None
                           else format(self.estimativa, "f")),
            "quantidade": (None if self.quantidade is None
                           else format(self.quantidade, "f")),
            "campo_quantidade": self.campo_quantidade,
            "leituras": {k: v.para_registro() for k, v in self.leituras.items()},
            "motivos": list(self.motivos),
        }


def _verdadeiro(valor: Any) -> bool | None:
    """`temResultado` chega como bool ou texto; `None` = não informado."""
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, str) and valor.strip().lower() in ("true", "false"):
        return valor.strip().lower() == "true"
    return None


def decidir_item_contratado(bruto: dict) -> DecisaoValor:
    """
    `2_consultarItensContratacoes_PNCP_14133` (Compras.gov): resultado
    homologado, estimativa do órgão e quantidades numa decisão só.
    """
    res = ler_decimal(bruto, "valorUnitarioResultado")
    est = ler_decimal(bruto, "valorUnitarioEstimado")
    qtd_res = ler_decimal(bruto, "quantidadeResultado")
    qtd = ler_decimal(bruto, "quantidade")
    tem_resultado = _verdadeiro(bruto.get("temResultado"))
    leituras = {"valorUnitarioResultado": res, "valorUnitarioEstimado": est,
                "quantidadeResultado": qtd_res, "quantidade": qtd}
    estimativa = est.valor if est.valida else None
    motivos: list[str] = []

    if res.valida:
        if tem_resultado is False:
            motivos.append(
                "o registro declara que não há resultado (temResultado = "
                f"false), mas traz valorUnitarioResultado {res.original} — "
                "conflito preservado, sem inclusão automática")
            return DecisaoValor(CONFLITO, NaturezaValor.OUTRO,
                                estimativa=estimativa, leituras=leituras,
                                motivos=tuple(motivos))
        if qtd_res.situacao not in (AUSENTE, VALIDO):
            # a quantidade do resultado existe e é zero/inválida: a
            # quantidade da contratação NÃO a substitui
            motivos.append(
                "quantidadeResultado "
                f"{_ROTULO_SITUACAO.get(qtd_res.situacao, qtd_res.situacao)} "
                f"({qtd_res.original}) com resultado homologado — conflito "
                "preservado; a quantidade estimada não a substitui")
            return DecisaoValor(CONFLITO, NaturezaValor.OUTRO,
                                estimativa=estimativa, leituras=leituras,
                                motivos=tuple(motivos))
        quantidade, campo_qtd = ((qtd_res.valor, "quantidadeResultado")
                                 if qtd_res.valida else (None, None))
        return DecisaoValor(ADMISSIVEL, NaturezaValor.HOMOLOGADO,
                            valor=res.valor, campo="valorUnitarioResultado",
                            estimativa=estimativa, quantidade=quantidade,
                            campo_quantidade=campo_qtd, leituras=leituras)

    if res.situacao not in INDISPONIVEIS:
        motivos.append(
            "valorUnitarioResultado "
            f"{_ROTULO_SITUACAO.get(res.situacao, res.situacao)} "
            f"({res.original}) — não é preço utilizável"
            + (" e a estimativa do órgão não o substitui"
               if estimativa is not None else ""))
        return DecisaoValor(INVALIDO, NaturezaValor.OUTRO,
                            estimativa=estimativa, leituras=leituras,
                            motivos=tuple(motivos))

    if est.valida:
        # Sem valor de resultado (ausente, nulo, branco): resta a
        # expectativa do órgão, ROTULADA como tal — natureza que nunca
        # compõe a cesta sozinha (o comportamento anterior, preservado).
        # Resultado declarado e não informado fica dito no motivo.
        motivos.append("preço ESTIMADO pelo órgão de origem — a contratação "
                       "ainda não tem resultado homologado")
        if tem_resultado is True:
            motivos.append(
                "resultado declarado sem valorUnitarioResultado "
                f"({_ROTULO_SITUACAO[res.situacao]}) — o preço do resultado "
                "está indisponível; a estimativa não o substitui")
        return DecisaoValor(
            ESTIMADO, NaturezaValor.ESTIMADO_ORIGEM, valor=est.valor,
            campo="valorUnitarioEstimado", estimativa=est.valor,
            quantidade=qtd.valor if qtd.valida else None,
            campo_quantidade="quantidade" if qtd.valida else None,
            leituras=leituras, motivos=tuple(motivos))
    return DecisaoValor(INDISPONIVEL, NaturezaValor.OUTRO, leituras=leituras,
                        motivos=("nem resultado nem estimativa utilizáveis",))


def decidir_preco_praticado(bruto: dict) -> DecisaoValor:
    """`1_consultarMaterial`/`3_consultarServico`: `precoUnitario` pago."""
    preco = ler_decimal(bruto, "precoUnitario")
    qtd = ler_decimal(bruto, "quantidade")
    leituras = {"precoUnitario": preco, "quantidade": qtd}
    if preco.valida:
        return DecisaoValor(ADMISSIVEL, NaturezaValor.PRATICADO,
                            valor=preco.valor, campo="precoUnitario",
                            quantidade=qtd.valor if qtd.valida else None,
                            campo_quantidade="quantidade" if qtd.valida else None,
                            leituras=leituras)
    desfecho = INDISPONIVEL if preco.situacao in INDISPONIVEIS else INVALIDO
    return DecisaoValor(
        desfecho, NaturezaValor.OUTRO, leituras=leituras,
        motivos=(f"precoUnitario "
                 f"{_ROTULO_SITUACAO.get(preco.situacao, preco.situacao)}"
                 + (f" ({preco.original})" if preco.original is not None else "")
                 + " — não é preço utilizável",))


# 27/12/2026: BLL e BNC mandam "0001-01-01T00:00:00" — a data VAZIA do sistema
# delas — em todo resultado vigente (situação "Informado", total coerente).
# Lida como cancelamento, recusava pregões inteiros.
_DATA_VAZIA = "0001-01-01"


def _cancelado(linha: dict) -> bool:
    data = str(linha.get("dataCancelamento") or "")
    return bool(data and not data.startswith(_DATA_VAZIA)) or "cancel" in str(
        linha.get("situacaoCompraItemResultadoNome") or "").lower()


def total_coerente(unitario: Decimal, quantidade: Decimal | None,
                   total: Decimal | None) -> bool:
    """unitário × quantidade = total, com tolerância de um centavo por
    unidade (mínimo R$ 0,05) para o arredondamento da plataforma."""
    if quantidade is None or total is None or quantidade <= 0:
        return False
    return abs(unitario * quantidade - total) <= max(
        Decimal("0.05"), quantidade * Decimal("0.01"))


def decidir_resultado_pncp(item: dict, linha: dict) -> DecisaoValor:
    """
    Resultado de item do PNCP (`/itens/{n}/resultados`): o unitário
    homologado só vale conferido contra quantidade e total, fora de
    julgamento por desconto, moeda estrangeira e cancelamento.
    """
    unit = ler_decimal(linha, "valorUnitarioHomologado")
    qtd = ler_decimal(linha, "quantidadeHomologada")
    total = ler_decimal(linha, "valorTotalHomologado")
    leituras = {"valorUnitarioHomologado": unit, "quantidadeHomologada": qtd,
                "valorTotalHomologado": total}

    def recusa(desfecho: str, motivo: str) -> DecisaoValor:
        return DecisaoValor(desfecho, NaturezaValor.OUTRO, leituras=leituras,
                            motivos=(motivo,))

    if _cancelado(linha):
        return recusa(INVALIDO, "resultado cancelado — não está vigente")
    if "desconto" in str((item or {}).get("criterioJulgamentoNome")
                         or "").lower():
        return recusa(INVALIDO, "julgamento por maior desconto — o valor "
                      "publicado é percentual, não preço monetário")
    if linha.get("moedaEstrangeira"):
        return recusa(INVALIDO, "moeda estrangeira sem conversão autorizada")
    if not unit.valida:
        return recusa(INDISPONIVEL if unit.situacao in INDISPONIVEIS
                      else INVALIDO,
                      "valorUnitarioHomologado "
                      f"{_ROTULO_SITUACAO.get(unit.situacao, unit.situacao)}")
    if not total_coerente(unit.valor, qtd.valor if qtd.valida else None,
                          total.valor if total.valida else None):
        return recusa(CONFLITO, "unitário × quantidade não confere com o "
                      "total homologado — conflito preservado")
    return DecisaoValor(ADMISSIVEL, NaturezaValor.HOMOLOGADO, valor=unit.valor,
                        campo="valorUnitarioHomologado", quantidade=qtd.valor,
                        campo_quantidade="quantidadeHomologada",
                        leituras=leituras)
