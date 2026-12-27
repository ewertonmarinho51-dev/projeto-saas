"""
Prova dos atributos essenciais — flag `precos_atributo_provado`.

Auditoria da cotação 265d8409 (22/12/2026): cestas com CV aprovado e
produto não provado. Item 9, "GRAMPEADOR DE MESA 23/8 100FLS": duas das
cinco referências não diziam o grampo e uma era só 23/13. Item 13, "QUADRO
BRANCO MAGNÉTICO MOLDURA ALUMÍNIO 120 X 90": três das cinco não eram
magnéticas. Item 15, "ESPIRAL … 14MM" por pacote: pacotes de 100 somados a
pacotes de conteúdo não informado.

`atributos` e `especificacao` conferem o tipo e a PRIMEIRA palavra que
qualifica o produto. Aqui entra o resto do NOME do item: cada palavra que o
distingue precisa estar escrita na fonte. A régua é a do módulo vizinho:

* a fonte diz outra coisa  → `contradiz` (rejeitada);
* a fonte não diz          → `ausente` (revisão do servidor).

Nada é inferido de marca, preço ou semelhança: sem a palavra escrita na
fonte não há prova. Limite conhecido: tamanho vago ("grande", "médio") só
barra quando a fonte diz o oposto, porque a fonte costuma dar a medida.
"""

from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal

from . import especificacao as esp
from .especificacao import AUSENTE, CONTRADIZ, Achado

VERSAO = "2026-12-27.prova.2"

# ---------------------------------------------------------------------------
# Palavras do nome que não distinguem o produto
# ---------------------------------------------------------------------------
_RUIDO = frozenset({
    "FIOS", "FIO", "MMX", "CMX", "MTX", "MTS", "MIC", "MICRAS", "FORMATO", "PONTA",
    "BASE", "AGUA", "SECAGEM", "RAPIDA", "CAPACIDADE", "ENVS", "ENV", "ENVELOPES",
    "DIV", "DIVISORIAS", "MAT", "MATERIAS", "LOMBO", "MAO", "FACE", "CONTENDO",
    "APROXIMADAMENTE", "APROXIMADO", "MINIMO", "MINIMA", "MAXIMO", "MAXIMA", "CADA",
    "GRS", "GRAMAS", "GRAMATURA", "LITRO", "LITROS", "QUILO", "PARES", "PAR",
    "COMPATIVEL", "DIVERSO", "DIVERSA", "VARIADO", "VARIADA", "LARGURA",
    "COMPRIMENTO", "ALTURA", "DIAMETRO", "ESPESSURA", "UNI", "UNID", "PECA", "PECAS",
    "CONFORME", "OUTROS", "OUTRAS", "BOA", "ALTA", "PRIMEIRA", "FLS", "FOLHAS",
    # o tamanho do papel já é conferido como formato
    "OFICIO", "CARTA"})
# a mesma característica com outro nome
_EQUIVALEM: dict[str, str] = {
    "ARAME": r"ARAME|ESPIRAL|WIRE",
    "MAGNETICO": r"MAGNETIC|IMANTAD",
    "GLITER": r"GLIT", "GLITTER": r"GLIT",
    "DURA": r"\bDURA\b|CARTONAD",
    "ESCOLAR": r"ESCOLAR|INFANTIL|PONTAS? (?:ARREDONDADA|REDONDA)|SEM PONTA",
    "GRAMPOMOL": r"GRAMPOMOL|BINDER|PRENDEDOR",
    "DEPOSITO": r"DEPOSITO|RESERVATORIO|COLETOR",
    "AVISO": r"\bAVISO|MURAL",
    "TEXTO": r"TEXTO|FLUORESCENTE",
    # o catálogo separa por grupo o que o comércio chama de "artístico"
    "ARTISTICO": r"ARTISTIC|ARTESANA|PINCEL (?:ARTE PLASTICA|DESENHO)",
    "REABASTECEDOR": r"REABASTEC|RECARGA|REPOSICAO",
    # o bloco intertravado de 16 faces é o "onda"
    "ONDA": r"\bONDA|\b16 FACES|UNISTEIN", "FACES": r"\bONDA|\b16 FACES|UNISTEIN",
}
# palavra genérica que, NESTE produto, é o que o distingue
_EXIGIDAS = {
    "ORGANIZADOR": {"MESA": r"\bMESA\b|ESCRITORIO|PORTA[ -]?(?:CANETA|LAPIS|CLIP|OBJETO)"},
}


def _negada(ref: str, padrao: str) -> bool:
    """Toda menção é uma negação: "não magnético", "sem depósito"."""
    todas = len(re.findall(padrao, ref))
    negadas = len(re.findall(rf"\b(?:NAO|SEM)\s+(?:E\s+)?(?:{padrao})", ref))
    return todas > 0 and negadas >= todas


def _tem(ref: str, raizes: set[str], palavra: str, escrita: str | None = None) -> bool:
    padrao = _EQUIVALEM.get(palavra) if escrita is None else escrita
    if padrao == "":
        return True                     # o produto já diz sozinho
    if padrao is not None:
        return bool(re.search(padrao, ref)) and not _negada(ref, padrao)
    return esp._tem(ref, raizes, palavra) and not _negada(ref, re.escape(esp._raiz(palavra)))


def qualificadores(nome: str) -> list[str]:
    """As palavras do nome que distinguem o produto, sem cor nem tamanho."""
    cabeca = esp._cabeca(nome)
    produto = esp.singular(cabeca)
    do_produto = esp._SINONIMOS_DE(cabeca)
    saida = []
    for p in dict.fromkeys(esp._palavras(nome)):
        if p in _EXIGIDAS.get(produto, {}):
            saida.append(p)
        elif len(p) > 2 and p not in esp._VAZIAS and p not in esp._GENERICAS \
                and p not in _RUIDO and p not in _CORES and p not in _TAMANHOS \
                and esp.singular(p) not in do_produto:
            saida.append(p)
    return saida


def _qualificadores(nome: str, ref: str) -> Achado | None:
    produto = esp.singular(esp._cabeca(nome))
    raizes = {esp._raiz(p) for p in esp._palavras(ref)}
    for p in qualificadores(nome):
        exigida = _EXIGIDAS.get(produto, {}).get(p)
        if exigida is not None:
            if not re.search(exigida, ref):
                return (AUSENTE, "uso", f"a fonte não diz que é {produto.lower()} de "
                        f"{p.lower()}, como o item pede")
        elif not _tem(ref, raizes, p, esp.segunda_palavra(produto, p)):
            return (AUSENTE, "característica", f"a fonte não informa "
                    f"\"{p.lower()}\", que está no nome do item")
    return None


# ---------------------------------------------------------------------------
# Cor
# ---------------------------------------------------------------------------
_CORES = {
    "BRANCO": r"BRANC", "BRANCA": r"BRANC", "PRETO": r"\bPRET|\bNEGR",
    "PRETA": r"\bPRET|\bNEGR", "AZUL": r"\bAZUL|\bAZUIS", "VERMELHO": r"VERMELH",
    "VERMELHA": r"VERMELH", "VERDE": r"\bVERDE", "AMARELO": r"AMAREL|\bOURO\b",
    "AMARELA": r"AMAREL|\bOURO\b", "ROSA": r"\bROSA", "OURO": r"\bOURO\b|DOURAD",
    "TRANSPARENTE": r"TRANSPAREN|INCOLOR|CRISTAL|TRANSLUCID",
    "INCOLOR": r"TRANSPAREN|INCOLOR|CRISTAL|TRANSLUCID",
    "CRISTAL": r"TRANSPAREN|INCOLOR|CRISTAL|TRANSLUCID", "CRU": r"\bCRUA?\b|NATURAL",
}
_VARIAS = re.compile(r"\bCORES\b|\bCOLORID|\bVARIAD|\bDIVERSAS\b|\bSORTID")
_CAMPO_COR = re.compile(r"\bCOR(?: TINTA)?\s*:\s*([A-Z]+)")
_OPACA = re.compile(r"BRANC|PRET|AZUL|VERMELH|VERDE|AMAREL|ROSA|CINZA|MARROM|LARANJA")


def _cor(item: str, nome: str, ref: str) -> Achado | None:
    do_campo = _CAMPO_COR.findall(ref)
    if not _VARIAS.search(nome):
        for p in dict.fromkeys(esp._palavras(nome)):
            padrao = _CORES.get(p)
            if padrao is None or re.search(padrao, ref):
                continue
            outras = [c for c in do_campo if _OPACA.match(c)]
            if outras:
                return (CONTRADIZ, "cor", f"cor {outras[0].lower()} na fonte; o item "
                        f"pede {p.lower()}")
            return (AUSENTE, "cor", f"a fonte não informa a cor; o item pede {p.lower()}")
    # a transparência pedida só na especificação: a fonte pode omitir, não negar
    if re.search(r"TRANSPARENTE|INCOLOR", item) and not re.search(r"\bCORES\b", item) \
            and not re.search(_CORES["TRANSPARENTE"], ref):
        outras = [c for c in do_campo if _OPACA.match(c)]
        if outras:
            return (CONTRADIZ, "cor", f"cor {outras[0].lower()} na fonte; o item pede "
                    "transparente")
    return None


# ---------------------------------------------------------------------------
# Tamanho em palavra
# ---------------------------------------------------------------------------
_PEQUENO = r"\bPEQUEN[OA]\b|\bMINI\b|(?<!\d)1\s?[/⁄]\s?4(?!\d)"
_TAMANHOS: dict[str, tuple[str, str, bool]] = {
    # palavra: (o que a prova, o que a nega, exige prova?)
    "GRANDE": (r"\bGRANDE", _PEQUENO, False),
    "PEQUENO": (r"\bPEQUEN|\bMINI\b", r"\bGRANDE\b", False),
    "PEQUENA": (r"\bPEQUEN|\bMINI\b", r"\bGRANDE\b", False),
    "MEDIO": (r"\bMEDI[OA]\b", r"\bPEQUEN[OA]\b|\bGRANDE\b", False),
    "MEDIA": (r"\bMEDI[OA]\b", r"\bPEQUEN[OA]\b|\bGRANDE\b", False),
    "FINO": (r"\bFIN[OA]", r"\bGROSS[OA]|\bLARG[OA]\b", True),
    "FINA": (r"\bFIN[OA]", r"\bGROSS[OA]|\bLARG[OA]\b", True),
    "GROSSO": (r"\bGROSS[OA]", r"\bFIN[OA]\b", True),
    "GROSSA": (r"\bGROSS[OA]", r"\bFIN[OA]\b", True),
    "LARGO": (r"\bLARG[OA]\b", r"\bESTREIT|\bFIN[OA]\b", True),
    "LARGA": (r"\bLARG[OA]\b", r"\bESTREIT|\bFIN[OA]\b", True),
    "ESTREITO": (r"\bESTREIT|\bFIN[OA]\b", r"\bLARG[OA]\b", True),
    "ESTREITA": (r"\bESTREIT|\bFIN[OA]\b", r"\bLARG[OA]\b", True),
}


# pasta AZ: "lombo fino/largo" é o que o catálogo escreve como lombada em mm
# (as de mercado têm perto de 50 e de 80; entre uma e outra não se afirma)
_LOMBADA = re.compile(r"\bLOMB(?:ADA|O)\s*:?\s*(?:DE\s*)?(\d{2,3})(?:[.,]\d+)?\s*(?:MM)?(?![\dA-Z]|\s*CM)")


def _lombo(nome: str, ref: str) -> str:
    """"fino", "largo" ou "" quando a fonte não dá uma lombada única."""
    if not re.search(r"\bA ?[/-]? ?Z\b.*\bLOMBO", nome):
        return ""
    medidas = {int(n) for n in _LOMBADA.findall(ref)}
    if len(medidas) != 1:
        return ""
    mm = medidas.pop()
    return "fino" if 40 <= mm <= 60 else "largo" if 70 <= mm <= 90 else ""


def _tamanho(nome: str, ref: str) -> Achado | None:
    com_medida = bool(esp._conjuntos(nome) or esp._soltas(nome))
    lombo = _lombo(nome, ref)
    for p in esp._palavras(nome):
        if p not in _TAMANHOS:
            continue
        prova, nega, exige = _TAMANHOS[p]
        if lombo and p in ("FINO", "LARGO", "ESTREITO"):
            if (p == "LARGO") == (lombo == "largo") and not re.search(nega, ref):
                continue
            if (p == "LARGO") == (lombo == "largo"):
                return (CONTRADIZ, "tamanho", "a fonte se contradiz: a lombada em "
                        f"milímetros é de lombo {p.lower()} e o texto diz o contrário")
            return (CONTRADIZ, "tamanho", f"lombada de pasta {lombo[:-1]}a na fonte; o "
                    f"item pede lombo {p.lower()}")
        if re.search(prova, ref):
            continue
        achado = re.search(nega, ref)
        # com medida no nome é ela que decide (`especificacao._medida`)
        if com_medida:
            continue
        if achado:
            return (CONTRADIZ, "tamanho", f"\"{achado.group(0).strip().lower()}\" na "
                    f"fonte; o item pede {p.lower()}")
        if exige:
            return (AUSENTE, "tamanho", f"a fonte não diz se é {p.lower()}, como o "
                    "item pede")
    return None


# ---------------------------------------------------------------------------
# Medida: o catálogo diz uma e o texto livre diz outra
# ---------------------------------------------------------------------------
def _medida_contradita(nome: str, item: str, ref: str) -> Achado | None:
    """Campos "largura: 120, comprimento: 350" com "1,20 × 0,90 m" no texto:
    a fonte se contradiz e não prova medida nenhuma."""
    pedidos = esp._conjuntos(nome)
    folga = esp._FOLGA_APROXIMADA if "PROXIMAD" in item else esp._FOLGA
    if not pedidos and esp.singular(esp._cabeca(nome)) not in esp._SEM_MEDIDA:
        # "ESPECIFICAÇÃO: FORMATO: 203X280MM": a medida vem fora do nome; vale
        # só para barrar o campo do catálogo que a contraria, com mais folga
        na_especificacao = esp._conjuntos(item)
        if len(na_especificacao) == 1:
            pedidos, folga = na_especificacao, esp._FOLGA_APROXIMADA
    if not pedidos:
        for formato, medidas in esp._FORMATO.items():
            if re.search(rf"\b{formato}\b", nome):
                pedidos = [(tuple(sorted(medidas, reverse=True)), True)]
    campos = {r for r, _, _ in esp._ROTULADA.findall(ref)}
    if not pedidos or not {"LARGURA", "COMPRIMENTO"} <= campos:
        return None
    lados = [(esp._dec(n) * esp._MM.get(u, Decimal(1)), bool(u))
             for r, n, u in esp._ROTULADA.findall(ref)
             if r in ("LARGURA", "COMPRIMENTO") and esp._dec(n) > 0]
    if any(esp._dois_lados(v, lados, folga) for v, _ in pedidos):
        return None
    return (AUSENTE, "medida", "a fonte se contradiz: largura e comprimento do catálogo "
            f"não são os do item ({esp._texto_medida(pedidos[0][0])})")


# ---------------------------------------------------------------------------
# Grampeador: o grampo que ele usa
# ---------------------------------------------------------------------------
_SERIES = r"(?:9|10|13|21|23|24|26|53|66|80|106|140)"
_GRAMPO = re.compile(rf"(?<![\d/.,])({_SERIES})\s*/\s*0?(\d{{1,2}})(?![\d/]|\s*(?:FOLHAS|FLS?)\b)")
_FAIXA = re.compile(rf"(?<![\d/.,])({_SERIES})\s*/\s*0?(\d{{1,2}})\s*(?:A|AO|ATE|-)\s*"
                    rf"(?:O\s+)?\1\s*/\s*0?(\d{{1,2}})(?![\d/])")


def _bitola_do_grampeador(item: str, ref: str) -> Achado | None:
    """O grampo define o grampeador. A fonte pode aceitar vários ("23/6,
    23/8, 23/10 e 23/13") ou uma faixa ("23/6 a 23/13")."""
    pedidas = {(int(s), int(p)) for s, p in _GRAMPO.findall(item)}
    if not pedidas:
        return None
    aceitas = {(int(s), int(p)) for s, p in _GRAMPO.findall(ref)}
    faixas = [(int(s), int(a), int(b)) for s, a, b in _FAIXA.findall(ref)]
    texto = ", ".join(f"{s}/{p}" for s, p in sorted(pedidas))
    if not aceitas:
        return (AUSENTE, "grampo", "a fonte não informa o grampo que o grampeador usa; "
                f"o item pede {texto}")
    if pedidas & aceitas or any(s == fs and a <= p <= b for s, p in pedidas
                                for fs, a, b in faixas):
        return None
    return (CONTRADIZ, "grampo", "grampeador para grampo "
            f"{', '.join(f'{s}/{p}' for s, p in sorted(aceitas))}; o item pede {texto}")


# ---------------------------------------------------------------------------
# Construção que muda o produto e o item não pede
# ---------------------------------------------------------------------------
_CONSTRUCAO = {
    "QUADRO": ("VIDRO", "PORCELANA", "TRIPE", "CAVALETE", "DIGITAL"),
    "FITA": ("CREPE", "KRAFT", "ISOLANTE", "ZEBRADA", "CETIM", "DUPLA FACE",
             "HOSPITALAR", "ANTIDERRAPANTE", "DEMARCACAO"),
    "ORGANIZADOR": ("CABOS", "GAVETAS", "FERRAMENTA"),
    "GIZ": ("PNEU", "ALFAIATE"),
    "PAPEL": (r"E\.?V\.?A\b",),
}
_PLASTICO = re.compile(r"\bPVC\b|POLIPROPILENO|PLASTIC|POLIESTIRENO|ACRILIC")


def _construcao(item: str, nome: str, ref: str) -> Achado | None:
    produto = esp.singular(esp._cabeca(nome))
    for outra in _CONSTRUCAO.get(produto, ()):
        # fita zebrada É a de demarcar área; a de demarcação de piso não é
        if outra == "DEMARCACAO" and "ZEBRADA" in nome and "ZEBRADA" in ref:
            continue
        achada = re.search(rf"\b{outra}", ref)
        if achada and not re.search(rf"\b{outra}", item):
            return (CONTRADIZ, "construção", f"{produto.lower()} com "
                    f"\"{achada.group(0).lower()}\" na "
                    "fonte, que o item não pede")
    campo = re.search(r"\bMATERIAL\s*:\s*PAPEL", ref)
    if campo and _PLASTICO.search(item) and not _PLASTICO.search(ref) and \
            "PAPEL" not in item:
        return (CONTRADIZ, "material", "a fonte é de papel; o item pede plástico")
    return None


def avaliar(item: str, ref: str) -> Achado | None:
    """O primeiro atributo contradito ou não provado (textos já em maiúsculas
    e sem acento). A contradição prevalece sobre a omissão."""
    nome = esp.nome_do_item(item)
    achados = [a for a in (
        _bitola_do_grampeador(item, ref)
        if esp.singular(esp._cabeca(nome)) == "GRAMPEADOR" else None,
        _construcao(item, nome, ref), _cor(item, nome, ref), _tamanho(nome, ref),
        _medida_contradita(nome, item, ref), _qualificadores(nome, ref))
        if a is not None]
    return next((a for a in achados if a[0] == CONTRADIZ),
                achados[0] if achados else None)


# ---------------------------------------------------------------------------
# Conteúdo da embalagem quando o ITEM não diz quantas unidades vêm nela
# ---------------------------------------------------------------------------
EMBALAGENS_SEM_CONTEUDO = frozenset({"PACOTE", "CAIXA", "CARTELA"})
_MILHAR = re.compile(r"(?<![\d.,])(\d{1,3})\.(\d{3})(?![\d.,]\d)")
_UNIDADES = re.compile(
    r"(?<![\w.,])(\d{1,6})\s*(?:\([^)]{1,25}\)\s*)?"
    r"(?:UNIDADES|UNIDADE|UNIDS?|UNDS?|UNS?|PECAS?|PCS|ESPIRAIS|GRAMPOS|CLIP(?:E?S)?)(?!\w)")
_NA_EMBALAGEM = re.compile(
    r"\b(?:CAIXAS?|CX|PACOTES?|PCTE?|EMBALAGEM|CARTELA)\W{0,3}(?:COM|C/|C|CONTENDO|DE)\W{0,3}"
    r"(\d{1,6})(?!\d|[.,/]\d|\s*(?:MM|CM|ML|KG|G|GR|GRS|GRAMAS|L|M|MTS?|FOLHAS?|FLS?)\b)")
_COM_BARRA = re.compile(r"(?<!\w)C/\s*(\d{1,6})(?!\d|[.,/]\d|\s*(?:MM|CM|ML|KG|G|GR|FOLHAS?|FLS?)\b)")
_PESO = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(KG|G|GR|GRS|GRAMAS)\b(?!\s*/)")


def folha_e_unidade(item: str) -> bool:
    """No papel, "CX C/100" e "com 100 folhas" são o mesmo conteúdo."""
    return esp.singular(esp._cabeca(esp.nome_do_item(item))) == "PAPEL"


def conteudo_do_pacote(texto: str, capacidade: Decimal | None = None, *,
                       folhas: bool = False) -> str:
    """"100 un", "500 g" ou "" quando não há prova. Dois números diferentes
    (no texto, ou entre o campo e o texto) não provam nenhum. Com `folhas`
    (`folha_e_unidade`), a folha conta como a unidade."""
    limpo = _MILHAR.sub(r"\1\2", texto)
    if folhas:
        limpo = re.sub(r"(?<=\d)\s*(?:FOLHAS?|FLS?)(?!\w)", " UNIDADES", limpo)
    achados = {int(n) for padrao in (_UNIDADES, _NA_EMBALAGEM, _COM_BARRA)
               for n in padrao.findall(limpo)}
    achados |= {int(n) for n in re.findall(r"(?<![\d.,X])(\d{1,3})\s*X\s*1(?![\d.,])", limpo)}
    achados.discard(1)
    if capacidade is not None and capacidade > 1:
        achados.add(int(capacidade))
    if len(achados) == 1:
        return f"{achados.pop()} un"
    if achados:
        return ""
    pesos = {Decimal(n.replace(",", ".")) * (1000 if u == "KG" else 1)
             for n, u in _PESO.findall(limpo)}
    pesos = {p for p in pesos if p >= 100}         # abaixo disso é gramatura/peso da peça
    return f"{format(pesos.pop().normalize(), 'f')} g" if len(pesos) == 1 else ""


def conteudo_dominante(conteudos: list[str]) -> str:
    """O conteúdo declarado por mais referências; empate, o da primeira na
    ordem técnica. Preço não entra na escolha."""
    contagem = Counter(c for c in conteudos if c)
    if not contagem:
        return ""
    maior = max(contagem.values())
    return next(c for c in conteudos if c and contagem[c] == maior)
