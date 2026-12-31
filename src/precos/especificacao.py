"""
Barreira genérica de ESPECIFICAÇÃO — tipo, medida, número, contagem e
embalagem de qualquer produto.

`atributos` nasceu com regras por produto (papel, clipe, grampeador, caneta,
grampo, bastão de cola). A cotação real de 210 itens (19/12/2026) mostrou
que o mesmo defeito aparece em todos os outros:

* tipo: "borracha ponteira" com borracha de amortecedor de carro; "tesoura
  escolar" com conexão hidráulica de PVC; "pasta em L" com pasta catálogo;
* medida: régua de 50 cm com régua de 30 cm; estilete de 18 mm com o de
  9 mm; envelope 260 × 360 com 180 × 240 e 310 × 410;
* número: colchete nº 6, nº 10 e nº 15 com a MESMA cesta, de nº 7 a nº 15;
* contagem: pasta sanfonada de 12 divisórias com a de 31; pasta catálogo de
  100 envelopes com a de 50;
* embalagem: a resma de papel ofício a R$ 340,00, que é a CAIXA; a pasta AZ
  a R$ 487,50, que é a caixa com 20.

O confronto é determinístico, sem IA, sem rede e SEM PREÇO: só com o que as
duas descrições e unidades dizem. A especificação do item é lida do NOME
dele (antes de "ESPECIFICAÇÃO:", ou até a primeira vírgula) — é ali que o
servidor escreve o que define o produto; o resto da redação costuma trazer
faixas, mínimos e finalidades que não identificam nada.

* a fonte informa e DIFERE → `contradiz` (fora da cesta, com os valores);
* o item exige e a fonte NÃO informa → `ausente` (revisão do servidor);
* o item não especifica → nada a decidir.

Nenhuma regra aqui PÕE referência na cesta.
"""

from __future__ import annotations

import re
from decimal import Decimal

CONTRADIZ = "contradiz"
AUSENTE = "ausente"

# (tipo, atributo, motivo) — `atributos` converte em `Conflito`
Achado = tuple[str, str, str]

# ---------------------------------------------------------------------------
# Palavras
# ---------------------------------------------------------------------------
_VAZIAS = frozenset({
    "DE", "DA", "DO", "DAS", "DOS", "PARA", "COM", "SEM", "EM", "NA", "NO",
    "POR", "OU", "TIPO", "COR", "CORES", "MATERIAL", "MODELO", "MARCA",
    "ESPECIFICACAO", "LOTE", "ITEM", "UNICO", "UNIDADE", "UND", "UNID",
    "CATMAT", "CODIGO", "AQUISICAO", "NOVO", "NOVA"})
# "MARCA" em "MARCA TEXTO" é o produto; a palavra só é vazia fora do começo
# Adjetivo que não nomeia o TIPO do produto: tamanho, cor, acabamento e
# embalagem. Aparece no nome do item e o catálogo escreve de outro jeito (ou
# em outro campo); exigi-lo recusaria referência boa.
_GENERICAS = frozenset({
    "GRANDE", "PEQUENO", "PEQUENA", "MEDIO", "MEDIA", "FINO", "FINA",
    "GROSSO", "GROSSA", "LARGO", "LARGA", "ESTREITO", "ESTREITA", "COMUM",
    "SIMPLES", "PADRAO", "NORMAL", "ESPECIAL", "PROFISSIONAL", "UNIVERSAL",
    "COLORIDO", "COLORIDA", "DIVERSAS", "DIVERSOS", "VARIADAS", "VARIADOS",
    "SORTIDAS", "SORTIDOS", "BRANCO", "BRANCA", "PRETO", "PRETA", "AZUL",
    "VERMELHO", "VERMELHA", "VERDE", "AMARELO", "AMARELA", "OURO", "ROSA",
    "TRANSPARENTE", "CRISTAL", "INCOLOR", "NATURAL", "CRU", "LISO", "LISA",
    "CAPA", "CORPO", "PLASTICO", "PLASTICA", "METAL", "METALICO",
    "METALICA", "PACOTE", "PCT", "CAIXA", "ROLO", "RESMA", "FRASCO",
    "EMBALAGEM", "CARTELA", "TAMANHO", "MEDINDO", "DIMENSAO", "DIMENSOES",
    "FOLHA", "FOLHAS", "FLS", "FUROS", "UNIDADES", "PAPEL", "QUALIDADE",
    "MESA", "PRESSAO", "ESCRITORIO", "OFICIO"})
# nomes diferentes do mesmo produto
_SINONIMOS = (
    frozenset({"BALAO", "BEXIGA"}), frozenset({"ELASTICO", "LIGA"}),
    frozenset({"MARCADOR", "PINCEL", "MARCA", "CANETA"}),
    frozenset({"PRENDEDOR", "BINDER", "GRAMPOMOL"}),
    frozenset({"CONTRACAPA", "CAPA"}), frozenset({"CLIPE", "CLIPS"}),
    frozenset({"REFIL", "LAMINA", "CARGA"}), frozenset({"EVA", "EMBORRACHADO"}),
    frozenset({"FITILHO", "BARBANTE"}), frozenset({"PILHA", "BATERIA"}),
    frozenset({"FICHARIO", "PASTA"}), frozenset({"PERFURADOR", "FURADOR"}),
    frozenset({"MADERITE", "MADEIRITE"}),
)
# O mesmo produto com outro nome, quando UMA palavra não basta para dizê-lo:
# produto → (o que o item tem de dizer, como a fonte o escreve, e o que ela
# não pode ser). Cotação de 383 itens, 27/12/2026: o DPS do SINAPI é o "protetor
# contra surto" do catálogo; o bloquete, o "bloco intertravado" ou "paver" — mas
# não a FÔRMA de fazê-lo.
_OUTRO_NOME = {
    "DISPOSITIVO": (r"\bDPS\b", r"\bDPS\b|\bPROTETOR(?:ES)? (?:CONTRA|DE) SURTO", r"^\W*QUADRO"),
    "BLOQUETE": (r"\bINTERTRAVAD", r"\bBLOQUETO|\bPAVERS?\b|\bINTERTRAVAD", r"^\W*FORMA"),
}
# A segunda palavra do nome escrita de outro jeito, ou que o produto já diz
# sozinho ("" = nada a conferir): (produto, palavra) → como a fonte a escreve.
_SEGUNDA_PALAVRA = {
    ("ARAME", "COZIDO"): r"\b(?:RE)?COZID",
    # o disjuntor de trilho DIN é o termomagnético; "DISJUNTO" é da planilha real.
    # Não vale para "DISJUNTOR": lá só soltava fonte que se contradiz nos polos
    ("DISJUNTO", "TERMOMAGNETICO"): r"TERMOMAGNETIC|\bDIN\b|\bTERMIC\w*\b.*\bMAGNETIC",
    # telha de medida e espessura iguais: "residencial" é o uso, não o tipo
    ("TELHA", "RESIDENCIAL"): "",
    # "BLOQUETE/PISO INTERTRAVADO": os dois nomes do mesmo produto
    ("BLOQUETE", "PISO"): r"\bPISO|INTERTRAVAD|\bPAVER",
}
# …e o que a fonte não pode ser: o arame (re)cozido, de amarrar, é de ferro e
# sem revestimento; o de cobre também se chama "recozido" no catálogo.
_SEGUNDA_PALAVRA_NAO_E = {
    ("ARAME", "COZIDO"): r"\bCOBRE|\bINOX|\bGALVANIZAD|\bZINCAD|\bFARPAD",
}


def singular(palavra: str) -> str:
    if len(palavra) > 4:
        for fim, troca in (("OES", "AO"), ("AES", "AO"), ("EIS", "EL"),
                           ("AIS", "AL"), ("NS", "M")):
            if palavra.endswith(fim):
                return palavra[: -len(fim)] + troca
        # "LAPIS", "PIRES": sem singular diferente
        if palavra.endswith("S") and not palavra.endswith(("IS", "SS")):
            return palavra[:-1]
    return palavra


def _raiz(palavra: str) -> str:
    """Sem plural e sem a vogal de gênero: BRANCA/BRANCOS → BRANC."""
    base = singular(palavra)
    if base.startswith("AUTO") and len(base) > 8:
        base = base[4:]          # AUTOADESIVO, AUTO-ADESIVO e ADESIVO
    return base[:-1] if len(base) > 4 and base[-1] in "AOE" else base


def _palavras(texto: str) -> list[str]:
    return re.findall(r"[A-Z]+", texto.replace("E.V.A", "EVA"))


def _SINONIMOS_DE(palavra: str) -> frozenset[str]:
    """O grupo de nomes do mesmo produto (ele mesmo, se não tem outro)."""
    base = singular(palavra)
    return next((g for g in _SINONIMOS if base in g), frozenset({base}))


def _tem(texto: str, raizes: set[str], palavra: str) -> bool:
    """A palavra está no texto? O catálogo cola palavras quando quebra a
    linha ("SUPERFICIALNIQUELADO"), por isso a raiz longa vale dentro."""
    grupo = {palavra} | next((g for g in _SINONIMOS if singular(palavra) in g), set())
    for p in grupo:
        raiz = _raiz(p)
        if raiz in raizes or (len(raiz) >= 6 and raiz in texto):
            return True
    return False


def nome_do_item(item: str) -> str:
    """O que vem antes de "ESPECIFICAÇÃO"; sem ela, até a 1ª vírgula."""
    antes = re.split(r"\bESPECIFICAC(?:AO|OES)\b", item, maxsplit=1)
    if len(antes) > 1 and antes[0].strip(" .:-"):
        return antes[0]
    return re.split(r"[,;:](?!\d)", item.strip(" .:-"), maxsplit=1)[0]


def _cabeca(texto: str) -> str:
    """O nome do produto: a primeira palavra que não é ruído."""
    todas = [p for p in _palavras(texto) if len(p) > 2]
    if todas and todas[0] == "MARCA":
        return "MARCA"
    return next((p for p in todas if p not in _VAZIAS), "")


# ---------------------------------------------------------------------------
# Tipo do produto
# ---------------------------------------------------------------------------
# Tipos que se excluem dentro do mesmo produto. Só decide quando o ITEM diz
# um deles; a fonte que diz outro (e não diz o do item) é outro produto.
_TIPOS: dict[str, dict[str, str]] = {
    "PASTA": {
        "em L": r"\b(?:EM |TIPO |FORMATO |MODELO )?L\b(?!\s*[:X)]|\s*\))",
        "AZ": r"\bA\s?/?\s?Z\b", "catálogo": r"\bCATALO[GD]O\b",
        "suspensa": r"\bSUSPENSA", "sanfonada": r"\bSANFONAD",
        "com elástico": r"\bELASTIC", "zip": r"\bZIP",
        "com grampo": r"\bGRAMPO\b", "de transporte": r"\bTRANSPORTE\b",
        "com botão": r"\bBOTAO\b", "abrasiva": r"\bABRASIVA"},
    "CADERNO": {"brochura": r"\bBROCHURA|\bBROCHURAO",
                "espiral": r"\bESPIRAL|\bARAME|\bUNIVERSITARI"},
    "EXTRATOR": {"piranha": r"\bPIRANHA", "espátula/alavanca": r"\bESPATULA|\bALAVANCA"},
    "ORGANIZADOR": {"triplo": r"\bTRIPL|\b(?:3|TRES) (?:BANDEJAS|DIVISORIAS|ANDARES)",
                    "duplo": r"\bDUPL", "simples": r"\bSIMPLES"},
    "COLA": {"branca": r"\bCOLA BRANCA|\bCOR:? ?BRANCA|\bPVA\b",
             "de silicone (pistola)": r"\bSILICONE|\bQUENTE", "de contato": r"\bCONTATO",
             "de isopor": r"\bISOPOR", "de madeira": r"\bCOLA (?:DE|PARA) MADEIRA",
             "de poliuretano": r"\bPU\b|\bPOLIURETAN", "de EVA": r"\bEVA\b|\bE\.V\.A",
             "colorida": r"\bCOLORIDA|\bGLIT", "instantânea": r"\bINSTANTANEA",
             "em bastão": r"\bBASTAO"},
    "LIVRO": {"ata": r"\bATAS?\b", "de ponto": r"\bPONTO\b",
              "de protocolo": r"\bPROTOCOLO"},
    "PILHA": {"alcalina": r"\bALCALINA", "recarregável": r"\bRECARREGAVEL"
              r"(?<!NAO RECARREGAVEL)", "comum": r"\bCOMUM\b"},
    "TINTA": {"para carimbo": r"\bCARIMBO", "para pincel": r"\bPINCEL(?! CHATO)|\bMARCADOR",
              "para tecido": r"\bTECIDO", "guache": r"\bGUACHE",
              "para impressora": r"\bIMPRESSORA|\bCARTUCHO"},
}
# Estes tipos são o próprio produto: aparecer na fonte sem estar no item já
# diz que é outro, ainda que ela também cite o do item (a pasta SANFONADA
# "com fechamento por botão" não é a pasta envelope com botão).
_TIPO_FORTE = {"PASTA": frozenset({"sanfonada", "catálogo", "AZ", "suspensa"})}
# tamanho de pilha: o modelo É o produto
_MODELO_PILHA = re.compile(r"(?<![A-Z0-9])(AAA|AA|C|D|9V|CR\s?-?\d{4})(?![A-Z0-9])")
_NOME_DA_PILHA = {"PALITO": "AAA", "PEQUENA": "AA", "MEDIA": "C", "GRANDE": "D"}


def _modelos_de_pilha(texto: str, *, campo: bool) -> set[str]:
    if campo:
        m = re.search(r"MODELO\s*:?\s*(AAA|AA|C|D)(?![A-Z0-9])", texto)
        if m:
            return {m.group(1)}
    achados = {m for m in _MODELO_PILHA.findall(texto) if m not in ("C", "D") or
               re.search(rf"(?:TIPO|MODELO|GRANDE|MEDIA|TAMANHO)\W*{m}\b", texto)}
    if not achados:
        achados = {v for k, v in _NOME_DA_PILHA.items()
                   if re.search(rf"PILHA[^,;.]*\b{k}\b|TAMANHO\W*(?:PILHA\W*)?{k}\b", texto)}
    return achados


# O que a fonte vende é a PEÇA para o produto, não o produto: "TINTA PARA
# PINCEL ATÔMICO", "PLÁSTICO PARA PASTA CATÁLOGO", "REFIL PARA CANETA".
_PECAS = ("TINTA", "REFIL", "PLASTICO", "SACO", "SUPORTE", "LAMINA", "CARGA",
          "PONTA", "ETIQUETA", "VISOR", "GRAMPO", "TAMPA", "CAPA", "ALMOFADA")
_PECA_PARA = re.compile(rf"^\W*(?:LOTE\W*\d+\W*)?({'|'.join(_PECAS)})S?\s+(?:PARA|P/|DE)\s+"
                        r"(?:[A-Z]+\s+){0,1}?([A-Z]+)")
# uso especializado que muda o produto quando o item não o pede
_USOS = {"CADERNO": ("CARTOGRAFIA", "DESENHO", "CALIGRAFIA"),
         "TESOURA": ("TOSQUIA", "PODA", "CIRURG"),
         "REGUA": ("BRAILLE", "ACO INOX"),
         "BORRACHA": ("PONTEIRA", "AMORTECEDOR"),
         "LANTERNA": ("CAPACETE",), "FITA": ("HOSPITALAR",)}


def _outro_uso(cabeca: str, item: str, ref: str) -> Achado | None:
    peca = _PECA_PARA.search(ref)
    if peca and _raiz(peca.group(2)) == _raiz(cabeca) and \
            _raiz(peca.group(1)) != _raiz(cabeca) and \
            _raiz(peca.group(1)) not in {_raiz(p) for p in _palavras(item)}:
        return (CONTRADIZ, "produto", f"a fonte vende {peca.group(1).lower()} para "
                f"{cabeca.lower()}, não o produto")
    # "TAMPA CAIXA D'ÁGUA 500 L" no item "CAIXA D'ÁGUA 500 L, COM TAMPA"
    if _cabeca(ref) == "TAMPA" and singular(cabeca) != "TAMPA" and \
            re.match(rf"\W*TAMPAS?\s+(?:PARA\s+|P/\s*|D[AEO]\s+)?{re.escape(cabeca)}", ref):
        return (CONTRADIZ, "produto", f"a fonte vende a tampa para {cabeca.lower()}, "
                "não o produto")
    for uso in _USOS.get(singular(cabeca), ()):
        if uso in ref and uso not in item:
            return (CONTRADIZ, "uso", f"{cabeca.lower()} de uso específico "
                    f"({uso.lower()}), que o item não pede")
    if singular(cabeca) == "FITA" and "TRANSPARENTE" in item:
        for outra in ("CREPE", "KRAFT"):
            if outra in ref and outra not in item and "TRANSPARENTE" not in ref:
                return (CONTRADIZ, "tipo", f"fita {outra.lower()}; o item pede "
                        "transparente")
    return None


def _com_outro_nome(cabeca: str, item: str, ref: str) -> bool:
    exige, escrita, nao_e = _OUTRO_NOME.get(singular(cabeca), ("", "", ""))
    return bool(escrita and re.search(exige, item) and re.search(escrita, ref)
                and not re.search(nao_e, ref))


def negada(ref: str, padrao: str) -> bool:
    """Toda menção é uma negação: "não magnético", "sem depósito"."""
    todas = len(re.findall(padrao, ref))
    negadas = len(re.findall(rf"\b(?:NAO|SEM)\s+(?:E\s+)?(?:{padrao})", ref))
    return todas > 0 and negadas >= todas


def segunda_palavra(produto: str, palavra: str) -> str | None:
    """Como a fonte escreve essa palavra do nome; `None` = do mesmo jeito."""
    return _SEGUNDA_PALAVRA.get((singular(produto), singular(palavra)))


def _tipo(item: str, nome: str, ref: str) -> Achado | None:
    cabeca = _cabeca(nome)
    if not cabeca:
        return None
    outro = _outro_uso(cabeca, item, ref)
    if outro is not None:
        return outro
    raizes = {_raiz(p) for p in _palavras(ref)}
    if not _tem(ref, raizes, cabeca) and not _com_outro_nome(cabeca, item, ref):
        da_fonte = _cabeca(ref)
        do_item = {_raiz(p) for p in _palavras(item)}
        # a fonte chama o produto por outro nome que o próprio item usa
        # ("PLÁSTICO PARA PLASTIFICAÇÃO" no item "POUCH PLÁSTICO…")
        if not da_fonte or _tem(item, do_item, da_fonte):
            return None
        return (AUSENTE, "produto",
                f"a fonte descreve {da_fonte.lower()} e não cita "
                f"{cabeca.lower()}, o produto do item")
    produto = singular(cabeca)
    tipos = _TIPOS.get(produto)
    if tipos:
        pedidos = {t for t, padrao in tipos.items() if re.search(padrao, nome)}
        if pedidos:
            da_ref = {t for t, padrao in tipos.items() if re.search(padrao, ref)}
            fortes = (da_ref & _TIPO_FORTE.get(produto, frozenset())) - {
                t for t, padrao in tipos.items() if re.search(padrao, item)}
            if fortes:
                return (CONTRADIZ, "tipo", f"{produto.lower()} "
                        f"{'/'.join(sorted(fortes))}; o item pede "
                        f"{'/'.join(sorted(pedidos))}")
            if not (pedidos & da_ref):
                pedido = "/".join(sorted(pedidos))
                if da_ref:
                    return (CONTRADIZ, "tipo", f"{produto.lower()} "
                            f"{'/'.join(sorted(da_ref))}; o item pede {pedido}")
                return (AUSENTE, "tipo", f"a fonte não diz o tipo; o item pede "
                        f"{produto.lower()} {pedido}")
    if produto == "PILHA":
        pedidos = _modelos_de_pilha(nome, campo=False)
        da_ref = _modelos_de_pilha(ref, campo=True)
        if pedidos and da_ref and not (pedidos & da_ref):
            return (CONTRADIZ, "modelo", f"pilha {'/'.join(sorted(da_ref))}; o "
                    f"item pede {'/'.join(sorted(pedidos))}")
    if tipos and pedidos:
        return None
    # A segunda palavra do nome é o que separa "BORRACHA PONTEIRA" de
    # "BORRACHA AMORTECEDOR" e "PASTA SUSPENSA" de "PASTA ABRASIVA".
    depois = _palavras(nome)
    depois = depois[depois.index(cabeca) + 1:]
    segunda = next((p for p in depois if len(p) > 2 and p not in _VAZIAS), "")
    if not segunda or segunda in _GENERICAS or len(segunda) < 4 or \
            produto in _SEM_QUALIFICADOR:
        return None
    outra = _SEGUNDA_PALAVRA_NAO_E.get((produto, singular(segunda)))
    achada = re.search(outra, ref) if outra and not re.search(outra, item) else None
    if achada:
        return (CONTRADIZ, "tipo", f"{cabeca.lower()} \"{achada.group(0).lower()}\" na "
                f"fonte; o item pede {cabeca.lower()} {segunda.lower()}")
    escrita = segunda_palavra(cabeca, segunda)
    dita = _tem(ref, raizes, segunda) if escrita is None else \
        re.search(escrita, ref) and not (escrita and negada(ref, escrita))
    if not dita:
        return (AUSENTE, "tipo", f"a fonte não diz se é {cabeca.lower()} "
                f"{segunda.lower()}, como o item pede")
    return None


# papel: "sulfite" × "para impressão A4 75 g" é equivalente comprovado pelos
# atributos (`equivalencia`) e o tipo já é confrontado em `atributos._papel`;
# grampo e clipe têm regra própria lá
_SEM_QUALIFICADOR = frozenset({"PAPEL", "GRAMPO", "CLIPE"})

# ---------------------------------------------------------------------------
# Medidas: pares (260 × 360) e medida única (18 mm, 50 cm)
# ---------------------------------------------------------------------------
_MM = {"MM": Decimal(1), "MILIMETRO": Decimal(1), "CM": Decimal(10),
       "CENTIMETRO": Decimal(10), "M": Decimal(1000), "MT": Decimal(1000),
       "MTS": Decimal(1000), "METRO": Decimal(1000)}
_UN = r"(MILIMETRO|CENTIMETRO|METRO|MTS|MT|MM|CM|M)?S?(?![A-WYZ0-9/²])"
_NUM = r"(\d{1,4}(?:[.,]\d{1,3})?)"
_DIMENSOES = re.compile(
    rf"(?<![\d.,/]){_NUM}\s*{_UN}\s*[X×]\s*{_NUM}\s*{_UN}(?:\s*[X×]\s*{_NUM}\s*{_UN})?")
_COM_UNIDADE = re.compile(
    # "ENCADERNAÇÃO,14MM": vírgula depois de letra é pontuação, não decimal
    rf"(?:(?<![\d.,/X])|(?<=[A-Z)][.,])){_NUM}\s*(MILIMETRO|CENTIMETRO|METRO|MTS|MT|MM|CM|M)S?(?![A-WYZ0-9/²])")
_ROTULADA = re.compile(
    r"(COMPRIMENTO|LARGURA|ALTURA|DIAMETRO|ESPESSURA|TAMANHO|PROFUNDIDADE)"
    r"(?:\s+(?:TOTAL|NOMINAL|MOLA|LAMINA|APROXIMAD[OA]))?\s*:?\s*(?:DE\s+)?"
    rf"{_NUM}\s*{_UN}")
_FOLGA = Decimal("0.05")
# largura × comprimento da fita são conferidos em `equivalencia`; formato do
# papel, em `atributos._papel`; traço da caneta não identifica o produto
_SEM_MEDIDA = frozenset({"FITA", "PAPEL", "CANETA", "MARCADOR", "MARCA",
                         "CORRETIVO", "PINCEL", "LAPIS"})
# "tamanho aproximado de 12 × 9 cm" admite o 12 × 8 de catálogo
_FOLGA_APROXIMADA = Decimal("0.12")
_ESPESSURA = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(MM|MICRAS?|MICRONS?)(?![A-Z])")
_FORMATO = {"A3": (Decimal(297), Decimal(420)), "A4": (Decimal(210), Decimal(297))}


def _dec(texto: str) -> Decimal:
    if re.fullmatch(r"\d{1,3}\.\d{3}", texto):
        texto = texto.replace(".", "")
    return Decimal(texto.replace(",", "."))


def _perto(a: Decimal, b: Decimal, folga: Decimal = _FOLGA) -> bool:
    return abs(a - b) <= max(a, b) * folga


# telha e chapa são vendidas em metros; a borracha "4,00 X 2,00" é em cm
_EM_METROS = re.compile(r"\bTELHA|\bMADEI?RITE|\bCOMPENSAD|\bCHAPA")


def _conjuntos(texto: str) -> list[tuple[tuple[Decimal, ...], bool]]:
    """Cada A × B (× C) do texto, do maior para o menor, e se a unidade foi
    escrita (em mm). Sem unidade, a escala fica em aberto."""
    saida = []
    for a, ua, b, ub, c, uc in _DIMENSOES.findall(texto):
        pares = [(a, ua), (b, ub)] + ([(c, uc)] if c else [])
        if any(_dec(n) == 0 for n, _ in pares):
            continue
        ultima = next((u for _, u in reversed(pares) if u), "")
        if not ultima and _EM_METROS.search(texto) and all(re.fullmatch(r"\d[.,]\d{2}", n) for n, _ in pares):
            ultima = "M"             # "TELHA 2.44X1.10"
        valores = tuple(sorted((_dec(n) * _MM.get(u or ultima, Decimal(1))
                                for n, u in pares), reverse=True))
        saida.append((valores, bool(ultima)))
    return saida


def _mesmas(item: tuple, item_un: bool, ref: tuple, ref_un: bool,
            folga: Decimal = _FOLGA) -> bool:
    n = min(len(item), len(ref))
    escalas = [Decimal(1)] if item_un and ref_un else \
        [Decimal(1), Decimal(10), Decimal("0.1")]
    return any(all(_perto(x, y * e, folga) for x, y in zip(item[:n], ref[:n]))
               for e in escalas)


def _texto_medida(valores) -> str:
    return " × ".join(format(v.normalize(), "f").replace(".", ",") for v in valores)


# ---------------------------------------------------------------------------
# Espessura da chapa: "TELHA 2.44X1.10 6MM", "BLOQUETE … 10CM"
# ---------------------------------------------------------------------------
_CHAPAS = frozenset({"TELHA", "MADERITE", "MADEIRITE", "BLOQUETE"})
_ESPESSURA_ROTULADA = re.compile(
    rf"(?:\bESPESSURA|\bALTURA|\bE\s*=|\bH\s*=)\s*:?\s*(?:DE\s+)?{_NUM}\s*{_UN}")


_LADO_ROTULADO = re.compile(
    rf"\b(?:COMPRIMENTO|LARGURA)\s*:?\s*(?:DE\s+)?{_NUM}\s*(?:{_UN})?"
    rf"|{_NUM}\s*{_UN}\s*(?:DE\s+)?(?:COMPRIMENTO|LARGURA)")


def _espessura_da_chapa(nome: str, ref: str) -> Achado | None:
    """Comprimento e largura iguais não fazem a mesma telha nem o mesmo piso:
    a espessura do nome também tem de estar na fonte. Vale o campo próprio;
    sem ele, a menor das três medidas; sem elas, a medida solta."""
    if singular(_cabeca(nome)) not in _CHAPAS:
        return None
    def finas(texto):
        livre = _LADO_ROTULADO.sub(" ; ", _DIMENSOES.sub(" ; ", texto))
        return [_dec(n) * _MM[u] for n, u in _COM_UNIDADE.findall(livre)
                if 0 < _dec(n) * _MM[u] <= 150]
    pedidas = finas(nome)
    if not pedidas:
        return None
    da_ref = [(_dec(n) * _MM.get(u, Decimal(1)), bool(u))
              for n, u in _ESPESSURA_ROTULADA.findall(ref) if _dec(n) > 0]
    da_ref = da_ref or [(v[-1], un) for v, un in _conjuntos(ref) if len(v) == 3]
    da_ref = da_ref or [(v, True) for v in finas(ref)]
    pedido = f"{_texto_medida([pedidas[0]])} mm"
    if not da_ref:
        return (AUSENTE, "espessura", f"a fonte não informa a espessura; o item pede {pedido}")
    if any(_confere(v, da_ref) for v in pedidas):
        return None
    return (CONTRADIZ, "espessura", f"{_texto_medida([da_ref[0][0]])} mm de espessura na "
            f"fonte; o item pede {pedido}")


def _dois_lados(valores, medidas, folga: Decimal) -> bool:
    """Largura e comprimento do item estão em DUAS medidas da fonte? Uma só
    não serve aos dois: 76 × 102 não é 76 × 76."""
    return any(_confere(valores[0], [a], folga) and _confere(valores[1], [b], folga)
               for i, a in enumerate(medidas) for j, b in enumerate(medidas) if i != j)


def _rotuladas(texto: str) -> list[tuple[Decimal, bool]]:
    """"largura: 90, comprimento: 120" — os campos do catálogo."""
    # o catálogo e o texto livre repetem o mesmo campo: conta uma vez só
    campos = {(rotulo, _dec(n) * _MM.get(u, Decimal(1)), bool(u))
              for rotulo, n, u in _ROTULADA.findall(texto) if _dec(n) > 0}
    return [(valor, un) for _, valor, un in sorted(campos)]


def _soltas(texto: str) -> list[tuple[Decimal, bool]]:
    """Medidas de um valor só: (valor, unidade escrita?)."""
    # o campo rotulado sai do texto antes: "largura: 76 mm" é UMA medida
    livre = _ROTULADA.sub(" ; ", texto)
    saida = [(_dec(n) * _MM[u], True) for n, u in _COM_UNIDADE.findall(livre)]
    return [(v, u) for v, u in saida if v > 0] + _rotuladas(texto)


def _confere(valor: Decimal, soltas, folga: Decimal = _FOLGA) -> bool:
    return any(_perto(valor, v * e, folga) for v, un in soltas
               for e in ((Decimal(1),) if un else
                         (Decimal(1), Decimal(10), Decimal("0.1"))))


def _espessuras(texto: str) -> set[Decimal]:
    """Espessura de filme, em mm (até 0,5): "0,05MM", "125 micras"."""
    saida = {_dec(n) / (1 if u == "MM" else 1000) for n, u in _ESPESSURA.findall(texto)}
    return {v for v in saida if 0 < v <= Decimal("0.5")}


def _espessura(nome: str, ref: str) -> Achado | None:
    pedidas, da_ref = _espessuras(nome), _espessuras(ref)
    if not pedidas or not da_ref or any(
            _perto(a, b) for a in pedidas for b in da_ref):
        return None
    return (CONTRADIZ, "espessura", f"{_texto_medida([min(da_ref)])} mm na fonte; o "
            f"item pede {_texto_medida([min(pedidas)])} mm")


def _mm_ou_cm(valor: Decimal) -> str:
    return f"{_texto_medida([valor])} mm" if valor < 100 else \
        f"{_texto_medida([valor / 10])} cm"


def _na_escala(valor: Decimal) -> str:
    """6000 → "6 m"; 250 → "25 cm"; 32 → "32 mm"."""
    if valor >= 1000:
        return f"{_texto_medida([valor / 1000])} m"
    return _mm_ou_cm(valor)


def _medida(item: str, nome: str, ref: str) -> Achado | None:
    if singular(_cabeca(nome)) in _SEM_MEDIDA:
        return None
    pedidos = _conjuntos(nome)
    folga = _FOLGA_APROXIMADA if "PROXIMAD" in item else _FOLGA
    if pedidos:
        da_ref = _conjuntos(ref)
        # "76 76 mm", "80 100 CM": o "×" se perde na cópia do edital
        da_ref += [((max(_dec(a), _dec(b)) * _MM[u], min(_dec(a), _dec(b)) * _MM[u]), True)
                   for a, b, u in re.findall(
                       r"(?<![\d.,])(\d{2,3}) (\d{2,3})\s*(MM|CM)(?![A-Z0-9])", ref)]
        soltas, rotuladas = _soltas(ref), _rotuladas(ref)
        for formato, medidas in _FORMATO.items():
            if re.search(rf"\b{formato}\b", ref) and not da_ref:
                da_ref.append((tuple(sorted(medidas, reverse=True)), True))
        for valores, un in pedidos:
            if any(_mesmas(valores, un, v, u, folga) for v, u in da_ref):
                return _espessura(nome, ref)
            if _dois_lados(valores, rotuladas if da_ref else soltas, folga):
                return _espessura(nome, ref)
        pedido = _texto_medida(pedidos[0][0])
        if da_ref:
            return (CONTRADIZ, "medida", f"{_texto_medida(da_ref[0][0])} na fonte; "
                    f"o item pede {pedido}")
        if len(soltas) >= 2:
            return (CONTRADIZ, "medida", "largura e comprimento da fonte não são "
                    f"os do item ({pedido})")
        return (AUSENTE, "medida", f"a fonte não informa a medida; o item pede {pedido}")
    do_nome = [v for v, _ in _soltas(nome)]
    if not do_nome:
        return None
    do_item = [v for v, _ in _soltas(item)]

    def aceitas(n: Decimal) -> list[Decimal]:
        # "35mm … Tamanho 32mm": o próprio item dá as duas; qualquer uma serve
        return [n] + [v for v in do_item if abs(v - n) <= n * Decimal("0.15")]

    soltas = _soltas(ref)
    em_mm = soltas + [(x, u) for valores, u in _conjuntos(ref) for x in valores]
    # A polegada da fonte CONFIRMA a medida em mm (vergalhão de 10 mm = 3/8"),
    # nunca a contradiz: a bitola nominal do PVC (25 mm = 3/4") não é conversão.
    # E só quando a fonte não dá ela mesma a medida em mm: no adaptador
    # "25 MM X 3/4"" a rosca de 19 mm não faz dele o adaptador de 20 mm.
    em_polegada = [(p * _MM_POR_POLEGADA, True)
                   for p in _polegadas(ref) + _fracoes_soltas(ref)]

    def confirmada(n: Decimal) -> bool:
        if any(_confere(v, em_mm) for v in aceitas(n)):
            return True
        return not any(n / 3 <= x <= n * 3 for x, _ in em_mm) and \
            any(_confere(v, em_polegada) for v in aceitas(n))

    conferidas = [n for n in do_nome if confirmada(n)]
    if conferidas:
        # Cada medida do nome é uma especificação: "TUBO 32 MM 6 M" com o tubo
        # de 25 mm × 6 m passava porque os 6 m conferiam. A que não confere
        # contradiz quando a fonte dá OUTRA medida da mesma ordem de grandeza,
        # que nenhuma medida do item explica; calada, não decide.
        usadas = [v for n in conferidas for v in aceitas(n)]
        for alvo in (n for n in do_nome if n not in conferidas):
            livres = [v for v, _ in soltas if alvo / 3 <= v <= alvo * 3
                      and not any(_perto(v, u) for u in usadas)]
            if livres:
                return (CONTRADIZ, "medida", f"{_na_escala(livres[0])} na fonte; "
                        f"o item pede {_na_escala(alvo)}")
        return None
    alvo = do_nome[0]
    pedido = _mm_ou_cm(alvo)
    outras = [v for v, _ in soltas if alvo / 3 <= v <= alvo * 3]
    if outras:
        return (CONTRADIZ, "medida",
                f"{_texto_medida([outras[0]])} mm na fonte; o item pede {pedido}")
    return (AUSENTE, "medida", f"a fonte não informa a medida; o item pede {pedido}")


# ---------------------------------------------------------------------------
# Polegada: 'DISCO DE DESBASTE 9"' × 'DISCO DE DESBASTE 7"'
# ---------------------------------------------------------------------------
# Cotação de 383 itens (auditoria de 31/12/2026, §7): o disco de 7" estava na
# cesta do de 9". A medida em polegada não era lida, e o disco passava.
_MM_POR_POLEGADA = Decimal("25.4")
# "9\"", "4,5\"", "3/8\"", "1 1/2\"", "1.1/2\"", "3/4 POL". O inteiro do misto
# tem um algarismo: em 'CA-50 3/8"' o 50 é a categoria do aço, não 50 3/8".
_POLEGADA = re.compile(
    r"(?<![\d/.,])(?:(\d)[\s.-]+(?=\d{1,2}\s*/))?"
    r"(?:(\d{1,2})\s*/\s*(\d{1,2})|(\d{1,2}(?:[.,]\d{1,2})?))"
    r"\s*(?:\"|”|“|''|POLEGADAS?(?![A-Z])|POL(?![A-Z]))")


def _polegadas(texto: str) -> list[Decimal]:
    saida = []
    for inteiro, num, den, solto in _POLEGADA.findall(texto):
        if num:
            if int(den) == 0:
                continue
            valor = Decimal(inteiro or 0) + Decimal(num) / Decimal(den)
        else:
            valor = _dec(solto)
        if valor > 0:
            saida.append(valor)
    return saida


# 'Vergalhão em aço CA- 50 5/16. Vara com 12m.' (catálogo real): a bitola em
# fração sem aspas. Só serve para CONFIRMAR a medida em mm, nunca para
# contradizer — sem aspas, "1/2" também é meio quilo.
_FRACAO_SOLTA = re.compile(
    r"(?<![\d/.,])(?:(\d)[\s.-]+(?=\d{1,2}\s*/))?([1-9]\d?)\s*/\s*(2|4|8|16|32|64)(?![\d/])")


def _fracoes_soltas(texto: str) -> list[Decimal]:
    return [Decimal(inteiro or 0) + Decimal(num) / Decimal(den)
            for inteiro, num, den in _FRACAO_SOLTA.findall(texto) if int(num) < int(den)]


def _texto_polegada(valor: Decimal) -> str:
    from fractions import Fraction

    fracao = Fraction(valor).limit_denominator(64)
    inteiro, resto = divmod(fracao, 1)
    partes = ([str(inteiro)] if inteiro else []) + ([f"{resto}"] if resto else [])
    return " ".join(partes or ["0"]) + '"'


def _polegada(nome: str, ref: str) -> Achado | None:
    """Polegada do nome contra polegada da fonte. A fonte só em milímetro (ou
    calada) não decide aqui: a bitola nominal não é a conversão exata."""
    pedidas, da_ref = _polegadas(nome), _polegadas(ref)
    if not pedidas or not da_ref:
        return None
    faltam = [p for p in pedidas if not any(_perto(p, r) for r in da_ref)]
    livres = [r for r in da_ref if not any(_perto(r, p) for p in pedidas)]
    if faltam and livres:
        return (CONTRADIZ, "medida", f"{_texto_polegada(livres[0])} na fonte; o "
                f"item pede {_texto_polegada(faltam[0])}")
    return None


# ---------------------------------------------------------------------------
# Ângulo: "JOELHO 90 GRAUS" × "JOELHO 45 GRAUS"
# ---------------------------------------------------------------------------
# Mesma auditoria: joelho de 45° na cesta do de 90°. `º` vira "o" na
# normalização (o `upper` vem antes da decomposição); "60 °C" e "60 GRAUS CELSIUS" são temperatura, e "920 GRAUS"
# (erro de digitação real) não é ângulo — não decide nada.
_GRAUS = re.compile(r"(?<![\d.,])(\d{2,3}(?:[.,]\d)?)\s*(?:°|GRAUS?(?![A-Z])|(?<=\d)[oO](?![A-Za-z]))"
                    r"(?!\s*(?:C(?![A-Z])|CELSIUS))")


def _angulos(texto: str) -> set[Decimal]:
    return {v for v in (_dec(n) for n in _GRAUS.findall(texto)) if 0 < v <= 360}


def _angulo(nome: str, ref: str) -> Achado | None:
    pedidos, da_ref = _angulos(nome), _angulos(ref)
    if not pedidos or not da_ref or pedidos & da_ref:
        return None
    return (CONTRADIZ, "ângulo", f"{_texto_medida([min(da_ref)])}° na fonte; o item "
            f"pede {'/'.join(_texto_medida([v]) + '°' for v in sorted(pedidos))}")


# ---------------------------------------------------------------------------
# Fita: largura e comprimento ("25 MM X 50 M" × "48MM X 50M")
# ---------------------------------------------------------------------------
def _fita(nome: str, ref: str) -> Achado | None:
    """A leitura e a folga são as da `equivalencia` (24 mm é a fita de 25 mm,
    48 mm não é): a fita não passa pela régua de medida genérica."""
    if singular(_cabeca(nome)) != "FITA":
        return None
    from . import equivalencia as eq

    do_item, da_ref = eq.atributos(nome), eq.atributos(ref)
    for lado, unidade in (("largura", "mm"), ("comprimento", "m")):
        pedidas, achadas = do_item.get(lado), da_ref.get(lado)
        if pedidas and achadas and not eq._perto(  # noqa: SLF001
                pedidas, achadas, eq._FOLGA[lado]):  # noqa: SLF001
            return (CONTRADIZ, lado, f"fita de {_texto_medida([min(achadas)])} {unidade} "
                    f"na fonte; o item pede {_texto_medida([min(pedidas)])} {unidade}")
    return None


# ---------------------------------------------------------------------------
# Numeração: "Nº 18", "N.15", "TAMANHO: Nº 12", "TAMANHO: 2"
# ---------------------------------------------------------------------------
_NUMERO = re.compile(r"(?<![A-Z])N(?:[Oo]?\s?[.°º]|[Oo](?=\s?\d)|\s(?=\d))\s*:?\s*"
                     r"(\d{1,3})(?![\d/.,]*\d)")
_NUMERO_CAMPO = re.compile(r"\b(?:TAMANHO|NUMERO)\s*:?\s*(\d{1,2})(?![\d/.,]|\s*(?:MM|CM|M|X|×)\b)")
# clipe tem regra própria (2/0) e fio de barbante é contagem
_SEM_NUMERO = frozenset({"CLIPE", "CLIP", "PAPEL"})


def _numero(item: str, nome: str, ref: str) -> Achado | None:
    if singular(_cabeca(nome)) in _SEM_NUMERO:
        return None
    pedidos = {int(n) for n in _NUMERO.findall(nome)}
    if not pedidos:
        return None
    da_ref = {int(n) for n in _NUMERO.findall(ref) + _NUMERO_CAMPO.findall(ref)}
    if singular(_cabeca(nome)) == "LAPIS" and re.search(r"\bHB", ref):
        da_ref.add(2)                # grafite nº 2 é o HB
    pedido = "/".join(str(n) for n in sorted(pedidos))
    if not da_ref:
        return (AUSENTE, "numeração",
                f"a fonte não informa o número; o item pede nº {pedido}")
    if not (pedidos & da_ref):
        return (CONTRADIZ, "numeração",
                f"nº {'/'.join(str(n) for n in sorted(da_ref))} na fonte; o item "
                f"pede nº {pedido}")
    return None


# ---------------------------------------------------------------------------
# Contagem que define o produto: folhas, divisórias, envelopes, matérias
# ---------------------------------------------------------------------------
# "P/100 FOLHAS", "C/100 ENVS": a barra depois de LETRA é abreviação; depois
# de número é fração ou alternativa ("45/50"), que o segundo grupo já lê
_N = r"(?:(?<![\d.,/])|(?<=[A-Z]/))(\d{1,4})(?:\s*/\s*(\d{1,4}))?\s*(?:\([^)]{1,25}\)\s*)?"
_CONTAGENS = {
    "folhas": (_N + r"(?:FOLHAS?|FLS?|FL)(?![A-Z])",
               r"(?:QUANTIDADE FOLHAS|CAPACIDADE(?: PERFURACAO)?)\s*:?\s*(\d{1,4})(?:/(\d{1,4}))?"),
    "divisórias": (_N + r"(?:DIV(?:ISORIAS?|ISOES)?|BOLSOS|COMPARTIMENTOS)(?![A-Z])", None),
    "envelopes": (_N + r"(?:A?ENVELOPES|ENVS?|SACOS|PLASTICOS|FOLHAS)(?![A-Z])",
                  r"CAPACIDADE\s*:?\s*(\d{1,4})()"),
    "fios": (_N + r"FIOS(?![A-Z])", r"FIOS\s*:?\s*(?:N\S{0,2}\s*)?(\d{1,2})()(?![\d%]|\s*%)"),
    "matérias": (_N + r"(?:MATERIAS?|MAT)(?![A-Z])", None),
}
# contagem de EMBALAGEM ("pacote com 100 folhas") é da apresentação
_DE_EMBALAGEM = re.compile(
    r"\b(?:PACOTE|PCT|RESMA|CAIXA|CX|BLOCO|EMBALAGEM)S?\W*(?:COM|C/|DE)?\s*\d+\s*"
    r"(?:FOLHAS?|FLS?)")


# "capacidade: 25 a 100", "grampeando de 30 a 100 fls": vale o MÁXIMO
_FAIXA_DE_FOLHAS = re.compile(
    r"(?<![\d.,/])\d{1,3}\s*(?:A|ATE)\s*(\d{1,4})(?=\s*(?:FOLHAS?|FLS?)(?![A-Z]))"
    r"|(?<=CAPACIDADE: )\d{1,3}\s*(?:A|ATE)\s*(\d{1,4})(?!\d)")

_EXTENSO = {p: str(i) for i, p in enumerate((
    "UM", "DOIS", "TRES", "QUATRO", "CINCO", "SEIS", "SETE", "OITO", "NOVE",
    "DEZ", "ONZE", "DOZE"), start=1)}
_POR_EXTENSO = re.compile(
    rf"\b({'|'.join(_EXTENSO)})(?=\s+(?:FIOS|MATERIAS|DIVISORIAS|DIVISOES|BOLSOS))")


def le_folhas(nome: str) -> bool:
    """`_contagem` consegue ler a quantidade de folhas neste nome de item?"""
    return bool(re.search(_CONTAGENS["folhas"][0], _DE_EMBALAGEM.sub(" ", nome)))


def _contagem(item: str, nome: str, ref: str) -> Achado | None:
    if singular(_cabeca(nome)) in ("PAPEL", "BLOCO", "RESMA"):
        return None
    limpo = _DE_EMBALAGEM.sub(" ", nome)
    ref = _POR_EXTENSO.sub(lambda m: _EXTENSO[m.group(1)], ref)
    ref = _FAIXA_DE_FOLHAS.sub(lambda m: m.group(1) or m.group(2), ref)
    ref = re.sub(r"\bCAPACIDADE\s*:?\s*ATE\s+(?=\d)", "CAPACIDADE: ", ref)
    conferidos: set[int] = set()          # posição do número no nome
    for rotulo, (livre, campo) in _CONTAGENS.items():
        # "100 FOLHAS" também casa em "envelopes": o MESMO trecho já conferido
        # não se pede de novo com outro nome (o perfurador "capacidade: 100"
        # caía aqui). "12 DIVISÓRIAS 12 ENVELOPES" são dois pedidos.
        achados = [m for m in re.finditer(livre, limpo) if m.start(1) not in conferidos]
        pedidos = {int(n) for m in achados for n in m.groups() if n}
        if not pedidos:
            continue
        da_ref = {int(n) for padrao in (livre, campo) if padrao
                  for par in re.findall(padrao, ref) for n in par if n}
        pedido = "/".join(str(n) for n in sorted(pedidos))
        if not da_ref:
            return (AUSENTE, rotulo, f"a fonte não informa a quantidade de {rotulo}; "
                    f"o item pede {pedido}")
        if not any(_perto(Decimal(a), Decimal(b)) for a in pedidos for b in da_ref):
            return (CONTRADIZ, rotulo,
                    f"{'/'.join(str(n) for n in sorted(da_ref))} {rotulo} na fonte; "
                    f"o item pede {pedido}")
        conferidos |= {m.start(1) for m in achados}
    return None


# ---------------------------------------------------------------------------
# Comprimento do rolo: "ROLO COM 25MT" × "ROLO 10 METROS"
# ---------------------------------------------------------------------------
_ROLO = re.compile(r"\bROLO\W*(?:COM|C/|DE|CONTENDO)?\s*(\d{1,4}(?:[.,]\d+)?)\s*"
                   r"(?:M|MT|MTS|METROS?)(?![A-Z0-9])")
_METROS = re.compile(r"(?<![\d.,])(\d{1,4}(?:[.,]\d+)?)\s*(?:M|MT|MTS|METROS?)(?![A-Z0-9²])")


def _rolo(item: str, nome: str, ref: str) -> Achado | None:
    pedido = _ROLO.search(nome)
    if not pedido:
        return None
    alvo = _dec(pedido.group(1))
    da_ref = [_dec(n) for n in _METROS.findall(ref)]
    if any(_perto(alvo, v) for v in da_ref):
        return None
    if not da_ref:
        return (AUSENTE, "comprimento do rolo",
                f"a fonte não informa o comprimento; o item pede {_texto_medida([alvo])} m")
    return (CONTRADIZ, "comprimento do rolo",
            f"rolo de {_texto_medida([max(da_ref)])} m; o item pede "
            f"{_texto_medida([alvo])} m")


# ---------------------------------------------------------------------------
# Embalagem: o preço é da unidade do item ou do conjunto?
# ---------------------------------------------------------------------------
_CONJUNTO = re.compile(
    r"\b(CAIXA|CX|PACOTE|PCT|PCTE|KIT|JOGO|EMBALAGEM|EMBALADA EM|CARTELA|FARDO|DISPLAY)S?\b"
    r"\W{0,3}(?:FECHADA\s+)?(?:COM|C/|C|CONTENDO|DE)?\W{0,3}(\d{1,4})\s*"
    r"(?:\([^)]{1,20}\)\s*)?(?!\d|[.,]\d|\s*(?:MM|CM|ML|KGS?|G|GR|GRAMAS|LTS?|L|LITROS?|M|MTS?|METROS|MICRAS|"
    # "caixa 4 x 2 pol", "caixa 4\" x 2\"": medida da caixa, não quantidade
    r"FOLHAS?|FLS?)\b|\s*(?:\"|”|'')?\s*[X×]\s*\d)")
_VARIOS_NA_CAIXA = re.compile(r"(?<!\d)(\d{1,2})\s*(?:\([^)]{1,15}\)\s*)?"
                              r"(?:RESMAS|PACOTES|PCTS?)\b")


def _embalagem(item: str, nome: str, ref: str, unidade_item: str,
               unidade_fonte: str, convertida: bool) -> Achado | None:
    if convertida:
        return None              # a fonte informou a capacidade e o preço foi dividido
    if unidade_item == "RESMA" and unidade_fonte == "CAIXA":
        varios = _VARIOS_NA_CAIXA.search(ref)
        return (CONTRADIZ if varios else AUSENTE, "embalagem",
                "o preço é da caixa" + (f" com {varios.group(1)} resmas" if varios else "")
                + "; o item pede a resma")
    if unidade_item != "UNIDADE" or _CONJUNTO.search(item):
        return None
    if unidade_fonte in ("PACOTE", "CAIXA"):
        return (AUSENTE, "embalagem",
                f"o preço é por {unidade_fonte.lower()} e a fonte não prova quantas "
                "unidades vêm nele; o item pede a unidade")
    if unidade_fonte != "UNIDADE":
        return None
    conjunto = _CONJUNTO.search(ref)
    if conjunto and int(conjunto.group(2)) > 1:
        return (AUSENTE, "embalagem",
                f"a fonte cita {conjunto.group(1).lower()} com {conjunto.group(2)} e "
                "não prova que o preço é de uma unidade só")
    return None


# ---------------------------------------------------------------------------
def avaliar(item: str, ref: str, *, unidade_item: str = "",
            unidade_fonte: str = "", convertida: bool = False) -> Achado | None:
    """
    O primeiro conflito entre as duas descrições (já em maiúsculas e sem
    acento), com a contradição prevalecendo sobre a omissão. `None` = nada
    contradiz nem falta.
    """
    nome = nome_do_item(item)
    achados = [a for a in (
        _tipo(item, nome, ref), _medida(item, nome, ref), _polegada(nome, ref),
        _angulo(nome, ref), _fita(nome, ref), _numero(item, nome, ref),
        _contagem(item, nome, ref), _rolo(item, nome, ref),
        _espessura_da_chapa(nome, ref),
        _embalagem(item, nome, ref, unidade_item, unidade_fonte, convertida))
        if a is not None]
    return next((a for a in achados if a[0] == CONTRADIZ),
                achados[0] if achados else None)
