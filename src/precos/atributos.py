"""
Barreira por atributo — o preço é real, mas é do MESMO produto?

Auditoria de 18/10/2026 (C-1), em produção: preços autênticos de
produtos diferentes entravam na cesta, porque a comparabilidade mede
semelhança de texto e a triagem estatística só pega o preço destoante.
Um produto diferente com preço parecido passava:

* papel A3 (420 × 297 mm) a R$ 45,20 na cesta do papel A4;
* clipe nº 0 na cesta do clipe 2/0;
* papel offset 960 × 660 e papel texturizado colorido na cesta do sulfite;
* grampeador cirúrgico (R$ 762,00) e grampeador tipo alicate na cesta do
  grampeador de mesa;
* papel colorido na cesta do papel branco e caneta de tinta preta na
  cesta da caneta azul.

O defeito comum: o atributo que DEFINE o produto (formato, numeração,
tipo, finalidade) está escrito na descrição de catálogo da própria fonte
("TAMANHO (C X L): 420 X 297 MM", "TIPO: ALICATE") e ninguém o
confrontava com o item.

Aqui o confronto é determinístico, sem IA e sem rede, e só com o que as
duas descrições dizem:

* **contradiz** — a fonte informa o atributo e ele difere do que o item
  pede: a referência é de outro produto e NÃO entra na cesta automática
  (rejeitada, com o atributo e os dois valores no motivo);
* **ausente** — o atributo é essencial para o produto (formato do papel,
  numeração do clipe), o item o especifica e a fonte não o informa: vai
  para revisão do servidor, não para a cesta;
* nada — sem conflito, segue para a triagem e a seleção de sempre.

Regra conservadora de propósito: só se decide quando o ITEM diz o
atributo. Item que não especifica formato não rejeita papel nenhum por
formato.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

CONTRADIZ = "contradiz"
AUSENTE = "ausente"


@dataclass(frozen=True)
class Conflito:
    tipo: str          # CONTRADIZ | AUSENTE
    atributo: str
    motivo: str


def _norm(texto) -> str:
    base = unicodedata.normalize("NFKD", str(texto or "").upper())
    limpo = "".join(c for c in base if not unicodedata.combining(c))
    # "2.44XL.10" (planilha real): a letra L no lugar do número 1
    return re.sub(r"(?<=\d)(\s*X\s*)L(?=[.,]\d)", r"\g<1>1", limpo)


def _palavras(texto: str) -> set[str]:
    return set(re.findall(r"[A-Z0-9]+", texto))


# ---------------------------------------------------------------------------
# Finalidade: produto de uso especializado que o item não pede
# ---------------------------------------------------------------------------
# Radicais: CIRURGIC(O/A), ODONTOLOGIC(O), VETERINARI(O/A). Só quando o
# item NÃO os contém — "fio cirúrgico" pesquisado continua comparável.
FINALIDADES = ("CIRURGIC", "ODONTOLOG", "VETERINAR")


def _finalidade(item: str, ref: str) -> Conflito | None:
    for radical in FINALIDADES:
        if radical in ref and radical not in item:
            rotulo = {"CIRURGIC": "cirúrgico", "ODONTOLOG": "odontológico",
                      "VETERINAR": "veterinário"}[radical]
            return Conflito(CONTRADIZ, "finalidade",
                            f"produto de uso {rotulo}, que o item não pede")
    return None


# ---------------------------------------------------------------------------
# Papel: formato (dimensões) e tipo
# ---------------------------------------------------------------------------
FORMATOS = {"A3": (297, 420), "A4": (210, 297), "A5": (148, 210),
            "OFICIO": (216, 330), "CARTA": (216, 279)}
TOLERANCIA_MM = 3

# Tipos de papel de catálogo que mudam o produto. Combinações da fonte
# ("SULFITE/APERGAMINHADO/OFÍCIO") casam por qualquer palavra.
TIPOS_PAPEL = frozenset({
    "SULFITE", "APERGAMINHADO", "OFFSET", "TEXTURIZADO", "COUCHE",
    "RECICLADO", "VERGE", "KRAFT", "FOTOGRAFICO", "JORNAL", "SEDA",
    "CARTOLINA", "ADESIVO", "VEGETAL", "MANTEIGA", "CANSON", "PERGAMINHO"})

_DIMENSAO = re.compile(r"(\d{2,4})\s*(?:MM)?\s*[X×]\s*(\d{2,4})")
# Dois pontos opcionais: a fonte escreve "TAMANHO (C X L): 297 X 210" e
# também "TAMANHO (CX L) 420 X 297 MM" (registros reais de 10/2026).
_TAMANHO = re.compile(r"\bTAMANHO\b(?:\s*\([^)]*\))?\s*:?\s*([^,;]+)")
_TIPO = re.compile(r"\bTIPO\b\s*:?\s*([^,;]+)")
_COR = re.compile(r"\bCOR\b\s*:?\s*([^,;]+)")


# "comprimento: 297, largura: 210": o catálogo também dá o formato em dois
# campos. Sem unidade é milímetro; metro é rolo, não folha.
_LADO = re.compile(r"\b(COMPRIMENTO|LARGURA)\s*:?\s*(\d{1,4}(?:[.,]\d{1,2})?)(?![\d.,]*\d)"
                   r"\s*(MM|CM|MTS?|M|METROS?)?(?![A-Z])")
_LADO_MINIMO_MM = 50


def _par(a: int, b: int) -> tuple[int, int]:
    return (min(a, b), max(a, b))


def _formato_do_item(item: str) -> tuple[str, tuple[int, int]] | None:
    """O formato que o item pede: nome (A4...) ou dimensões explícitas."""
    palavras = _palavras(item)
    for nome, medidas in FORMATOS.items():
        if nome in palavras:
            return nome, medidas
    achado = _DIMENSAO.search(item)
    if achado:
        par = _par(int(achado.group(1)), int(achado.group(2)))
        return f"{par[0]} × {par[1]} mm", par
    return None


def _lados_do_catalogo(ref: str) -> tuple[int, int] | None:
    """Os campos COMPRIMENTO e LARGURA; `None` se falta um, se um deles é
    dado com dois valores ou se não é medida de folha."""
    lados: dict[str, set[int]] = {"COMPRIMENTO": set(), "LARGURA": set()}
    for campo, numero, unidade in _LADO.findall(ref):
        if unidade.startswith("M") and unidade != "MM":
            return None
        valor = float(numero.replace(",", ".")) * (10 if unidade == "CM" else 1)
        lados[campo].add(round(valor))
    if any(len(v) != 1 or min(v) < _LADO_MINIMO_MM for v in lados.values()):
        return None
    return _par(*lados["COMPRIMENTO"], *lados["LARGURA"])


def _dimensao_da_referencia(ref: str) -> tuple[int, int] | None:
    """O campo TAMANHO do catálogo; sem ele, o formato dito no texto; sem os
    dois, os campos COMPRIMENTO e LARGURA."""
    tamanho = _TAMANHO.search(ref)
    achado = _DIMENSAO.search(tamanho.group(1)) if tamanho else None
    if achado:
        return _par(int(achado.group(1)), int(achado.group(2)))
    livre = _formato_do_item(ref)
    return livre[1] if livre else _lados_do_catalogo(ref)


def _mesmo_formato(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return all(abs(x - y) <= TOLERANCIA_MM for x, y in zip(a, b))


def _papel(item: str, ref: str) -> Conflito | None:
    pedido = _formato_do_item(item)
    if pedido is not None:
        nome, medidas = pedido
        da_ref = _dimensao_da_referencia(ref)
        if da_ref is None:
            return Conflito(
                AUSENTE, "formato",
                f"a fonte não informa o formato do papel; o item pede {nome}")
        if not _mesmo_formato(medidas, da_ref):
            rotulo = nome if nome in FORMATOS else "o formato indicado"
            return Conflito(
                CONTRADIZ, "formato",
                f"papel de {da_ref[1]} × {da_ref[0]} mm; o item pede {rotulo}"
                f" ({medidas[1]} × {medidas[0]} mm)")
    if {"BRANCO", "BRANCA"} & _palavras(item):
        cor = _COR.search(ref)
        if cor and "BRANC" not in cor.group(1):
            return Conflito(
                CONTRADIZ, "cor",
                f"papel de cor {cor.group(1).strip().lower()}; o item pede "
                "branco")
    pedidos = TIPOS_PAPEL & _palavras(item)
    tipo = _TIPO.search(ref)
    if pedidos and tipo:
        da_ref = TIPOS_PAPEL & _palavras(tipo.group(1))
        if da_ref and not (da_ref & pedidos):
            return Conflito(
                CONTRADIZ, "tipo",
                f"papel {'/'.join(sorted(da_ref)).lower()}; o item pede "
                f"{'/'.join(sorted(pedidos)).lower()}")
    return None


# ---------------------------------------------------------------------------
# Clipe: numeração (2/0, 4/0, 0...)
# ---------------------------------------------------------------------------
_NUMERO_CLIPE = re.compile(r"(?<![\d/])(\d{1,2}/0|\d{1,2})(?![\d/])")


def _numero_do_item(item: str) -> str | None:
    achado = re.search(r"(?<![\d/])(\d{1,2}/0)(?![\d/])", item)
    return achado.group(1) if achado else None


def _clipe(item: str, ref: str) -> Conflito | None:
    pedido = _numero_do_item(item)
    if pedido is None:
        return None
    tamanho = _TAMANHO.search(ref)
    numero = _NUMERO_CLIPE.search(tamanho.group(1)) if tamanho else None
    if numero is None:
        return Conflito(AUSENTE, "numeração",
                        f"a fonte não informa a numeração do clipe; o item "
                        f"pede {pedido}")
    if numero.group(1) != pedido:
        return Conflito(CONTRADIZ, "numeração",
                        f"clipe nº {numero.group(1)}; o item pede {pedido}")
    return None


# ---------------------------------------------------------------------------
# Grampeador: tipo (mesa, alicate...)
# ---------------------------------------------------------------------------
TIPOS_GRAMPEADOR = frozenset({"MESA", "ALICATE", "TAPECEIRO", "PISTOLA",
                              "ELETRICO", "INDUSTRIAL"})


def _grampeador(item: str, ref: str) -> Conflito | None:
    pedidos = TIPOS_GRAMPEADOR & _palavras(item)
    tipo = _TIPO.search(ref)
    if not pedidos or not tipo:
        return None
    da_ref = TIPOS_GRAMPEADOR & _palavras(tipo.group(1))
    if da_ref and not (da_ref & pedidos):
        return Conflito(CONTRADIZ, "tipo",
                        f"grampeador tipo {'/'.join(sorted(da_ref)).lower()}"
                        f"; o item pede {'/'.join(sorted(pedidos)).lower()}")
    return None


# ---------------------------------------------------------------------------
# Caneta: cor da tinta (azul, preta...)
# ---------------------------------------------------------------------------
CORES_TINTA = {"AZUL": "azul", "PRETA": "preta", "PRETO": "preta",
               "VERMELHA": "vermelha", "VERMELHO": "vermelha",
               "VERDE": "verde"}
_COR_TINTA = re.compile(r"\bCOR\s+(?:DA\s+)?TINTA\b\s*:?\s*([^,;]+)")


def _cores(texto: str) -> set[str]:
    return {CORES_TINTA[p] for p in _palavras(texto) if p in CORES_TINTA}


def _caneta(item: str, ref: str) -> Conflito | None:
    pedidas = _cores(item)
    tinta = _COR_TINTA.search(ref)
    if not pedidas or not tinta:
        return None
    da_ref = _cores(tinta.group(1))
    if da_ref and not (da_ref & pedidas):
        return Conflito(CONTRADIZ, "cor da tinta",
                        f"tinta {'/'.join(sorted(da_ref))}; o item pede "
                        f"{'/'.join(sorted(pedidas))}")
    return None


# ---------------------------------------------------------------------------
# Grampo: bitola (26/6, 23/8, 24/10...)
# ---------------------------------------------------------------------------
# Cotação de 210 itens em produção (19/12/2026): grampo 23/8, 23/13 e 24/10
# saíram a R$ 3,80 com referências de grampo 26/6 — a bitola é o que faz o
# grampo servir no grampeador, e ninguém a confrontava. Bitola é
# "série / perna" (26/6, 9/14, 106/6, 106/06); datas (15/12/2026) ficam de
# fora pelos limites. O catálogo às vezes escreve "TAMANHO: 26,6" — série
# de dois dígitos ou mais; "TAMANHO: 2,7" e "11,5 X 0,7 X 14 MM" são
# medidas em milímetro, não bitola.
_BITOLA = re.compile(r"(?<![\d/.,])(\d{1,3})\s*/\s*(\d{1,2})(?![\d/])")
_BITOLA_TAMANHO = re.compile(r"\bTAMANHO\s*:?\s*(\d{2,3}),(\d{1,2})(?![\d/]|,\d|\s*(?:X|×|MM|CM)\b)")


def _bitolas(texto: str) -> set[str]:
    pares = _BITOLA.findall(texto) + _BITOLA_TAMANHO.findall(texto)
    return {f"{int(a)}/{int(b)}" for a, b in pares}


def _grampo(item: str, ref: str) -> Conflito | None:
    pedidas = _bitolas(item)
    if not pedidas:
        return None
    da_ref = _bitolas(ref)
    if not da_ref:
        return Conflito(AUSENTE, "bitola",
                        f"a fonte não informa a bitola do grampo; o item "
                        f"pede {', '.join(sorted(pedidas))}")
    if not (da_ref & pedidas):
        return Conflito(CONTRADIZ, "bitola",
                        f"grampo {', '.join(sorted(da_ref))}; o item pede "
                        f"{', '.join(sorted(pedidas))}")
    return None


def confirmado(texto_item: str, descricao_referencia: str) -> str:
    """
    O atributo que DEFINE o produto, quando a fonte prova o mesmo do item
    (hoje, a bitola do grampo); "" se não há prova. Serve à revisão: a
    referência com a bitola exata e redação longa fica abaixo do piso de
    semelhança, e o servidor precisa vê-la. Nunca põe nada na cesta.
    """
    item, ref = _norm(texto_item), _norm(descricao_referencia)
    grampo = {"GRAMPO", "GRAMPOS"}
    if not (grampo & _palavras(item)) or \
            (re.findall(r"[A-Z]+", ref) or [""])[0] not in grampo:
        return ""
    iguais = _bitolas(item) & _bitolas(ref)
    return f"bitola {', '.join(sorted(iguais))}" if iguais else ""


# ---------------------------------------------------------------------------
# Bastão de cola quente: produto, espessura e venda por peso
# ---------------------------------------------------------------------------
# Mesma cotação: o bastão de cola quente fina (R$ 0,87 no processo) saiu a
# R$ 25,55 com referências de PACOTE de 1 kg / 500 g cotadas por
# "unidade", e com um "Bastão, Material: Madeira" na cesta.
COLA_QUENTE = frozenset({"COLA", "SILICONE", "TERMOPLASTICO", "TERMOPLASTICA"})
FINO = frozenset({"FINO", "FINA", "FINOS", "FINAS"})
GROSSO = frozenset({"GROSSO", "GROSSA", "GROSSOS", "GROSSAS"})
_PESO = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(KG|KGS|G|GR|GRS|GRAMAS|QUILOS?)\b")
# um bastão avulso pesa de 10 a 40 g ("contendo até 10 g" é do bastão);
# a partir de 100 g é pacote
PESO_DE_PACOTE_G = 100


def _peso_de_pacote(texto: str):
    for numero, unidade in _PESO.findall(texto):
        gramas = float(numero.replace(",", "."))
        if unidade.startswith(("KG", "QUILO")):
            gramas *= 1000
        if gramas >= PESO_DE_PACOTE_G:
            return numero, unidade
    return None
# o item que já fala em peso ou embalagem é comprado assim: não se decide
VENDA_POR_EMBALAGEM = frozenset({"KG", "QUILO", "QUILOS", "GRAMAS", "PACOTE",
                                 "PACOTES", "EMBALAGEM", "CAIXA", "PCT"})


def _bastao(item: str, ref: str) -> Conflito | None:
    palavras_item, palavras_ref = _palavras(item), _palavras(ref)
    if not (COLA_QUENTE & palavras_item):
        return None
    if not (COLA_QUENTE & palavras_ref):
        return Conflito(CONTRADIZ, "produto",
                        "bastão sem cola/silicone na descrição da fonte; o "
                        "item pede bastão de cola quente")
    for pedido, outro, nome in ((FINO, GROSSO, "fino"), (GROSSO, FINO, "grosso")):
        if pedido & palavras_item and outro & palavras_ref \
                and not (pedido & palavras_ref):
            return Conflito(CONTRADIZ, "espessura",
                            f"bastão {'grosso' if nome == 'fino' else 'fino'}"
                            f"; o item pede {nome}")
    peso = _peso_de_pacote(ref)
    if peso and not _PESO.search(item) and not (VENDA_POR_EMBALAGEM & palavras_item):
        return Conflito(CONTRADIZ, "embalagem",
                        f"a fonte vende por peso ({peso[0]} {peso[1].lower()})"
                        f"; o item pede o bastão avulso")
    return None


# Produto (primeira palavra da descrição de catálogo da FONTE) → regra.
# Só se aplica quando o item também nomeia o produto.
REGRAS = {"PAPEL": _papel, "CLIPE": _clipe, "CLIPES": _clipe,
          "CLIPS": _clipe, "GRAMPEADOR": _grampeador, "CANETA": _caneta,
          "GRAMPO": _grampo, "GRAMPOS": _grampo, "BASTAO": _bastao,
          "BASTOES": _bastao}


def conflito(texto_item: str, descricao_referencia: str, *,
             unidade_item: str | None = None, unidade_fonte: str | None = None,
             convertida: bool = False, rigor: bool = False) -> Conflito | None:
    """
    O atributo da referência contradiz o item, ou falta? `None` se não.

    Primeiro a regra própria do produto; sem conflito nela, a barreira
    genérica (`especificacao`): tipo, medida, número, contagem e embalagem.
    Com `rigor` (flag `precos_atributo_provado`), por fim, o resto do nome
    do item (`prova`): cada característica precisa estar escrita na fonte.
    """
    item, ref = _norm(texto_item), _norm(descricao_referencia)
    if not item or not ref:
        return None
    achado = _finalidade(item, ref) or _por_produto(item, ref)
    if achado is not None and achado.tipo == CONTRADIZ:
        return achado
    from . import especificacao, unidades

    generico = especificacao.avaliar(
        item, ref, unidade_item=unidades.canonizar(unidade_item) or "",
        unidade_fonte=unidades.canonizar(unidade_fonte) or "",
        convertida=convertida)
    if generico is not None and (achado is None or generico[0] == CONTRADIZ):
        achado = Conflito(*generico)
    if rigor and (achado is None or achado.tipo != CONTRADIZ):
        from . import prova

        estrito = prova.avaliar(item, ref)
        if estrito is not None and (achado is None or estrito[0] == CONTRADIZ):
            return Conflito(*estrito)
    return achado


def conflito_da_referencia(texto_item: str, referencia, *,
                           rigor: bool = False) -> Conflito | None:
    """`conflito` com a unidade do item e a da fonte (`Referencia`)."""
    original = referencia.valor_unitario_original
    normalizado = referencia.valor_unitario_normalizado
    return conflito(
        texto_item, referencia.descricao_original,
        unidade_item=referencia.unidade_normalizada,
        unidade_fonte=referencia.unidade_original,
        convertida=(original is not None and normalizado is not None
                    and original != normalizado), rigor=rigor)


def _por_produto(item: str, ref: str) -> Conflito | None:
    primeira = (re.findall(r"[A-Z]+", ref) or [""])[0]
    regra = REGRAS.get(primeira)
    if regra is None:
        return None
    produto = {"BASTOES": "BASTAO"}.get(primeira, primeira.rstrip("S"))
    # palavra inteira: "PAPELÃO" de uma pasta não é o produto "PAPEL"
    nomes = {produto, produto + "S", produto + "ES"}
    if produto == "BASTAO":
        nomes.add("BASTOES")
    if not (nomes & _palavras(item)):
        return None
    return regra(item, ref)


def motivo(achado: Conflito) -> str:
    """Texto gravado na referência — diz o atributo e os dois valores."""
    if achado.tipo == CONTRADIZ:
        return (f"produto diferente do item ({achado.atributo}): "
                f"{achado.motivo} [barreira por atributo]")
    return (f"atributo essencial não informado ({achado.atributo}): "
            f"{achado.motivo}; requer conferência [barreira por atributo]")
