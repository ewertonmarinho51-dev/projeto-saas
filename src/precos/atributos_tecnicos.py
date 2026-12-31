"""
Atributos técnicos de material elétrico, hidráulico e afins — o que a tabela
de unidades da `equivalencia` não lia (26/12/2026).

Medido na cotação real de 383 itens, em produção: as cestas traziam joelho de
45° no item de 90°, disjuntor de 6–32 A no de 63 A, bipolar no tripolar, DPS
de 20 kA no de 90 kA, interruptor de três seções no simples, conjunto montado
no "apenas módulo", bomba de 0,99 HP na de 3,75 HP e joelho de 25 mm × 3/4" no
de 32 mm × 3/4". O preço parecido escondia a troca: o CV ficava abaixo de 25%
e o item chegava "pronto".

Aqui só se LÊ o atributo; quem compara e decide é a `equivalencia`, com as
mesmas classes (diverge → incompatível; a fonte não diz → revisão). Cada
leitura só vale na família de produto em que tem sentido: "10 A" é corrente
no disjuntor e preposição no "700 A 750 G".
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

# --- ângulo de joelho e curva ------------------------------------------------
_COM_ANGULO = re.compile(r"(?<![A-Z])(JOELHOS?|COTOVELOS?|CURVAS?)(?![A-Z])")
# `º` vira "o" na normalização; "20 ºC" é temperatura, não ângulo
_ANGULO = re.compile(r"(?<![\d.,])(\d{2,3})\s*(?:°|[oO](?![A-Za-z])|GRAUS?|GR|G)(?![A-Z])"
                     r"(?!\s*C(?![A-Z]))")
_ANGULOS = frozenset({"11", "15", "22", "30", "45", "60", "87", "90", "135", "180"})

# --- corrente nominal --------------------------------------------------------
_ELETRICO = re.compile(
    r"(?<![A-Z])(DISJUNTO(?:R(?:ES)?)?|INTERRUPTOR(?:ES)?|TOMADAS?|PLUGUES?|CONTATOR(?:ES)?|"
    r"FUSIVE(?:L|IS)|RELES?|SECCIONADORAS?|BOIAS?|CHAVE ELETRICA)(?![A-Z])")
_AMP = r"(?:AMPERES?|AMPS?|A)(?![A-Z0-9])"
_FAIXA_A = re.compile(
    rf"(?<!\d)(?<!\d[.,])(\d{{1,3}})\s*(?:{_AMP})?\s*(?:ATE|A|-|–)\s*(\d{{1,3}})\s*{_AMP}")
# "10 A 250 V" é corrente; "10 A 50" é faixa ou preposição
_UM_A = re.compile(rf"(?<!\d)(?<!\d[.,])(\d{{1,3}}(?:,\d)?)\s*{_AMP}(?!\s+\d(?!\d{{2}}\s*V))")
_ROTULADA_A = re.compile(r"CORRENTE NOMINAL\s*:?\s*(?:DE\s+)?(\d{1,3})(?!\d|[.,]\d|\s*(?:A(?![A-Z])|KA|MA))")
_LIMITE = re.compile(r"(MINIM|SUPERIOR|INFERIOR|IGUAL|APROX|MAIOR|MENOR|ATE)[A-Z]*[\s:]*(?:DE|A|OU)?\s*$")

# --- protetor de surto e polos -----------------------------------------------
_DPS = re.compile(r"(?<![A-Z])(DPS|PROTE[A-Z]+ (?:CONTRA|DE) SURTOS?)(?![A-Z])")
_KA = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d)?)\s*KA(?![A-Z])")
_COM_POLOS = re.compile(r"(?<![A-Z])(DISJUNTO(?:R(?:ES)?)?|DPS|CONTATOR(?:ES)?|DIFERENCIA(?:L|IS)|"
                        r"SECCIONADORAS?)(?![A-Z])")
_POLOS = {"MONOPOLAR": 1, "UNIPOLAR": 1, "MONOFASICO": 1, "BIPOLAR": 2, "BIFASICO": 2,
          "TRIPOLAR": 3, "TRIFASICO": 3, "TETRAPOLAR": 4}
_POLO_NOME = re.compile(r"(?<![A-Z])(" + "|".join(_POLOS) + r")(?:ES|S)?(?![A-Z])")
_POLO_NUMERO = re.compile(r"(?<![\d.,])([1-4])\s*POLOS?(?![A-Z])"
                          r"|(?:NUMERO|QUANTIDADE)\s+(?:DE\s+)?POLOS\s*:?\s*([1-4])(?!\d)"
                          r"|(?<![\dA-Z.,])([1-4])P(?![A-Z0-9+]|\s*\+)")

# --- interruptor e tomada ----------------------------------------------------
_SEM_COMPOSICAO = re.compile(r"(?<![A-Z])(QUADRO|LUMINARIA|ABAJUR|EXTENSAO|DIFERENCIAL|BOIA)")
_EXTENSO = {"UM": 1, "UMA": 1, "DOIS": 2, "DUAS": 2, "TRES": 3, "QUATRO": 4}
_SECAO = re.compile(
    r"(?:(?<![\dA-Z.,/])(\d|UMA?|DOIS|DUAS|TRES|QUATRO)\s*(?:\((\d)\)\s*)?)?(?<![A-Z])(?:"
    r"INTERRUPTOR(?:ES)?\s+((?:BIPOLAR(?:ES)?\s+)?(?:SIMPLES|PARALELOS?|INTERMEDIARIOS?))"
    r"|TOMADAS?\s*(?:\(?(\d)\s*(?:MODULOS?\s*\)|(?=\(\s*2P))\s*\(?\s*)?(?:PADRAO|2P\s*\+\s*T))(?![A-Z])"
    r"(?:\s*\(\s*(\d)\s*(?:MODULOS?|TECLAS?|SECOES)\s*\))?")
# "Interruptor tipo: paralelo_(three-way), quantidade seções: 2": o catálogo dá
# o tipo e a quantidade em campos (27/12/2026: duas seções paralelas passavam
# por interruptor simples)
_SECAO_EM_CAMPOS = re.compile(
    r"INTERRUPTOR\W+TIPO\s*:?\s*((?:BIPOLAR\s+)?(?:SIMPLES|PARALELO|INTERMEDIARIO))(?![A-Z])"
    r"[^,]*,\s*QUANTIDADE SECOES\s*:?\s*([1-6])(?!\d)(?:\s*UN(?![A-Z]))?")
# o que pode haver entre duas seções do MESMO conjunto: corrente, tensão e a
# ligação ("+", "E", "COM", "CONJUGADO COM")
_LIGACAO = re.compile(r"(?:[^A-Z+]|(?<![A-Z])(?:CORRENTE|TENSAO|DE|A|V)(?![A-Z]))*"
                      r"(?:\+|(?<![A-Z])(?:E|COM|CONJUGADO COM)(?![A-Z]))\s*")
_APENAS_MODULO = re.compile(r"(?<![A-Z])(?:APENAS|SOMENTE|SO)\s+(?:O\s+)?MODULO")
_MODULO_DE = re.compile(r"(?<![A-Z])MODULO\s+(?:\d\s+)?(?:(?:DE|PARA)\s+)?(?:INTERRUPTOR|TOMADA)")
# placa, suporte, espelho, caixa ou a medida 4 × 2: é a peça montada, não o miolo
_CONJUNTO = re.compile(r"CONJUNTO MONTADO|(?<![A-Z])COM\s?PLACA|PLACA\s*\+|CONJUNTO (?:DE|PARA)"
                       r"|(?:PLACA E SUPORTE|SUPORTE E PLACA|E PLACA DE)(?![A-Z])|(?<![A-Z])ESPELHO"
                       r"|CAIXA (?:DE )?(?:SOBREPOR|EMBUTIR)|(?<![\d.,])4\s*\"?\s*X\s*2(?!\d|[.,]\d)")
# "sem placa", "exclusive placa e suporte": a peça que NÃO vem
_SEM_PECA = re.compile(r"(?<![A-Z])(?:SEM|EXCLUSIVE|EXCETO)\s+(?:PLACA|SUPORTE|ESPELHO|CAIXA)"
                       r"(?:\s*(?:E|OU|,|/)\s*(?:PLACA|SUPORTE|ESPELHO|CAIXA))*")
# "para caixa 4x2": onde o módulo cabe, não o que vem junto
_PARA_CAIXA = re.compile(r"(?<![A-Z])(?:PARA|P/|EM)\s*CAIXAS?(?:\s+(?:DE\s+)?[A-Z]+)?(?:\s*4\s*\"?\s*X\s*2\"?)?")
# "+ 1 TOMADA 4X2": tomada ligada ao conjunto sem repetir o padrão 2P+T
_MAIS_TOMADA = re.compile(r"(\+\s*(?:\d\s*)?TOMADAS?)(?=\s+(?:4\s*X\s*2|[12]0\s*A)(?![A-Z0-9]))")
_INSTALACAO = re.compile(r"(?<![A-Z])(EMBUTIR|SOBREPOR)")

# --- motor, quadro e prego ---------------------------------------------------
_MOTOR = re.compile(r"(?<![\d.,/])(?:(\d{1,3}(?:,\d{1,2})?)|(?:(\d)[.\s])?(\d)/(\d))\s*(?:HP|CV)(?![A-Z])")
_FAIXA_MOTOR = re.compile(r"\d\s*(?:HP|CV)?\s*(?:A|ATE|-)\s*$")
_DISJUNTORES = re.compile(r"(?<![\d.,])(\d{1,2})\s*DISJUNTORES"
                          r"|QUANTIDADE\s+(?:DE\s+)?(?:DISJUNTORES|CIRCUITOS)\s*:?\s*(\d{1,2})(?!\d)")
_PREGO = re.compile(r"(?<![\d.,/])(\d{2})\s*X\s*(\d{2})(?![\d])")

# --- fita: largura e comprimento fora do "19 MM X 20 M" ------------------------
_FITA_LARGURA = re.compile(
    r"LARGURA(?:\s+(?:NOMINAL|DA FITA|MINIMA))?\s*[:-]?\s*(?:CERCA\s+)?(?:DE\s+)?(\d{1,3}(?:[.,]\d{1,2})?)(?!\d)\s*(MM|CM|M(?![A-Z]))?"
    r"|(?<![\d.,])(\d{1,3}(?:[.,]\d{1,2})?)\s*(MM|CM)\s*(?:DE\s+)?LARGURA")
_FITA_COMPRIMENTO = re.compile(
    r"COMPRIMENTO(?:\s+(?:NOMINAL|DO ROLO|DA FITA|MINIMO))?\s*[:-]?\s*(?:DE\s+)?(\d{1,3}(?:[.,]\d{1,2})?)(?!\d)\s*(MM|CM|M(?![A-Z])|MTS?|METROS?)?"
    r"|(?<![\d.,])(\d{1,3}(?:[.,]\d{1,2})?)\s*(CM|METROS?|MTS?|M)\s*(?:DE\s+)?COMPRIMENTO")

# --- porta: medida do vão e portal ---------------------------------------------
_PORTA = re.compile(r"^\W*(?:\d+\W+)?(?:KIT\s+(?:DE\s+)?)?PORTAS?(?![A-Z])")
_N_PORTA = r"(\d{1,4}(?:[.,]\d{1,2})?)\s*(MM|CM|METROS?|MTS?|M)?(?![A-WYZ\d])"
_LADO = r"\s*(?:\(?(?:DE\s+)?(?:ALTURA|ALT|LARGURA|LARG|A|L)\)?\.?)?\s*"
_PORTA_PAR = re.compile(rf"(?<![\d.,]){_N_PORTA}{_LADO}X\s*{_N_PORTA}")
_PORTA_CAMPO = {lado: re.compile(rf"{lado}\s*:?\s*(?:DE\s+)?{_N_PORTA}")
                for lado in ("ALTURA", "LARGURA")}
_PECA_DO_PORTAL = r"(?:PORTAL|PORTAIS|BATENTES?|MARCOS?|CAIXILHOS?|CAIXONETES?|ADUELAS?|FORRAMENTOS?)(?![A-Z])"
_COM_PORTAL = re.compile(rf"(?<![A-Z]){_PECA_DO_PORTAL}|(?<![A-Z])PORTA PRONTA(?![A-Z])")
_SEM_PORTAL = re.compile(
    rf"(?<![A-Z])(?:SEM|EXCLUSIVE|EXCETO)\s+(?:O\s+|OS\s+)?{_PECA_DO_PORTAL}"
    rf"|(?<![A-Z])NAO\s+(?:INCLUI|INCLUSO|ACOMPANHA)\s+(?:O\s+|OS\s+)?{_PECA_DO_PORTAL}")

# --- tinta: base e uso viário --------------------------------------------------
_TINTA = re.compile(r"(?<![A-Z])(TINTAS?|ESMALTES?|VERNIZ|VERNIZES|PRIMER)(?![A-Z])")
_BASE_AGUA = re.compile(
    r"BASE\s*(?:DE\s+)?:?\s*AGUA(?![A-Z])|(?:EMULSIONAD|DISPERS)[AO]S?\s+EM\s+(?:MEIO\s+)?(?:AGUA|AQUOSO)"
    r"|DISPERSAO\s+AQUOSA|(?:DILUIVEL|DILUICAO|SOLUVEL)\s+(?:EM|COM)\s+AGUA")
_BASE_SOLVENTE = re.compile(r"BASE\s*(?:DE\s+)?:?\s*SOLVENTE|ESTIRENAD")
_USO_VIARIO = re.compile(
    r"(?:SINALIZACAO|DEMARCACAO)\s+(?:HORIZONTAL|VIARIA|RODOVIARIA|SINALIZACAO|DE\s+(?:TRANSITO|RODOVIAS?|VIAS?|TRAFEGO))")

# diâmetro soldável com rosca em polegada: `25 MM X 3/4"`
_MM_POR_FRACAO = re.compile(r"(?<![\d.,/])(\d{2,3})\s*(?:MM)?\s*X\s*(?:\d\s*[.\s]\s*)?\d/\d{1,2}")

NOME = {"angulo": "ângulo", "corrente": "corrente", "corrente_surto": "corrente de surto",
        "rede": "rede", "ponta": "encaixe", "flexibilidade": "condutor",
        "micragem": "espessura",
        "polos": "polos", "composicao": "composição", "montagem": "montagem",
        "instalacao": "instalação", "potencia_motor": "potência do motor",
        "disjuntores": "capacidade do quadro", "prego": "bitola do prego",
        "medida_porta": "medida da porta", "portal": "portal",
        "base_tinta": "base da tinta", "uso_tinta": "uso da tinta"}
# só a divergência declarada pesa: a fonte costuma omitir
SO_DIVERGENCIA = frozenset({"montagem", "instalacao", "base_tinta",
                            "rede", "ponta", "flexibilidade"})
# a fonte tem, o item não pediu: tinta de demarcação viária não é a de parede
REVERSAS = frozenset({"uso_tinta"})
# …menos o pedido expresso de "apenas o módulo": a fonte que se cala costuma
# ser a peça completa, e aí falta a prova
SO_MODULO = "só o módulo"
FOLGA = {"potencia_motor": Decimal("0.03")}      # 1 CV = 0,986 HP


def _dec(texto: str) -> Decimal | None:
    try:
        valor = Decimal(texto.replace(",", "."))
    except InvalidOperation:
        return None
    return valor.normalize() if valor > 0 else None


# --- trocas de produto achadas nas cestas (28/12/2026) -----------------------
# Conexão de esgoto × de água: o joelho de 75 mm de água fria custa dez vezes o
# de esgoto, e sozinho puxou a mediana do item. Marrom é a linha soldável de
# água, ainda que o catálogo diga "para rede hidráulica e esgoto".
_CONEXAO_PVC = re.compile(
    r"(?<![A-Z])(?:JOELHOS?|COTOVELOS?|CURVAS?|LUVAS?|CAPS?|TAMPAO|TAMPOES|BUCHAS?|"
    r"TES?|TUBOS?|JUNC(?:AO|OES)|REDUC(?:AO|OES)|CONEX(?:AO|OES)|ADAPTADOR(?:ES)?)(?![A-Z])")
# luva de couro marrom e tubo coletor de amostra não são da rede hidráulica
_HIDRAULICO = re.compile(r"(?<![A-Z])(?:PVC|SOLDAVE|ROSCAVE|HIDRAULIC|ESGOTO|ESG(?![A-Z])|DEFOFO|"
                         r"AGUA FRIA)")
_REDE_ESGOTO = re.compile(
    r"(?<![A-Z])(?:ESGOTOS?|ESG|SERIE (?:R|NORMAL)|OCRE|COLETOR(?:A|ES|AS)?|"
    r"AGUAS? PLUVIA(?:L|IS))(?![A-Z])|(?<!\d)(?:5688|7362|10569)(?!\d)")
_REDE_AGUA = re.compile(
    r"(?<![A-Z])AGUA\s+(?:FRIA|QUENTE|POTAVEL)|HIDRAULICA E ESGOTO|DEFOFO|(?<!\d)5648(?!\d)|"
    r"(?<![A-Z])(?:REDES?|PRUMADAS?|PRUMAS?|RAMA(?:L|IS)|DISTRIBUICAO|CONDUCAO)"
    r"\s+(?:PREDIA(?:L|IS)\s+)?(?:DE\s+)?AGUA(?!S?\s+PLUVIA)(?![A-Z])|"
    r"APLICACAO\s*:?\s*AGUA(?![A-Z])")
_MARROM = re.compile(r"(?<![A-Z])MARROM(?![A-Z])")
# as pontas da conexão: ponta e bolsa (PB) × duas bolsas (BB)
_PONTA_E_BOLSA = re.compile(r"(?<![A-Z])(?:PB|PONTA\s*(?:E|X|/|-)?\s*BOLSA)(?![A-Z])")
_DUAS_BOLSAS = re.compile(r"(?<![A-Z])(?:BB|BOLSA\s*(?:E|X|/|-)\s*BOLSA)(?![A-Z])")
# condutor flexível (classes 4 a 6 da NBR NM 280) × rígido (1 e 2)
_CONDUTOR = re.compile(r"(?<![A-Z])(?:CABOS?|FIOS?)(?![A-Z])")
_FLEXIVEL = re.compile(r"(?<![A-Z])FLEXIVE(?:L|IS)(?![A-Z])|"
                       r"(?<![A-Z])CLASSE\s*:?\s*[456](?!\d|[.,]\d|\s*KV)")
_RIGIDO = re.compile(r"(?<![A-Z])RIGID[OA]S?(?![A-Z])|"
                     r"(?<![A-Z])CLASSE\s*:?\s*[12](?!\d|[.,]\d|\s*KV)")
# cabo de 450/750 V sem cobertura é, por construção, de um condutor (NBR NM
# 247-3); qualquer sinal de cabo PP, paralelo, multipolar ou de rede desfaz isso
_CABO = re.compile(r"(?<![A-Z])CABOS?(?![A-Z])")
_750_V = re.compile(r"(?<![\d.,])750(?![\d.,]\d|\d)(?!\s*(?:MM|M(?:TS?|ETROS?)?(?![A-Z])|UN|KG|PECAS?))")
_OUTRO_CABO = re.compile(
    r"(?<![A-Z])(?:PP|PARALEL[OA]|(?:BI|TRI|TETRA|MULTI)POLAR(?:ES)?|[A-Z]*PLEX|DUPLO|TRIPLO|"
    r"VIAS|VEIAS|PARES|FASES|CORDAO|TORCID[OA]|TRANCAD[OA]|BLINDAD[OA]|ALUMINIO|"
    r"(?:DOIS|TRES|QUATRO)\s+(?:CONDUTORES|FIOS))(?![A-Z])|"
    r"(?<!\d)\d\s*X\s*\d|(?<![\d.,])(?:1|1[.,]0)\s*KV|(?<!\d)1[.]?000\s*V(?![A-Z])")
# espessura do filme da lona, em micra: "150 MICRA", "0,20 mm" e o campo do
# catálogo sem unidade ("espessura: 200", "espessura: 0,20")
_LONA = re.compile(r"(?<![A-Z])LONAS?(?![A-Z])")
_MICRAS = re.compile(r"(?<![\d.,])(\d{2,4})\s*(?:MICRAS?|MICRONS?|MICROMETROS?)(?![A-Z])")
_ESPESSURA_DA_LONA = re.compile(
    r"(?:ESPESSURA|(?<![A-Z])E\s*=)\s*:?\s*(?:DE\s+)?(\d{1,4}(?:[.,]\d{1,3})?)(?![\d.,]\d)"
    r"\s*(?:MM)?(?![A-Z])")
_FILME_EM_MM = re.compile(r"(?<![\d.,])(0[.,]\d{1,3})\s*MM(?![A-Z0-9])")   # "LONA PRETA 0,15 MM"


# Valor pedido que a fonte tem de COMPROVAR, ainda que a dimensão só conte na
# divergência. Joelho "soldável" que não diz a rede é, na prática, o de água:
# sem a prova, o de 40 mm para esgoto saía por R$ 21 em vez de R$ 2.
EXIGEM_PROVA = frozenset({SO_MODULO, "esgoto"})


def um_condutor_implicito(limpo: str) -> bool:
    """"CABO FLEXÍVEL DE COBRE 16 MM², PVC ANTICHAMA, 750 V" não escreve "1
    condutor", mas não há outra leitura (28/12/2026)."""
    return bool(_CABO.search(limpo) and _750_V.search(limpo)
                and not _OUTRO_CABO.search(limpo))


def _micragem(limpo: str) -> set[Decimal]:
    achadas = {_dec(n) for n in _MICRAS.findall(limpo)}
    achadas |= {(v * 1000).normalize() for n in _FILME_EM_MM.findall(limpo) if (v := _dec(n))}
    for texto in _ESPESSURA_DA_LONA.findall(limpo):
        valor = _dec(texto)
        if valor and valor <= 5:        # só pode ser milímetro
            achadas.add((valor * 1000).normalize())
        elif valor and valor >= 20:     # entre os dois, a unidade é incerta
            achadas.add(valor)
    return {v for v in achadas if v}


def _correntes(limpo: str) -> set[tuple[Decimal, Decimal]]:
    achadas = set()

    def _faixa(m):
        a, b = _dec(m.group(1)), _dec(m.group(2))
        if a and b and a < b:
            achadas.add((a, b))
            return " ; "
        return m.group(0)

    resto = _FAIXA_A.sub(_faixa, limpo)
    for m in _UM_A.finditer(resto):
        valor = _dec(m.group(1))
        if valor and not _LIMITE.search(resto[max(0, m.start() - 20):m.start()]):
            achadas.add((valor, valor))
    for texto in _ROTULADA_A.findall(resto):
        valor = _dec(texto)
        if valor:
            achadas.add((valor, valor))
    return achadas


def _composicoes(limpo: str) -> set[str]:
    """As seções do conjunto ("1 simples + 1 tomada"), pela MAIOR sequência
    ligada: "INTERRUPTOR SIMPLES - INTERRUPTOR SIMPLES + TOMADA" é o título
    seguido do conjunto, não três seções."""
    cadeias: list[dict[str, int]] = []
    fim = None
    for m in _SECAO.finditer(limpo):
        antes, entre_parenteses, tipo, modulos_a, modulos_b = m.groups()
        quantos = modulos_a or modulos_b or entre_parenteses or antes or "1"
        numero = _EXTENSO.get(quantos) or int(quantos) or 1
        if tipo is None:
            nome = "tomada"
        else:
            nome = re.sub(r"\s+", " ", tipo).lower().replace("bipolares", "bipolar")
            nome = nome if nome.endswith("simples") else nome.rstrip("s")
        ligada = (fim is not None and m.start() - fim <= 80
                  and _LIGACAO.fullmatch(limpo[fim:m.start()]))
        if not ligada:
            cadeias.append({})
        cadeias[-1][nome] = cadeias[-1].get(nome, 0) + numero
        fim = m.end()
    if not cadeias:
        return set()
    maior = max(sum(c.values()) for c in cadeias)
    return {" + ".join(f"{n} {nome}" for nome, n in sorted(c.items()))
            for c in cadeias if sum(c.values()) == maior}


def medidas_da_fita(limpo: str) -> tuple[Decimal | None, Decimal | None]:
    """(largura em mm, comprimento em m) escritos por extenso ou em campos:
    "18 mm de largura por 20 metros de comprimento", "Largura Nominal:12 MM"."""
    def _um(padrao, fatores):
        m = padrao.search(limpo)
        if not m:
            return None
        valor = _dec(m.group(1) or m.group(3))
        unidade = (m.group(2) or m.group(4) or "")
        return (valor * fatores.get(unidade[:2] if unidade in ("MM", "CM") else unidade[:1],
                                    Decimal(1))).normalize() if valor else None

    return (_um(_FITA_LARGURA, {"CM": Decimal(10), "M": Decimal(1000)}),
            _um(_FITA_COMPRIMENTO, {"MM": Decimal("0.001"), "CM": Decimal("0.01")}))


def _em_cm(numero: str, unidade: str) -> int | None:
    """Lado da porta em centímetros. Sem unidade, a escala sai do tamanho:
    2,10 é metro, 210 é centímetro e 2100 é milímetro."""
    valor = _dec(numero)
    if valor is None:
        return None
    if not unidade:
        unidade = "M" if valor < 10 else "CM" if valor < 400 else "MM"
    fator = {"MM": Decimal("0.1"), "CM": Decimal(1)}.get(unidade, Decimal(100))
    centimetros = round(valor * fator)
    return centimetros if 40 <= centimetros <= 500 else None


def _medida_da_porta(limpo: str) -> str | None:
    """O vão ("70 × 210 cm"). O campo repetido vale pelo ÚLTIMO: o catálogo
    abre com o padrão e o comprador escreve depois a medida que comprou."""
    lados = []
    for padrao in _PORTA_CAMPO.values():
        lidos = [cm for n, u in padrao.findall(limpo) if (cm := _em_cm(n, u))]
        lados.append(lidos[-1] if lidos else None)
    if None in lados:
        for a, ua, b, ub in _PORTA_PAR.findall(limpo):
            par = [_em_cm(a, ua), _em_cm(b, ub)]
            if None not in par:
                lados = par
                break
    if None in lados:
        return None
    return f"{min(lados)} × {max(lados)} cm"


def ler(limpo: str) -> dict[str, set]:
    """Dimensão → valores. `limpo` já vem em maiúsculas e sem acento."""
    limpo = limpo.replace("*", "")
    saida: dict[str, set] = {}
    if _COM_ANGULO.search(limpo) and "DISJUNTOR" not in limpo:
        saida["angulo"] = {f"{a}°" for a in _ANGULO.findall(limpo) if a in _ANGULOS}
        saida["diametro_rosca"] = {_dec(d) for d in _MM_POR_FRACAO.findall(limpo)}
    if _ELETRICO.search(limpo):
        saida["corrente"] = _correntes(limpo)
    if _DPS.search(limpo):
        saida["corrente_surto"] = {_dec(v) for v in _KA.findall(limpo)}
    # o quadro PARA disjuntores não tem polos; o disjuntor "compatível com
    # quadros de distribuição" tem
    com_polos = _COM_POLOS.search(limpo)
    if com_polos and "QUADRO" not in limpo[:com_polos.start()]:
        polos = {_POLOS[p] for p in _POLO_NOME.findall(limpo)}
        polos |= {int(a or b or c) for a, b, c in _POLO_NUMERO.findall(limpo)}
        saida["polos"] = {f"{n} polo(s)" for n in polos}
    if ("INTERRUPTOR" in limpo or "TOMADA" in limpo) and not _SEM_COMPOSICAO.search(limpo):
        saida["composicao"] = _composicoes(_SECAO_EM_CAMPOS.sub(
            r"\2 INTERRUPTOR \1 ;", _MAIS_TOMADA.sub(r"\1 2P+T", limpo)))
        montado = _PARA_CAIXA.sub(" ", _SEM_PECA.sub(" ", limpo))
        if _APENAS_MODULO.search(limpo):
            saida["montagem"] = {SO_MODULO}
        elif _CONJUNTO.search(montado):
            saida["montagem"] = {"conjunto montado"}
        elif _MODULO_DE.search(limpo):
            saida["montagem"] = {SO_MODULO}
        saida["instalacao"] = {i.lower() for i in _INSTALACAO.findall(limpo)}
    if "QUADRO" in limpo and "DISTRIBUIC" in limpo:
        saida["disjuntores"] = {f"{int(a or b)} disjuntores"
                                for a, b in _DISJUNTORES.findall(limpo)}
        saida["instalacao"] = {i.lower() for i in _INSTALACAO.findall(limpo)}
    if _CONEXAO_PVC.search(limpo) and _HIDRAULICO.search(limpo):
        if _MARROM.search(limpo):
            saida["rede"] = {"água"}
        else:
            saida["rede"] = {rede for rede, padrao in
                             (("água", _REDE_AGUA), ("esgoto", _REDE_ESGOTO))
                             if padrao.search(limpo)}
        saida["ponta"] = {ponta for ponta, padrao in
                          (("ponta e bolsa", _PONTA_E_BOLSA), ("duas bolsas", _DUAS_BOLSAS))
                          if padrao.search(limpo)}
    if _CONDUTOR.search(limpo):
        saida["flexibilidade"] = {tipo for tipo, padrao in
                                  (("flexível", _FLEXIVEL), ("rígido", _RIGIDO))
                                  if padrao.search(limpo)}
    if _LONA.search(limpo):
        saida["micragem"] = _micragem(limpo)
    if "PREGO" in limpo:
        saida["prego"] = {f"{a} × {b}" for a, b in _PREGO.findall(limpo)}
    if _PORTA.search(limpo):
        medida = _medida_da_porta(limpo)
        saida["medida_porta"] = {medida} if medida else set()
        if _SEM_PORTAL.search(limpo):
            saida["portal"] = {"não incluso"}
        elif _COM_PORTAL.search(limpo):
            saida["portal"] = {"incluso"}
    if _TINTA.search(limpo):
        saida["base_tinta"] = {nome for nome, padrao in
                               (("água", _BASE_AGUA), ("solvente", _BASE_SOLVENTE))
                               if padrao.search(limpo)}
        if _USO_VIARIO.search(limpo):
            saida["uso_tinta"] = {"sinalização viária"}
    potencias = set()
    for m in _MOTOR.finditer(limpo):
        antes = limpo[max(0, m.start() - 25):m.start()]
        if _LIMITE.search(antes) or _FAIXA_MOTOR.search(antes):
            continue                    # mínimo, máximo e faixa: `requisitos`
        inteiro_dec, inteiro, num, den = m.groups()
        if inteiro_dec:
            valor = _dec(inteiro_dec)
        elif int(den):
            valor = (Decimal(inteiro or 0) + Decimal(num) / Decimal(den)).normalize()
        else:
            valor = None
        if valor:
            potencias.add(valor)
    saida["potencia_motor"] = potencias
    return {k: {x for x in v if x is not None} for k, v in saida.items()
            if any(x is not None for x in v)}


def corrente_atende(do_item, da_fonte) -> bool:
    """Toda corrente pedida tem par na fonte.

    * faixa pedida × faixa da fonte: a mesma faixa ("10–50 A" e "60–100 A"
      são disjuntores de preços diferentes);
    * faixa pedida × valor: o valor cai dentro dela;
    * valor pedido × faixa: idem, salvo quando a fonte também diz o valor
      ("16 A … 6–32 A" é o disjuntor de 16 A, não o de 10 A)."""
    pontos = {f for f in da_fonte if f[0] == f[1]}

    def _tem(pedida) -> bool:
        a, b = pedida
        if a != b:
            return pedida in da_fonte or any(a <= p[0] <= b for p in pontos)
        if pontos:
            return pedida in pontos
        return any(x <= a <= y for x, y in da_fonte)

    return all(_tem(p) for p in do_item)
