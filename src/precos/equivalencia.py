"""
Equivalência entre o item pesquisado e o candidato que a fonte devolveu —
separar RECUPERAÇÃO de ELEGIBILIDADE.

A busca ampliada (sinônimos, siglas, variantes de unidade) existe para
trazer "papel para impressão A4 75 g, resma 500 folhas" quando o item diz
"papel sulfite A4 75 g/m², 500 folhas". Trazer não é aceitar: o candidato
só vira preço automático quando a descrição da fonte CONFIRMA os atributos
essenciais do item. Quatro classes, nesta ordem de força:

* **mesmo item** — mesmo código oficial, ou descrição fortemente semelhante
  com os atributos essenciais conferidos;
* **equivalente comprovado** — redação diferente, atributos essenciais
  (gramatura, volume, massa, concentração, contagem, formato…) iguais. Entra
  na cesta proposta como o mesmo item;
* **similar para revisão** — falta prova de um atributo essencial (a fonte
  não diz a gramatura, a caixa não diz quantas unidades). Fica com o
  servidor, com o motivo e o comparativo; nunca entra sozinho;
* **incompatível** — divergência essencial (90 g/m² contra 75 g/m², 10 L
  contra 20 L). Sai da elegibilidade.

Nada aqui chama IA nem olha preço: os atributos vêm do texto da fonte e do
item, e a régua é determinística. Item sem atributo quantificável não é
classificado (`None`): o casamento por descrição segue como sempre foi.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from . import atributos_tecnicos as tecnicos
from . import nome_do_produto

VERSAO = "2026-12-28.equivalencia.14"

MESMO_ITEM = "mesmo_item"
EQUIVALENTE = "equivalente"
SIMILAR = "similar"
INCOMPATIVEL = "incompativel"

ROTULO = {MESMO_ITEM: "mesmo item", EQUIVALENTE: "equivalente comprovado",
          SIMILAR: "similar para revisão", INCOMPATIVEL: "incompatível"}

# Identidade mínima de um equivalente comprovado: atributos essenciais
# iguais valem tanto quanto uma redação "fortemente semelhante" (0,6) do
# matching — e um pouco mais, para não depender do sinônimo.
IDENTIDADE_EQUIVALENTE = Decimal("0.75")
SEMELHANCA_MESMO_ITEM = Decimal("0.8")

# unidade lida → (dimensão, fator para a unidade base da dimensão)
_UNIDADES: dict[str, tuple[str, Decimal]] = {
    "G/M2": ("gramatura", Decimal(1)), "GM2": ("gramatura", Decimal(1)),
    "G/M": ("gramatura", Decimal(1)), "GRAMATURA": ("gramatura", Decimal(1)),
    "MG/ML": ("concentracao", Decimal(1)),
    "KG": ("massa", Decimal(1000)), "G": ("massa", Decimal(1)),
    "GR": ("massa", Decimal(1)), "GRAMAS": ("massa", Decimal(1)),
    "GRAMA": ("massa", Decimal(1)), "MG": ("massa", Decimal("0.001")),
    "MCG": ("massa", Decimal("0.000001")),
    "L": ("volume", Decimal(1000)), "LT": ("volume", Decimal(1000)),
    "LTS": ("volume", Decimal(1000)), "LITRO": ("volume", Decimal(1000)),
    "LITROS": ("volume", Decimal(1000)), "ML": ("volume", Decimal(1)),
    "W": ("potencia", Decimal(1)), "V": ("tensao", Decimal(1)),
    "VOLTS": ("tensao", Decimal(1)), "%": ("percentual", Decimal(1)),
    "FOLHAS": ("folhas", Decimal(1)), "FLS": ("folhas", Decimal(1)),
    "FL": ("folhas", Decimal(1)), "FOLHA": ("folhas", Decimal(1)),
    "MM2": ("secao", Decimal(1)),
    "COMPRIMIDOS": ("doses", Decimal(1)), "CPR": ("doses", Decimal(1)),
    "CAPSULAS": ("doses", Decimal(1)), "CAPS": ("doses", Decimal(1)),
}
_SIGLAS = sorted(_UNIDADES, key=len, reverse=True)
_QUANTIFICADO = re.compile(
    r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(" + "|".join(re.escape(s) for s in _SIGLAS)
    + r")(?![\w/])")
# Só A3–A6 pelo nome: "OFÍCIO" no catálogo é TIPO de papel
# ("SULFITE/APERGAMINHADO/OFÍCIO"), não formato. A dimensão em mm também
# prova o formato (297 x 210 = A4), pela tabela de `atributos`.
_FORMATO = re.compile(r"(?<![\w])(A[3-6])(?![\w])")
# resma sem contagem declarada é, por convenção do mercado, 500 folhas
_RESMA = re.compile(r"(?<![\w])RESMAS?(?![\w])")

# Designações que SÃO especificação (26/11/2026). Medido na cotação real de
# materiais de construção: "ARGAMASSA COLANTE AC 2" recebia AC-I e AC-III, e
# "BUCHA DE NYLON SEM ABA S6" recebia S4, S5, S8 e S10 — séries de produtos
# diferentes, CV acima de 30% e o item preso em revisão. A lista é curta e
# fechada de propósito: cada família tem sentido técnico conhecido.
#
# * classe da argamassa colante (NBR 14081): AC-I/AC-II/AC-III, AC1/AC 2…;
# * tamanho da bucha de fixação: S4, S6, S8, S10… (só em texto de BUCHA);
# * bitola em polegadas: 6", 1/2", 1.1/2", 3/4 POL (alicate, tubo, conexão);
# * seção do condutor elétrico: 2,5 mm², 4 mm².
_CLASSE_AC = re.compile(r"(?<![A-Z0-9])AC[\s-]?(III|II|I|[123])(?![IVX0-9])")
_ROMANO = {"I": "1", "II": "2", "III": "3"}
_TAMANHO_BUCHA = re.compile(r"(?<![A-Z0-9])S[\s-]?(\d{1,2})(?!\d|\s*/)")
# Água: a recarga do garrafão não é o fornecimento com vasilhame novo.
_RECARGA = re.compile(r"(?<![A-Z])(RECARGA|RETORNAVE(?:L|IS))(?![A-Z])")
_VASILHAME = re.compile(r"(?<![A-Z])(COM VASILHAME|VASILHAME INCLUSO|INCLUINDO VASILHAME|"
                        r"GARRAFAO NOVO|VASILHAME NOVO)(?![A-Z])")
# Bucha vendida em CONJUNTO com o parafuso: outro objeto que a bucha sozinha.
_COM_PARAFUSO = re.compile(r"(?<![A-Z])(COM|C/|E|\+)\s*PARAFUSOS?(?![A-Z])")
# O PRODUTO personalizado (gravação, logotipo): "personalizada conforme
# modelo", "personalizada com brasão", ", personalizada,". Não confunde com
# "lacre personalizado pelo fabricante" (medido no lote A, 26/11/2026).
_PERSONALIZADO = re.compile(
    r"PERSONALIZAD[OA]S?\s+(?:CONFORME|MEDIANTE|COM\s+(?:A\s+|O\s+)?(?:LOGO|BRAS|NOME|IMPRESS|GRAVA|ARTE))"
    r"|[,:;]\s*PERSONALIZAD[OA]S?\s*(?:[,;.]|$)")
# Cimento: tipo (CP I…CP V), adição (E/F/Z) e classe de resistência (25/32/40).
_CIMENTO_CP = re.compile(r"(?<![A-Z])CP\s*-?\s*(III|II|IV|V|I)\s*-?\s*([EFZ])?"
                         r"\s*-?\s*(25|32|40)?(?![A-Z0-9])")
# Fita: largura e comprimento ("25 MM X 50 M", "48X50"), com folga de medida.
_FITA_MEDIDA = re.compile(r"(?<![\d,.])(\d{2})\s*(?:MM)?\s*X\s*(\d{2,3}(?:\s*M(?:TS|ETROS)?)?(?![\dX])|\d\s*M(?:TS|ETROS?)?(?![A-Z\d]))")
# Cor declarada. Só DIVERGÊNCIA conta: a fonte que não diz a cor não perde
# a elegibilidade por isso (o catálogo omite a cor em muita descrição).
_CORES = {"BRANC": "branco", "PRET": "preto", "AZUL": "azul", "VERMELH": "vermelho",
          "VERDE": "verde", "AMAREL": "amarelo", "CINZ": "cinza", "MARRO": "marrom",
          "LARANJ": "laranja", "ROX": "roxo", "ROSA": "rosa", "INCOLOR": "incolor"}
_SORTIDAS = re.compile(r"(?<![A-Z])(SORTID|VARIAD|DIVERSAS CORES|CORES DIVERSAS|COLORID)")
# dimensões que NÃO exigem prova na fonte — só a divergência declarada vale
_SO_DIVERGENCIA = frozenset({"cor", "isolamento"}) | tecnicos.SO_DIVERGENCIA
# dimensões que valem também AO CONTRÁRIO: a fonte tem, o item não pediu
_REVERSAS = frozenset({"conjunto"}) | tecnicos.REVERSAS
# folga relativa na comparação (medida nominal: fita "24 X 50" é a de 25 mm)
_FOLGA = {"largura": Decimal("0.05"), "comprimento": Decimal("0.1"), **tecnicos.FOLGA}
# Produto definido pelo QUALIFICADOR: "água sanitária" não é "água de coco".
_PRODUTO_PELO_QUALIFICADOR = {
    "AGUA": frozenset({"SANITARIA", "MINERAL", "COCO", "DESTILADA", "OXIGENADA",
                       "DEIONIZADA", "DESMINERALIZADA", "TONICA", "SANITARIO"}),
    "CANETA": frozenset({"ESFEROGRAFICA", "INDICADOR", "LASER", "MARCADORA",
                         "MARCA", "HIDROGRAFICA", "CORRETIVA", "NANQUIM",
                         "TINTEIRO", "MARCADOR", "TOUCH", "STYLUS"}),
    # achado na auditoria do lote B (reservado): martelo de bola na cesta
    # do martelo de unha
    "MARTELO": frozenset({"UNHA", "BOLA", "BORRACHA", "PENA", "PICADOR",
                          "SOLDADOR", "MARRETA", "MACETA", "NYLON"}),
    # auditoria das cestas de produção (28/11/2026): "Bota de Unna" (curativo)
    # na cesta da bota de PVC e da bota de segurança
    "BOTA": frozenset({"UNNA", "PVC", "SEGURANCA", "BORRACHA", "COURO",
                       "ORTOPEDICA", "IMOBILIZADORA", "CIRURGICA"}),
    # cotação de 383 itens (27/12/2026): forro de PVC × forro de gesso, massa
    # acrílica (externa) × massa corrida (interna)
    "FORRO": frozenset({"PVC", "GESSO", "MINERAL", "ISOPOR", "MADEIRA"}),
    "MASSA": frozenset({"ACRILICA", "CORRIDA", "PLASTICA", "EPOXI", "MODELAR"}),
}

# "Forro Mesa … cor: branca" (toalha) na cesta do forro de PVC branco
_FORRO_DE_MESA = re.compile(r"(?<![A-Z])FORROS?\s+(?:(?:DE|PARA|P/)\s*)?MESAS?(?![A-Z])")

# A vírgula só impede a leitura quando separa casas de um número: em
# `VEDACAO,1"` (planilha real) ela pontua, e a polegada tem de ser lida.
_POLEGADA = re.compile(
    r"(?<![\d/])(?<!\d[.,])(?:(\d{1,2})(?:[.,\s-]+(\d{1,2})/(\d{1,2}))?|(\d{1,2})/(\d{1,2}))"
    r"\s*(?:\"|”|“|''|POLEGADAS?(?![A-Z])|POL(?![A-Z]))")


# Conexões hidráulicas e elétricas (28/11/2026). Em produção, o item "BUCHA
# DE REDUÇÃO DE PVC, SOLDÁVEL, CURTA 60X50MM" tinha na CESTA buchas de 40 ×
# 32, 32 e 25 mm: "60X50MM" não virava atributo, e só a redação decidia. O
# diâmetro (par A × B na redução, um valor no resto) é especificação: tem de
# ser o mesmo. Curta × longa, também.
_CONEXAO = re.compile(
    r"(?<![A-Z])(BUCHAS? DE REDUC|BUCHA REDUC|REDUC(?:AO|OES)|LUVAS?|JOELHOS?|CURVAS?|"
    r"TES?(?= )|ADAPTADOR(?:ES)?|NIPLES?|CONEXA?O(?:ES)?|TAMPAO|CAP(?= )|UNIAO|"
    r"REGISTRO|TUBOS?|ELETRODUTOS?)(?![A-Z])")
_PAR_DE_DIAMETROS = re.compile(
    r"(?<!\d)(?<!\d[.,])(\d{2,3}(?:[.,]\d)?)\s*(?:MM)?\s*X\s*(\d{2,3}(?:[.,]\d)?)"
    r"(?!\d|[.,]\d)\s*(?:MM)?(?!\s*X)")
_DIAMETRO_UNICO = re.compile(
    r"(?:DIAMETRO(?:\s+NOMINAL)?\s*:?\s*|(?<![A-Z])DN\s*:?\s*)(\d{2,3}(?:[.,]\d)?)(?!\s*X)"
    r"|(?<![\d,.X])(?<!X )(\d{2,3})\s*MM(?![\d2X])(?!\s*X)")
# "20MM X 1/2", "20 MM S 1/2" (planilha real) e "25 X 1.1/2": o lado roscado da
# conexão é em polegada mesmo sem as aspas. Só depois do diâmetro em mm; em 7
# de 8 joelhos do item 233 (27/12/2026) a bitola contava como não informada.
_ROSCA_SEM_ASPAS = re.compile(
    r"(?<!\d)\d{2,3}\s*(?:MM)?\s*[XS]\s*(?:(\d)\s*[.\s-]\s*)?([1-7])\s*/\s*([248])(?![\d/])")
# "tensão nominal: 250" no campo do catálogo do interruptor e da tomada
_TENSAO_EM_CAMPO = re.compile(r"TENSAO NOMINAL\s*:?\s*(110|127|220|250)(?!\d|[.,/]\d|\s*(?:V|/|A\s))")
# "20,0 MM OU 25,0 MM": a barra de 25 custa perto de 60% a mais que a de 20, e a
# média das duas não é o preço de nenhuma. Quem escolhe a bitola é o órgão.
_BITOLAS_ALTERNATIVAS = re.compile(
    r"(?<![\d,.])\d{1,2}(?:[.,]\d)?\s*(?:MM)?\s+OU\s+\d{1,2}(?:[.,]\d)?\s*MM(?![\d2])")
# "Comprimento Bolsa: 32 MM" é o encaixe, não o tubo: um tubo de 25 mm com bolsa
# de 32 mm entrou na cesta do tubo de 32 mm (produção, 27/12/2026).
_MEDIDA_DO_ENCAIXE = re.compile(
    r"(?:(?:COMPRIMENTO|PROFUNDIDADE)\s+(?:D[AE]\s+)?BOLSA|ESPESSURA\s+(?:D[AE]\s+)?PAREDES?)"
    r"\s*:?\s*\d+(?:[.,]\d+)?\s*(?:MM)?")
_REDUCAO = re.compile(r"(?<![A-Z])REDUC")
_CURTA_LONGA = re.compile(r"(?<![A-Z])(CURTA|LONGA)(?![A-Z])")

# Auditoria das cestas de produção (28/11/2026), as classes de referência
# falsa que a redação deixava passar:
# * vergalhão CA-50 de 6,3/8/10/32 mm com barras de 1/2", 3/8", 5/8" e CA-25
#   (bitola em fração sem aspas: "vergalhão 1/2 - 12m");
# * cabo de 3 condutores com cabo unipolar; cabo isolado com cabo NU;
# * cadeado de 25 mm com 30, 36, 40 e 55 mm;
# * aditivo de pega normal com acelerador de pega.
_ACO = re.compile(r"(?<![A-Z])(VERGALH|ACO CA|BARRA DE ACO|BARRAS DE ACO)")
_CATEGORIA_ACO = re.compile(r"(?<![A-Z0-9])CA\s*-?\s*(25|50|60)(?!\d)")
_BITOLA_ACO_MM = re.compile(
    r"(?<![\d,.])(\d{1,2}(?:[.,]\d)?)\s*MM(?![\d2])"
    r"|BITOLA\s*:?\s*(\d{1,2}(?:[.,]\d)?)(?!\d|[.,]\d|\s*/|\s*MM2)")
_FRACAO_SOLTA = re.compile(r"(?<![\d/.,])(?:(\d)\s*[.\s-]\s*)?(\d)\s*/\s*(\d{1,2})(?![\d/])")
# bitola nominal do aço para concreto (NBR 7480): polegada → mm
_POL_ACO = {Decimal("0.25"): Decimal("6.3"), Decimal("0.3125"): Decimal("8"),
            Decimal("0.375"): Decimal("10"), Decimal("0.5"): Decimal("12.5"),
            Decimal("0.625"): Decimal("16"), Decimal("0.75"): Decimal("20"),
            Decimal("1"): Decimal("25"), Decimal("1.25"): Decimal("32")}
_CONDUTORES = re.compile(
    r"(?<!\d)(\d)\s*(?:CONDUTOR(?:ES)?|VIAS|POLOS)(?![A-Z])"
    r"|QUANTIDADE\s+(?:DE\s+)?CONDUTORES\s*:?\s*(\d)"
    r"|(?<![\d,.])(\d)\s*X\s*\d{1,3}(?:[.,]\d+)?\s*MM2")
_UNIPOLAR = re.compile(r"(?<![A-Z])(UNIPOLAR|1 CONDUTOR|SINGELO)(?![A-Z])")
# cabo de ligação aérea: "MULTIPLEX QUADRIPLEX 3 FASES X 1 NEUTRO 16 MM²" não é
# o cabo de um condutor de 16 mm² (28/12/2026)
_MULTIPLEX = (("QUADR", "4"), ("TRIPLEX", "3"), ("DUPLEX", "2"))
_UM_CONDUTOR = frozenset({"1 condutor(es)"})
_CABO_NU = re.compile(r"(?<![A-Z])(NU|NUS)(?![A-Z])")
_ISOLADO = re.compile(r"(?<![A-Z])(ISOLAC|ISOLAD|ANTICHAMA|ANTI-CHAMA|BWF|PVC)")
_LARGURA_CADEADO = re.compile(
    r"LARGURA\s*(?:DE\s*)?:?\s*(\d{2,3})(?:\s*MM)?(?![\d,.])|TAMANHO\s*:?\s*(\d{2})\s*MM")
# Lâmpada e haste (cotação real, 29/11/2026): o item "LÂMPADA LED 40W, BASE
# E27" ficou pronto com tubos LED de 18 W base G13 cuja descrição dizia
# "equivalência: fluorescente de 40w"; a haste de aço de 6 m recebeu hastes
# de 2,4 e 3 m.
_EQUIVALENCIA_LAMPADA = re.compile(
    r"EQUIVAL\w*\s*:?\s*(?:A\s+)?(?:UMA?\s+)?(?:LAMPADA\s+)?"
    r"(?:FLUORESCENTE|INCANDESCENTE|HALOGEN\w*|TUBULAR|COMPACTA|CONVENCIONAL)?\s*"
    r"(?:DE\s+)?\d{1,3}(?:[.,]\d)?\s*W(?![A-Z])")
_POTENCIA_ROTULADA = re.compile(
    r"POTENCIA(?:\s+NOMINAL)?\s*:?\s*(\d{1,3}(?:[.,]\d)?)(?!\d|[.,]\d|\s*(?:V|%|MM|CM|LM|K\b))")
_BASE_LAMPADA = re.compile(
    r"(?<![A-Z0-9])(E\s?27|E\s?14|E\s?40|G\s?13|G\s?5|GU\s?10|GU\s?5[.,]3|G\s?9|B\s?22|R7S|G\s?24)(?![A-Z0-9])")
_COMPRIMENTO_HASTE = re.compile(
    r"(?<![\d,.])(\d[.]\d{3}|\d{3,4}|\d{1,2}(?:[.,]\d{1,2})?)\s*(MM|M|METROS?)?(?=\s*(?:DE\s+)?COMPRIMENTO)"
    r"|COMPRIMENTO\s*:?\s*(?:DE\s+)?(\d[.]\d{3}|\d{3,4}|\d{1,2}(?:[.,]\d{1,2})?)\s*(MM|M|METROS?)?(?![\d])")
_PEGA = re.compile(r"(?<![A-Z])(ACELERADOR DE PEGA|PEGA\s+(?:ULTRA\s*-?\s*RAPIDA|ULTRARRAPIDA|RAPIDA|NORMAL))")

_RUIDO = {"DE", "DA", "DO", "DAS", "DOS", "PARA", "COM", "SEM", "EM", "E",
          "TIPO", "ESPECIFICACAO", "MATERIAL", "COR", "UNIDADE"}


def _palavras(texto) -> set[str]:
    limpo = "".join(c if c.isalnum() else " " for c in _norm(texto))
    return {p for p in limpo.split() if len(p) > 2 and not p.isdigit()
            and p not in _RUIDO}


def _nucleo(descricao: str) -> set[str]:
    """A primeira palavra significativa do item — o nome do produto
    ("PAPEL", "AGUA", "BLOCO"), que a fonte equivalente tem de repetir."""
    limpo = "".join(c if c.isalnum() else " " for c in _norm(descricao))
    for palavra in limpo.split():
        if len(palavra) > 2 and not any(ch.isdigit() for ch in palavra)                 and palavra not in _RUIDO:
            return {palavra}
    return set()


# dimensões de CONTEÚDO DA EMBALAGEM (ver `classificar`)
_EMBALAGEM = frozenset({"folhas", "doses"})


# ---------------------------------------------------------------------------
# Conflito de OBJETO (13/11/2026): vale mesmo quando o item não tem atributo
# quantificável. Medido na cesta do "analisador bioquímico": o automático
# trazia "Analisador Automatizado de Bioquímica — 12 MES" (locação) e o
# analisador de HEMATOLOGIA. Os dois saem da série, aqui e no "Pôr na cesta"
# (`cotacoes._impedimento_de_inclusao`), pela MESMA regra.
# ---------------------------------------------------------------------------
_PALAVRAS_DE_LOCACAO = ("LOCAC", "ALUGU", "COMODAT", "ARRENDAM")
_PALAVRAS_DE_SERVICO = ("MANUTENC", "PRESTAC", "SERVICO", "ASSISTENC",
                        "CALIBRAC", "CONSERTO", "REPARO")
# unidade que mede TEMPO, não coisa: "12 MES" é locação mensal
_UNIDADES_DE_PERIODO = frozenset({"MES", "MESES", "MENSAL", "MENSALIDADE",
                                  "DIA", "DIAS", "DIARIA", "DIARIAS", "HORA",
                                  "HORAS", "ANO", "ANUAL", "SEMANA"})
# adjetivos que não distinguem o produto: ficam de fora do "qualificador"
_GENERICOS = frozenset({
    "AUTOMATICO", "AUTOMATICA", "SEMIAUTOMATICO", "SEMIAUTOMATICA",
    "SEMI", "AUTOMATIZADO", "AUTOMATIZADA", "PORTATIL", "DIGITAL",
    "ELETRONICO", "ELETRONICA", "ELETRICO", "ELETRICA", "COMPLETO",
    "COMPLETA", "NOVO", "NOVA", "COMPACTO", "COMPACTA", "MULTIPARAMETRICO",
    "MULTIPARAMETRICA", "MODELO", "MARCA", "REFERENCIA", "PROFISSIONAL",
    "INDUSTRIAL", "SIMPLES", "PADRAO", "MANUAL", "UNIVERSAL"})
# terminação de qualificador de ÁREA/ESPECIALIDADE: hematológico,
# bioquímica, cirúrgica, endodôntico, higiênico, odontologia…
_SUFIXOS_DE_AREA = ("ICO", "ICA", "ICOS", "ICAS", "IA", "IAS")


def _sequencia(texto) -> list[str]:
    limpo = "".join(c if c.isalnum() else " " for c in _norm(texto))
    return [p for p in limpo.split() if len(p) > 2 and p.isalpha()
            and p not in _RUIDO]


def natureza_do_objeto(descricao, unidade="") -> str:
    """"compra", "locação" ou "serviço", pela CABEÇA da descrição (as três
    primeiras palavras: "Locação de analisador", "Manutenção do…") e pela
    unidade de tempo. "Ar condicionado … com instalação" continua compra."""
    cabeca = _sequencia(descricao)[:3]
    if any(p.startswith(_PALAVRAS_DE_LOCACAO) for p in cabeca):
        return "locação"
    if any(p.startswith(_PALAVRAS_DE_SERVICO) for p in cabeca):
        return "serviço"
    if _norm(unidade).strip(" .") in _UNIDADES_DE_PERIODO:
        return "locação"
    return "compra"


def _nome_e_qualificador(descricao) -> tuple[str | None, str | None]:
    palavras = [p for p in _sequencia(descricao) if p not in _GENERICOS]
    if not palavras:
        return None, None
    return palavras[0], (palavras[1] if len(palavras) > 1 else None)


def _mesma(a: str, b: str) -> bool:
    return a[:6] == b[:6] if min(len(a), len(b)) > 6 else a == b


def conflito_de_objeto(descricao_item, descricao_fonte, *, unidade_item="",
                       unidade_fonte="") -> str:
    """O motivo do conflito entre o objeto do item e o da fonte, ou "".

    * natureza: compra × locação × serviço;
    * especificação concorrente: a fonte é o mesmo produto ("ANALISADOR"),
      com outro qualificador de área ("HEMATOLÓGICO") e sem o do item
      ("BIOQUÍMICO"). Qualificador ausente na fonte não é conflito — fica
      para a equivalência por atributo ou para a revisão."""
    do_item = natureza_do_objeto(descricao_item, unidade_item)
    da_fonte = natureza_do_objeto(descricao_fonte, unidade_fonte)
    if do_item != da_fonte:
        return f"objeto diferente: {da_fonte} na fonte, {do_item} no item"
    if (_norm(descricao_item).lstrip().startswith("FORRO")
            and _FORRO_DE_MESA.search(_norm(descricao_fonte))
            and not _FORRO_DE_MESA.search(_norm(descricao_item))):
        return "produto diferente: forro de mesa na fonte, não no item"
    nome_item, qual_item = _nome_e_qualificador(descricao_item)
    nome_fonte, qual_fonte = _nome_e_qualificador(descricao_fonte)
    exclusivos = _PRODUTO_PELO_QUALIFICADOR.get(nome_item or "")
    if exclusivos and nome_fonte == nome_item and qual_item in exclusivos:
        da_fonte = set(_sequencia(descricao_fonte)) & exclusivos
        if da_fonte and qual_item not in da_fonte:
            outro = sorted(da_fonte)[0].lower()
            return (f"produto diferente: {nome_item.lower()} {outro} na fonte, "
                    f"{nome_item.lower()} {qual_item.lower()} no item")
    if not (nome_item and nome_fonte and qual_item and qual_fonte):
        return ""
    if not _mesma(nome_item, nome_fonte) or _mesma(qual_item, qual_fonte):
        return ""
    if not qual_fonte.endswith(_SUFIXOS_DE_AREA):
        return ""
    if any(_mesma(qual_item, p) for p in _sequencia(descricao_fonte)):
        return ""                       # "… de bioquímica e hematologia"
    return (f"especificação diferente: {qual_fonte.lower()} na fonte, "
            f"{qual_item.lower()} no item")


def _norm(texto) -> str:
    base = unicodedata.normalize("NFKD", str(texto or "").upper())
    base = "".join(c for c in base if not unicodedata.combining(c))
    return base.replace("²", "2").replace("³", "3")


def _formato_da_dimensao(limpo: str) -> str | None:
    from . import atributos as attr

    medida = attr._DIMENSAO.search(limpo)  # noqa: SLF001
    if not medida:
        return None
    par = attr._par(int(medida.group(1)), int(medida.group(2)))  # noqa: SLF001
    for nome, dimensao in attr.FORMATOS.items():
        if attr._mesmo_formato(par, attr._par(*dimensao)):  # noqa: SLF001
            return nome
    return None


def _numero(texto: str) -> Decimal | None:
    try:
        return Decimal(texto.replace(",", "."))
    except InvalidOperation:
        return None


def atributos(*textos) -> dict[str, frozenset]:
    """Dimensão → valores na unidade base. "75 g/m²" → {"gramatura": {75}}."""
    saida: dict[str, set] = {}
    for texto in textos:
        limpo = _norm(texto)
        if "LAMPADA" in limpo:
            # "equivalência: fluorescente de 40w" descreve O QUE o produto
            # substitui, não a potência dele (produção, 29/11/2026: tubo LED
            # de 18 W na cesta da lâmpada de 40 W)
            limpo = _EQUIVALENCIA_LAMPADA.sub(" ", limpo)
        for numero, sigla in _QUANTIFICADO.findall(limpo):
            valor = _numero(numero)
            if valor is None or valor <= 0:
                continue
            dimensao, fator = _UNIDADES[sigla]
            saida.setdefault(dimensao, set()).add((valor * fator).normalize())
        for formato in _FORMATO.findall(limpo):
            saida.setdefault("formato", set()).add(formato)
        formato = _formato_da_dimensao(limpo)
        if formato:
            saida.setdefault("formato", set()).add(formato)
        if _RESMA.search(limpo) and "folhas" not in saida:
            saida.setdefault("folhas", set()).add(Decimal(500))
        for classe in _CLASSE_AC.findall(limpo):
            saida.setdefault("classe", set()).add("AC-" + _ROMANO.get(classe, classe))
        if "BUCHA" in limpo:
            for tamanho in _TAMANHO_BUCHA.findall(limpo):
                saida.setdefault("tamanho", set()).add(f"S{int(tamanho)}")
        if "AGUA" in limpo:
            if _VASILHAME.search(limpo):
                saida.setdefault("fornecimento", set()).add("com vasilhame")
            elif _RECARGA.search(limpo):
                saida.setdefault("fornecimento", set()).add("recarga")
        if _PERSONALIZADO.search(limpo):
            # personalização (gravação, logotipo) é serviço agregado ao produto
            saida.setdefault("conjunto", set()).add("personalizado")
        if "BUCHA" in limpo and _COM_PARAFUSO.search(limpo):
            saida.setdefault("conjunto", set()).add("com parafuso")
        if "CIMENTO" in limpo:
            for tipo, adicao, classe in _CIMENTO_CP.findall(limpo):
                saida.setdefault("cimento_tipo", set()).add(f"CP {tipo}")
                if adicao:
                    saida.setdefault("cimento_adicao", set()).add(adicao)
                if classe:
                    saida.setdefault("cimento_classe", set()).add(classe)
            if re.search(r"CIMENTO\s+(?:PORTLAND\s+)?BRANCO", limpo):
                saida.setdefault("cimento_tipo", set()).add("branco")
        if "FITA" in limpo:
            pares = _FITA_MEDIDA.findall(limpo)
            for largura, comprimento in pares:
                saida.setdefault("largura", set()).add(Decimal(largura))
                saida.setdefault("comprimento", set()).add(
                    Decimal(re.match(r"\d+", comprimento).group(0)))
            if not pares:
                for lado, valor in zip(("largura", "comprimento"),
                                       tecnicos.medidas_da_fita(limpo)):
                    if valor is not None:
                        saida.setdefault(lado, set()).add(valor)
        if not _SORTIDAS.search(limpo):
            for palavra in re.findall(r"[A-Z]+", limpo):
                for raiz, cor in _CORES.items():
                    if palavra.startswith(raiz) and len(palavra) <= len(raiz) + 2:
                        saida.setdefault("cor", set()).add(cor)
        for inteiro, num, den, num_so, den_so in _POLEGADA.findall(limpo):
            valor = _fracao(inteiro, num, den, num_so, den_so)
            if valor is not None:
                saida.setdefault("polegadas", set()).add(valor)
        if "INTERRUPTOR" in limpo or "TOMADA" in limpo:
            for volts in _TENSAO_EM_CAMPO.findall(limpo):
                saida.setdefault("tensao", set()).add(Decimal(volts))
        if _CONEXAO.search(limpo) and "FITA" not in limpo:
            for inteiro, num, den in _ROSCA_SEM_ASPAS.findall(limpo):
                valor = _fracao(inteiro, num, den, "", "")
                if valor is not None:
                    saida.setdefault("polegadas", set()).add(valor)
            pares = _PAR_DE_DIAMETROS.findall(limpo)
            for a, b in pares:
                x, y = _numero(a), _numero(b)
                if x and y and x > 0 and y > 0 and x != y:
                    maior, menor = max(x, y), min(x, y)
                    saida.setdefault("diametro", set()).add(
                        f"{_texto(maior)} × {_texto(menor)} mm")
            if not pares:
                for rotulado, solto in _DIAMETRO_UNICO.findall(
                        _MEDIDA_DO_ENCAIXE.sub(" ; ", limpo)):
                    numero = _numero(rotulado or solto)
                    if numero and numero > 0:
                        saida.setdefault("diametro", set()).add(f"{_texto(numero)} mm")
            if _REDUCAO.search(limpo):
                for tipo in _CURTA_LONGA.findall(limpo):
                    saida.setdefault("tipo_reducao", set()).add(tipo.lower())
        if _ACO.search(limpo):
            for categoria in _CATEGORIA_ACO.findall(limpo):
                saida.setdefault("categoria_aco", set()).add(f"CA-{categoria}")
            bitolas = set()
            for rotulada, solta in _BITOLA_ACO_MM.findall(limpo):
                numero = _numero(rotulada or solta)
                if numero and 4 <= numero <= 40:
                    bitolas.add(numero)
            for inteiro, num, den in _FRACAO_SOLTA.findall(limpo):
                fracao = _fracao(inteiro, num, den, "", "")
                if fracao in _POL_ACO:
                    bitolas.add(_POL_ACO[fracao])
            for valor in bitolas:
                saida.setdefault("bitola_aco", set()).add(f"{_texto(valor)} mm")
            if re.search(r"(?<![A-Z])LISA", limpo):
                saida.setdefault("superficie", set()).add("lisa")
            if re.search(r"(?<![A-Z])NERVURAD", limpo):
                saida.setdefault("superficie", set()).add("nervurada")
        if "CABO" in limpo:
            condutores = set()
            for a, b, c in _CONDUTORES.findall(limpo):
                n = a or b or c
                if n and n != "0":
                    condutores.add(n)
            if _UNIPOLAR.search(limpo):
                condutores.add("1")
            # o nome do cabo prevalece: "1 neutro", "1 x 16 mm²" são a composição
            condutores = ({n for nome, n in _MULTIPLEX
                           if re.search(rf"(?<![A-Z]){nome}(?:[IU]PLEX)?(?![A-Z])", limpo)}
                          or (condutores - {"1"} or {"2 ou mais"}
                              if "MULTIPLEX" in limpo else condutores))
            for n in condutores:
                saida.setdefault("condutores", set()).add(f"{n} condutor(es)")
            if _CABO_NU.search(limpo):
                saida.setdefault("isolamento", set()).add("nu")
            elif _ISOLADO.search(limpo):
                saida.setdefault("isolamento", set()).add("isolado")
        if "LAMPADA" in limpo:
            if "potencia" not in saida:
                for valor in _POTENCIA_ROTULADA.findall(limpo):
                    numero = _numero(valor)
                    if numero and numero > 0:
                        saida.setdefault("potencia", set()).add(numero.normalize())
            for base in _BASE_LAMPADA.findall(limpo):
                saida.setdefault("base_lampada", set()).add(base.replace(" ", ""))
        if "HASTE" in limpo:
            for a, b, c, d in _COMPRIMENTO_HASTE.findall(limpo):
                metros = _metros(a or c, b or d)
                if metros:
                    saida.setdefault("comprimento", set()).add(metros)
        if "CADEADO" in limpo:
            for rotulada, tamanho in _LARGURA_CADEADO.findall(limpo):
                numero = _numero(rotulada or tamanho)
                if numero:
                    saida.setdefault("largura", set()).add(numero)
        if "ADITIVO" in limpo or "ACELERADOR" in limpo:
            for pega in _PEGA.findall(limpo):
                tipo = ("ultrarrápida" if "ULTRA" in pega
                        else "rápida" if ("RAPIDA" in pega or "ACELERADOR" in pega)
                        else "normal")
                saida.setdefault("pega", set()).add(tipo)
        lidos = tecnicos.ler(limpo)
        # `25 MM X 3/4"`: o lado soldável, que o par em mm não lê
        for valor in lidos.pop("diametro_rosca", ()):
            saida.setdefault("diametro", set()).add(f"{_texto(valor)} mm")
        for dimensao, valores in lidos.items():
            saida.setdefault(dimensao, set()).update(valores)
    return {k: frozenset(v) for k, v in saida.items()}


def _metros(valor: str, unidade: str) -> Decimal | None:
    """Comprimento em metros: "6,00 M" → 6; "2.400 MM" → 2,4; "3.000" sem
    unidade (catálogo em mm) → 3."""
    texto = valor
    if "." in texto and len(texto.split(".")[-1]) == 3:
        texto = texto.replace(".", "")
    numero = _numero(texto)
    if numero is None or numero <= 0:
        return None
    if unidade == "MM" or numero >= 100:
        numero = numero / 1000
    return numero.normalize() if 0 < numero <= 50 else None


def _fracao(inteiro: str, num: str, den: str, num_so: str, den_so: str) -> Decimal | None:
    """6 → 6; 1.1/2 → 1,5; 3/4 → 0,75. Denominador zero não é medida."""
    try:
        if num_so:
            return (Decimal(num_so) / Decimal(den_so)).normalize()
        base = Decimal(inteiro or 0)
        if num:
            base += Decimal(num) / Decimal(den)
        return base.normalize() if base > 0 else None
    except (InvalidOperation, ZeroDivisionError):
        return None


_NOME = {"gramatura": "gramatura", "massa": "massa", "volume": "volume",
         "concentracao": "concentração", "potencia": "potência",
         "tensao": "tensão", "percentual": "percentual", "folhas": "folhas",
         "doses": "doses", "formato": "formato", "classe": "classe",
         "tamanho": "tamanho", "polegadas": "bitola", "secao": "seção",
         "fornecimento": "fornecimento", "conjunto": "conjunto",
         "cimento_tipo": "tipo de cimento", "cimento_adicao": "adição do cimento",
         "cimento_classe": "classe do cimento", "largura": "largura",
         "comprimento": "comprimento", "cor": "cor", "diametro": "diâmetro",
         "tipo_reducao": "redução", "categoria_aco": "categoria do aço",
         "bitola_aco": "bitola do aço", "superficie": "superfície",
         "condutores": "condutores", "isolamento": "isolamento", "pega": "pega",
         "base_lampada": "base", **tecnicos.NOME}


def _texto(valor: Decimal) -> str:
    return format(valor.normalize(), "f").replace(".", ",")


def _um(dimensao: str, valor) -> str:
    if dimensao == "corrente":
        de, ate = valor
        return f"{_texto(de)} A" if de == ate else f"{_texto(de)}–{_texto(ate)} A"
    if not isinstance(valor, Decimal):
        return str(valor)
    if dimensao == "volume" and valor >= 1000:
        return f"{_texto(valor / 1000)} L"
    if dimensao == "massa" and valor >= 1000:
        return f"{_texto(valor / 1000)} kg"
    unidade = {"gramatura": " g/m²", "massa": " g", "volume": " ml",
               "concentracao": " mg/ml", "potencia": " W", "tensao": " V",
               "percentual": "%", "folhas": " folhas", "doses": " un",
               "polegadas": "\"", "secao": " mm²", "largura": " mm",
               "comprimento": " m", "corrente_surto": " kA",
               "potencia_motor": " HP/CV", "micragem": " micra"
               }.get(dimensao, "")
    return f"{_texto(valor)}{unidade}"


def _exibir(dimensao: str, valores) -> str:
    return "/".join(_um(dimensao, v) for v in sorted(valores, key=str))


@dataclass(frozen=True)
class Equivalencia:
    classe: str
    conferidos: tuple[str, ...] = ()
    faltam: tuple[str, ...] = ()
    divergem: tuple[str, ...] = ()
    versao: str = VERSAO

    @property
    def rotulo(self) -> str:
        return ROTULO[self.classe]

    @property
    def explicacao(self) -> str:
        partes = [self.rotulo]
        if self.divergem:
            partes.append("diverge: " + "; ".join(self.divergem))
        if self.faltam:
            partes.append("a fonte não comprova: " + "; ".join(self.faltam))
        if self.conferidos:
            partes.append("conferido: " + "; ".join(self.conferidos))
        return " — ".join(partes)

    @property
    def score(self) -> Decimal:
        return {MESMO_ITEM: Decimal(1), EQUIVALENTE: Decimal("0.9"),
                SIMILAR: Decimal("0.5"), INCOMPATIVEL: Decimal(0)}[self.classe]

    def para_registro(self) -> dict:
        return {"classe": self.classe, "rotulo": self.rotulo,
                "conferidos": list(self.conferidos), "faltam": list(self.faltam),
                "divergem": list(self.divergem), "versao": self.versao}


def _cruzar(dimensao: str, do_item: frozenset, da_fonte: dict) -> tuple:
    """Gramatura e massa se confundem na redação ("75 g" no papel): o
    número igual na outra dimensão conta como a mesma medida."""
    if dimensao in da_fonte:
        return da_fonte[dimensao], dimensao
    par = {"gramatura": "massa", "massa": "gramatura"}.get(dimensao)
    if par and par in da_fonte and do_item & da_fonte[par]:
        return da_fonte[par], par
    return None, None


def _perto(valores, achados, folga: Decimal) -> bool:
    """Algum valor do item a até `folga` (relativa) de algum da fonte."""
    return any(abs(a - b) <= folga * b for a in achados for b in valores if b)


def classificar(descricao_item: str, descricao_fonte: str, *,
                unidade_item: str = "", unidade_fonte: str = "",
                mesmo_codigo: bool = False,
                semelhanca: Decimal = Decimal(0),
                convertida: bool = False) -> Equivalencia | None:
    """
    A classe do candidato pelos atributos (`_classificar_atributos`) somada
    aos REQUISITOS do pedido (`requisitos`, pacote 2.0): polaridade,
    mínimo/máximo, dimensões ordenadas, conteúdo vendido, medida
    aproximada, componentes e instrução embutida.

    O veto de requisito vale também com o mesmo código oficial — código de
    catálogo não contorna contradição. Requisito sem prova rebaixa a
    confirmação para "similar para revisão"; nunca promove o que os
    atributos recusaram.
    """
    from . import requisitos as req

    base = _classificar_atributos(
        descricao_item, descricao_fonte, unidade_item=unidade_item,
        unidade_fonte=unidade_fonte, mesmo_codigo=mesmo_codigo,
        semelhanca=semelhanca, convertida=convertida)
    base = _exigir_o_produto(base, descricao_item, descricao_fonte,
                             mesmo_codigo=mesmo_codigo, semelhanca=semelhanca)
    avaliacao = req.avaliar(descricao_item, descricao_fonte)
    if avaliacao.decisao == req.VETO:
        divergem = tuple(avaliacao.motivos[:1] if base is None
                         else (*base.divergem, *[m for m in avaliacao.motivos
                                                 if m not in base.divergem]))
        conferidos = base.conferidos if base is not None else ()
        return Equivalencia(INCOMPATIVEL, conferidos, (),
                            divergem or tuple(avaliacao.motivos))
    if avaliacao.decisao == req.REVISAO and (
            base is None or base.classe != INCOMPATIVEL):
        conferidos = base.conferidos if base is not None else ()
        faltam = (base.faltam if base is not None else ()) + tuple(
            avaliacao.motivos)
        return Equivalencia(SIMILAR, conferidos, faltam)
    return base


def _exigir_o_produto(base: Equivalencia | None, descricao_item: str,
                      descricao_fonte: str, *, mesmo_codigo: bool,
                      semelhanca: Decimal) -> Equivalencia | None:
    """Atributo igual só prova equivalência do MESMO produto: a fonte que não
    oferece o que o item nomeia fica para revisão (`nome_do_produto`)."""
    if mesmo_codigo or (base is not None and base.classe == INCOMPATIVEL):
        return base
    if base is None and semelhanca < Decimal("0.3"):
        return None                    # o matching por descrição já recusa
    if nome_do_produto.oferecido(descricao_item, descricao_fonte):
        return base
    procurado = nome_do_produto.nome(descricao_item).lower()
    falta = f"que o produto é {procurado} (a fonte não o nomeia ou só o cita como uso)"
    if base is None:
        return Equivalencia(SIMILAR, (), (falta,))
    return Equivalencia(SIMILAR, base.conferidos, (*base.faltam, falta))


def _classificar_atributos(descricao_item: str, descricao_fonte: str, *,
                           unidade_item: str = "", unidade_fonte: str = "",
                           mesmo_codigo: bool = False,
                           semelhanca: Decimal = Decimal(0),
                           convertida: bool = False) -> Equivalencia | None:
    """
    A classe do candidato, ou `None` quando o item não traz atributo
    quantificável (nada a comprovar além da redação).

    `semelhanca` é o fator de descrição do matching (0..1); `mesmo_codigo`,
    o código oficial igual — prova documental que prevalece sobre a redação.

    Contagem (folhas, doses) é EMBALAGEM, não especificação: quem a prova é
    a conversão de unidade (`unidades.normalizar`, fator explícito da
    fonte). `convertida` = a referência tem preço na unidade do item; aí a
    contagem está conferida, ainda que o texto da fonte não a repita ou
    traga outra (resma de 500 contra pacote de 100 se converte, não
    diverge). Sem conversão, falta prova — e a seleção já a recusa.
    """
    if not mesmo_codigo:
        conflito = conflito_de_objeto(descricao_item, descricao_fonte,
                                      unidade_item=unidade_item,
                                      unidade_fonte=unidade_fonte)
        if conflito:
            return Equivalencia(INCOMPATIVEL, divergem=(conflito,))
    do_item = atributos(descricao_item, unidade_item)
    if not do_item:
        return None
    if mesmo_codigo:
        return Equivalencia(MESMO_ITEM, conferidos=("mesmo código oficial",))
    da_fonte = atributos(descricao_fonte, unidade_fonte)
    conferidos, faltam, divergem = [], [], []
    for dimensao, valores in sorted(do_item.items()):
        nome = _NOME[dimensao]
        achados, _ = _cruzar(dimensao, valores, da_fonte)
        if dimensao in _EMBALAGEM:
            if achados is not None and valores <= achados:
                conferidos.append(f"{nome} {_exibir(dimensao, valores)}")
            elif convertida:
                conferidos.append(f"{nome} {_exibir(dimensao, valores)} "
                                  "pela conversão de embalagem")
            else:
                faltam.append(f"{nome} {_exibir(dimensao, valores)}")
            continue
        if dimensao in _SO_DIVERGENCIA:
            if achados is None:
                if valores & tecnicos.EXIGEM_PROVA:
                    faltam.append(f"{nome} {_exibir(dimensao, valores)}")
                continue                       # a fonte não diz: não pesa
            if valores & achados:
                conferidos.append(f"{nome} {_exibir(dimensao, valores & achados)}")
            else:
                divergem.append(f"{nome} {_exibir(dimensao, achados)} na fonte, "
                                f"{_exibir(dimensao, valores)} no item")
            continue
        if dimensao == "corrente" and achados is not None:
            if tecnicos.corrente_atende(valores, achados):
                conferidos.append(f"{nome} {_exibir(dimensao, valores)}")
            else:
                divergem.append(f"{nome} {_exibir(dimensao, achados)} na fonte, "
                                f"{_exibir(dimensao, valores)} no item")
            continue
        if dimensao in _FOLGA and achados is not None:
            if _perto(valores, achados, _FOLGA[dimensao]):
                conferidos.append(f"{nome} {_exibir(dimensao, valores)}")
            else:
                divergem.append(f"{nome} {_exibir(dimensao, achados)} na fonte, "
                                f"{_exibir(dimensao, valores)} no item")
            continue
        if achados is None and dimensao == "condutores" and valores == _UM_CONDUTOR \
                and tecnicos.um_condutor_implicito(_norm(descricao_fonte)):
            conferidos.append("um condutor (cabo de 750 V sem indicação de outros)")
        elif achados is None:
            faltam.append(f"{nome} {_exibir(dimensao, valores)}")
        elif valores <= achados:
            conferidos.append(f"{nome} {_exibir(dimensao, valores)}")
        elif dimensao == "bitola_aco" and len(achados) == 1 and achados <= valores \
                and _BITOLAS_ALTERNATIVAS.search(_norm(descricao_item)):
            faltam.append(f"qual {nome} comprar: o item aceita "
                          f"{' ou '.join(_exibir(dimensao, valores).split('/'))}, de "
                          f"preços diferentes, e esta é de {_exibir(dimensao, achados)}")
        elif valores & achados:
            # parte confere, parte não (dimensões com mais de um valor)
            faltam.append(f"{nome} {_exibir(dimensao, valores - achados)}")
        else:
            divergem.append(f"{nome} {_exibir(dimensao, achados)} na fonte, "
                            f"{_exibir(dimensao, valores)} no item")
    for dimensao in sorted(_REVERSAS & set(da_fonte) - set(do_item)):
        divergem.append(f"{_NOME[dimensao]} {_exibir(dimensao, da_fonte[dimensao])} "
                        "na fonte, não pedido no item")
    if not (conferidos or faltam or divergem):
        return None                    # só atributo brando, e a fonte calada
    # A medida só fala do PRODUTO que a descrição nomeia: "PRODUTO
    # DIFERENTE 76X76" não é o bloco autoadesivo do item por ter a mesma
    # medida. Sem o núcleo do item na fonte e com redação pouco semelhante,
    # não há o que classificar — o matching por descrição decide (e recusa).
    mesmo_produto = _nucleo(descricao_item) <= _palavras(descricao_fonte)         or semelhanca >= Decimal("0.3")
    if not mesmo_produto:
        return None
    if divergem:
        return Equivalencia(INCOMPATIVEL, tuple(conferidos), tuple(faltam),
                            tuple(divergem))
    if faltam:
        return Equivalencia(SIMILAR, tuple(conferidos), tuple(faltam))
    # "mesmo item" é redação quase igual; "sulfite" × "para impressão" com
    # os atributos conferidos é equivalente comprovado (a mesma força na
    # cesta, rótulo honesto na revisão)
    if semelhanca >= SEMELHANCA_MESMO_ITEM:
        return Equivalencia(MESMO_ITEM, tuple(conferidos))
    # equivalente só com especificação conferida NO TEXTO da fonte; contagem
    # provada pela conversão de embalagem sozinha não fala do produto
    no_texto = [c for c in conferidos if "pela conversão" not in c]
    if not no_texto:
        return Equivalencia(SIMILAR, tuple(conferidos),
                            ("especificação essencial no texto da fonte",))
    return Equivalencia(EQUIVALENTE, tuple(conferidos))


def elegivel_automatica(classe: str | None) -> bool:
    """Pode compor a cesta proposta sem decisão de pessoa?"""
    return classe not in (SIMILAR, INCOMPATIVEL)


@dataclass
class Contagem:
    """Quantos candidatos de cada classe — o "ganho de cobertura" contra o
    "simples aumento de candidatos" da trilha."""

    por_classe: dict = field(default_factory=dict)

    def somar(self, classe: str | None) -> None:
        chave = classe or "sem_atributos"
        self.por_classe[chave] = self.por_classe.get(chave, 0) + 1
