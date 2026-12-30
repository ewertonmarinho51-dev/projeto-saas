"""
O núcleo do produto e a separação entre atributo essencial e complementar.

`perfil(texto)` lê uma descrição nos dois formatos que existem na base:

* livre: "CABO FLEXÍVEL 2,5 MM ESPECIFICAÇÃO: …";
* catálogo: "CONEXÃO HIDRÁULICA MATERIAL: PVC, TIPO: JOELHO 90 GRAUS…", em
  que o produto pode estar no campo TIPO de um grupo guarda-chuva.

O que é essencial:

* o núcleo (a palavra que nomeia o produto);
* as palavras do NOME — antes de "ESPECIFICAÇÃO" ou da primeira vírgula —
  que não são ruído comercial;
* as medidas, numerações, códigos e contagens do nome; sem o marcador
  "ESPECIFICAÇÃO", as da descrição inteira ("CAP PVC, SOLDÁVEL, 20MM");
* onde quer que apareça, a opção de um grupo cujas opções se excluem
  (soldável × roscável, água fria × esgoto).

O resto é complementar: conta na pontuação e pode pedir revisão, nunca aprova.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from . import dicionario
from .normalizacao import Medidas, com_rotulos, medidas, normalizar, palavras, raiz, singular

VAZIAS = frozenset("""
DE DA DO DAS DOS PARA COM SEM EM NA NO NAS NOS POR OU E A O AS OS AO AOS UM UMA
TIPO COR CORES MATERIAL MODELO MARCA REF REFERENCIA ESPECIFICACAO ESPECIFICACOES
DESCRICAO CARACTERISTICA ADICIONAL LOTE ITEM UNICO UNIDADE CATMAT CODIGO COD SINAPI
AQUISICAO FORNECIMENTO NOVO NOVA CONFORME SENDO CADA QUE SEU SUA N X DN DE MM CM M
KG G ML L A V W PRODUTO COTA RESERVADA PRINCIPAL EXCLUSIVA ME EPP AMPLA CONCORRENCIA
""".split())
# adjetivo comercial, embalagem e finalidade óbvia: não distinguem o produto
RUIDO = frozenset("""
GRANDE PEQUENO PEQUENA MEDIO MEDIA COMUM PADRAO NORMAL ESPECIAL PROFISSIONAL UNIVERSAL
QUALIDADE BOA ALTA PRIMEIRA PACOTE CAIXA ROLO RESMA FRASCO EMBALAGEM CARTELA BALDE SACO
CARRETEL VARA PECA FOLHA TAMANHO MEDINDO MEDIDA DIMENSAO FORMATO CAPACIDADE CONTENDO
RUIDO CLASSE APROXIMADAMENTE APROXIMADO APROX MINIMO MINIMA MAXIMO MAXIMA LARGURA COMPRIMENTO
ALTURA DIAMETRO ESPESSURA GRAMATURA BITOLA SECAO NOMINAL DIVERSA DIVERSO VARIADA
VARIADO SORTIDA SORTIDO COLORIDO COLORIDA ESCRITORIO USO SIMILAR SUPERIOR EQUIVALENTE
METRO LITRO GRAMA QUILO CENTIMETRO MILIMETRO GRAU POLEGADA MAT PONTA FIO FURO
CATEGORIA LINHA ATE ENTRE CERCA JOGO PAR ENV ENVELOPE FLS DIV GR GRS KIT INCLUI
OFICIO PREDIAL REDE NBR ABNT SERIE BASE TENSAO CORRENTE CORPO FABRICADO CONFECCIONADO
CHAPA PLACA REGUA MODELO APENAS MODULO SECAGEM RAPIDA IEC TRILHO CONTRA PEGA
""".split())
CORES = {"BRANCO": "BRANC", "BRANCA": "BRANC", "PRETO": "PRET", "PRETA": "PRET",
         "AZUL": "AZU", "VERMELHO": "VERMELH", "VERMELHA": "VERMELH", "VERDE": "VERD",
         "AMARELO": "AMAREL", "AMARELA": "AMAREL", "ROSA": "ROSA", "MARROM": "MARRO",
         "CINZA": "CINZA", "LARANJA": "LARANJ", "ROXO": "ROX"}
VARIAS_CORES = re.compile(r"\bCORES\b|\bCOLORID|\bVARIAD|\bDIVERSAS\b|\bSORTID|\bA ESCOLHER\b")

# Opções que se excluem. Em cada grupo: opção → como aparece escrita.
EXCLUSIVOS: dict[str, dict[str, str]] = {
    "fixação": {"soldável": r"\bSOLDAVE[LI]|\bSOLDA\b(?= ?[,;]|$)", "roscável": r"\bROSCAVE[LI](?!S? ?: ?NAO)|\bROSCAD|(?<!SEM )(?<!TIPO )\bROSCA\b"},
    # no PVC soldável, a linha marrom da NBR 5648 é a de água fria
    "aplicação": {"água fria": r"\bAGUA FRIA|\bHIDRAULICA E ESGOTO|\bMARRO[MN]\b|\bNBR ?5\.?648", "esgoto": r"\bESGOTO|\bSANITARI",
                  "água quente": r"\bAGUA QUENTE|\bCPVC"},
    "polos": {"monopolar": r"\bMONOPOLAR|\bUNIPOLAR|\b1 POLO|\bMONOFASIC",
              "bipolar": r"\bBIPOLAR|\b2 POLOS|\bBIFASIC",
              "tripolar": r"\bTRIPOLAR|\b3 POLOS|\bTRIFASIC"},
    "classe": {"I": r"\b(?:CLASSE|TIPO|DPS):? ?(?:I|1)\b", "II": r"\b(?:CLASSE|TIPO|DPS):? ?(?:II|2)\b",
               "III": r"\b(?:CLASSE|TIPO|DPS):? ?(?:III|3)\b"},
    "modelo do piso": {"retangular": r"\bRETANGULAR|\bTIJOL|\bPAVER|\bHOLANDE",
                       "sextavado": r"\bSEXTAVAD|\bHEXAGON", "onda": r"\bONDA\b|\b16 FACES",
                       "raquete": r"\bRAQUETE"},
    "padrão": {"DIN": r"\bDIN\b", "NEMA": r"\bNEMA\b"},
    "instalação": {"embutir": r"\bEMBUTI", "sobrepor": r"\bSOBREPO|\bEXTERN[OA]\b"},
    "conjunto": {"só o módulo": r"\b(?:APENAS|SO|SOMENTE) (?:O )?MODULO|\bSEM (?:PLACA|ESPELHO)",
                 "com placa": r"\bCONJUNTO MONTADO|(?<!SEM )\b(?:PLACA|ESPELHO)\b"},
    "acionamento": {"simples": r"\bINTERRUPTOR(?:ES)?\s(?:TIPO: ?)?SIMPLES|\bTIPO: ?SIMPLES",
                    "paralelo": r"\bPARALEL|\bTHREE[ -]WAY",
                    "intermediário": r"\bINTERMEDIARI|\bFOUR[ -]WAY"},
    "revestimento": {"resinado": r"\bRESINAD", "plastificado": r"\bPLASTIFICAD", "naval": r"\bNAVAL"},
    "brilho": {"fosco": r"\bFOSC", "brilhante": r"\bBRILH", "acetinado": r"\bACETINAD"},
    "sinalização tátil": {"alerta": r"\bALERTA", "direcional": r"\bDIRECIONAL"},
    "bucha": {"curta": r"\bCURTA", "longa": r"\bLONGA"},
    "ponta": {"PB": r"\bPB\b|\bPONTA E BOLSA", "BB": r"\bBB\b"},
    "junta": {"DEFOFO": r"\bDE\s?FO\s?FO\b", "PBA": r"\bPBA\b"},
    "lápis": {"de cor": r"\bLAPIS DE COR\b(?! ?:)|\bLAPIS COLORID", "de cera": r"\bCERA\b",
              "preto": r"\bGRAFITE\b|\bLAPIS PRETO"},
    "porte": {"grande": r"\bGRANDE\b|\bUNIVERSITARI", "pequeno": r"\bPEQUEN|(?<!\d )\b1/4\b"},
    "tampa": {"chata": r"\bTAMPA CHATA", "bola": r"\bTAMPA BOLA"},
    "massa": {"acrílica": r"\bACRILIC", "PVA": r"\bPVA\b"},
    "carga": {"recarregável": r"\bRECARREGAVE|\bREABASTECIVE|\bSISTEMA DE RECARGA",
              "descartável": r"\bDESCARTAVE"},
}
# grupos que só fazem sentido para alguns produtos
_SO_PARA = {
    "fixação": {"JOELHO", "CAP", "LUVA", "TUBO", "BUCHA", "ADAPTADOR", "TE", "CURVA", "TAMPAO",
                "UNIAO", "REGISTRO", "ELETRODUTO", "NIPLE", "COTOVELO"},
    "aplicação": {"JOELHO", "CAP", "LUVA", "TUBO", "BUCHA", "ADAPTADOR", "TE", "CURVA", "TAMPAO",
                  "UNIAO", "COTOVELO"},
    "polos": {"DISJUNTOR", "DISPOSITIVO", "DPS"}, "classe": {"DISPOSITIVO", "DPS"},
    "padrão": {"DISJUNTOR", "QUADRO"}, "modelo do piso": {"PISO", "BLOQUETE", "BLOCO"},
    "instalação": {"QUADRO", "LUMINARIA", "INTERRUPTOR", "TOMADA"},
    "conjunto": {"INTERRUPTOR", "TOMADA"}, "acionamento": {"INTERRUPTOR"},
    "revestimento": {"MADERITE", "COMPENSADO", "MADEIRITE", "CHAPA"},
    "brilho": {"VERNIZ", "TINTA", "ESMALTE"}, "sinalização tátil": {"PISO"},
    "bucha": {"BUCHA"}, "ponta": {"JOELHO", "TUBO", "CURVA"},
    "lápis": {"LAPIS"}, "porte": {"CADERNO"}, "tampa": {"DOBRADICA"},
    "junta": {"LUVA", "TUBO", "CURVA", "TE"}, "massa": {"MASSA", "TINTA"},
    "carga": {"PINCEL", "MARCADOR", "CANETA"},
}
# Nestes grupos o silêncio da fonte não é falta: quase ninguém escreve
SO_CONTRADIZEM = frozenset({"porte", "ponta", "tampa", "carga"})
# …e nestes a fonte que cita duas opções não prova qual delas está vendendo
SEM_MISTURA = frozenset({"polos", "massa", "bucha", "carga"})
# Marca que, escrita SÓ na fonte, já diz que é outro produto
REVERSAS: dict[str, tuple[set[str], str]] = {
    "de redução": ({"JOELHO", "LUVA", "BUCHA", "TE", "COTOVELO"}, r"\bREDUCAO"),
    "com bucha de latão": ({"JOELHO", "LUVA", "TE", "COTOVELO"}, r"\bLATAO|\bMETALIC"),
    "de correr": ({"LUVA"}, r"\bCORRER\b"),
    "eletroduto": ({"LUVA", "TE", "CAP"}, r"\bELETRODUTO"),
    "de proteção (EPI)": ({"LUVA"}, r"\bLATEX|\bNITRIL|\bVAQUETA|\bRASPA|\bPIGMENTAD"),
    "com gliter": ({"EVA", "PAPEL", "FOLHA", "PLACA", "COLA", "FITA"}, r"\bGLIT"),
    "metálica": ({"FITA"}, r"\bCOBRE\b|\bALUMIN|\bCONDUTIV"),
    "de sobrepor": ({"INTERRUPTOR", "TOMADA"}, r"\bSOBREPO|\bEXTERN[OA]\b"),
    "de dados ou vídeo": ({"CABO"}, r"\bREDE COMPUTADOR|\bUTP\b|\bCOAXIAL|\bHDMI|\bEXTENSOR"),
    "multipolar": ({"CABO"}, r"\bMULTIPOLAR|\bCABO PP\b|\bTIPO: ?PP\b|\bCABO (?:ELETRICO )?PARALELO|"
                   r"\bTRIFASIC|\b[2-9] (?:CONDUTOR|VIAS)|\bFORMACAO DO CABO: ?[2-9] ?X"),
    "em disco, cinta ou rolo": ({"LIXA"}, r"\bDISCO|\bCINTA|\bROLO"),
    "bipolar": ({"INTERRUPTOR"}, r"\bBIPOLAR"),
    "reforçada com fibra": ({"FITA"}, r"\bTELAD|\bFIBRA DE VIDRO|\bFILAMENTO"),
    "de uso hospitalar": ({"FITA"}, r"\bCUTANE|\bHOSPITALAR|\bMICROPORE|\bESPARADRAPO|\bAUTOCLAVE"),
    "dupla face": ({"FITA"}, r"\bDUPLA[ -]FACE"), "crepe": ({"FITA"}, r"\bCREPE\b|\bCREPAD"),
    "de demarcação": ({"FITA"}, r"\bDEMARCA|\bZEBRAD"), "isolante": ({"FITA"}, r"\bISOLANTE"),
    "silver tape": ({"FITA"}, r"\bSILVER TAPE"), "gomada": ({"FITA"}, r"\bGOMADA|\bKRAFT"),
    "refil": ({"PINCEL", "CANETA", "MARCADOR", "COLA", "BLOCO"}, r"\bREFIL|\bRECARGA\b(?! SIMPLES)"),
    "de alicate, de tapeceiro, elétrico ou cirúrgico": (
        {"GRAMPEADOR"}, r"\bTAPECEIRO|\bCIRURGIC|\bALICATE|\bELETRIC"),
    "com flange": ({"ADAPTADOR"}, r"\bFLANGE"),
    "de MDF ou aglomerado": ({"COMPENSADO", "MADERITE", "MADEIRITE"}, r"\bMDF\b|\bMDP\b|\bAGLOMERAD"),
    "plastificado ou naval": ({"MADERITE", "MADEIRITE"}, r"\bPLASTIFICAD|\bNAVAL"),
    "de grande porte": (
        {"GRAMPEADOR"}, r"\b(?:[5-9]\d|[12]\d\d) ?(?:FOLHA|FL\b)|\bCAPACIDADE: ?(?:[5-9]\d|[12]\d\d)\b"),
    "para CD, retroprojetor ou de duas pontas": (
        {"PINCEL", "MARCADOR"}, r"\bPERMANENTE (?:PARA )?CD\b|\bRETROPROJETOR|\bULTRA ?FINA|\b2 PONTAS"),
    "de quadro branco": ({"PINCEL", "MARCADOR", "CANETA"}, r"\bQUADRO (?:BRANCO|MAGNETIC)"),
    "tingido, epóxi ou automotivo": (
        {"VERNIZ"}, r"\bIMBUIA|\bMOGNO|\bCEREJEIRA|\bIPE\b|\bEPOXI|\bAUTOMOTIV"),
    # serve a qualquer produto: arte sob encomenda não é o item de prateleira
    "personalizado": (set(), r"(?<!SEM )\bTIMBR[AEO]|(?<!SEM )\bIMPRESSAO ?PERSONALIZ|"
                      r"(?<!SEM )\bPERSONALIZAD|\bMODELO DO ORGAO|\bBRASAO|\bLOGOMARCA|\bLOGOTIPO"),
    "com tomada": ({"INTERRUPTOR"}, r"\bTOMADA|\+ ?TOM\b"),
    "dupla ou tripla": ({"TOMADA"}, r"\bDUPLA\b|\bTRIPLA\b"),
    "com interruptor": ({"TOMADA"}, r"\bINTERRUPTOR"),
    "hospitalar ou infectante": ({"SACO", "LIXO"}, r"\bHOSPITALAR|\bINFECTANTE"),
}
_CONTADO = re.compile(r"(?<![\w.,/])(\d{1,3})\s*(?:\(\w+\)\s*)?"
                      r"(DISJUNTOR|MODULO|CONDUTOR|POLO|FURO|GAVETA|DIVISORIA|ENVELOPE|PASTA|"
                      r"MATERIA|TEMPO|PLASTICO|SECAO|TECLA|BANDEJA|SACO|DIGITO|FACE|FIO)(?:S|ES)?\b")
_SINONIMO_CONTADO = {"PLASTICO": "ENVELOPE", "SACO": "ENVELOPE", "SECAO": "MODULO",
                     "TECLA": "MODULO"}
_SECOES = re.compile(r"\bQUANTIDADE (?:DE )?(SECO|TECLA)[A-Z]*: ?(\d{1,2})(?!\d)(?! ?\+)")
_FORMACAO = re.compile(r"\b(?:FORMACAO DO CABO: ?|CABO (?:[A-Z]+ ){0,3})([1-9]) ?X ?\d")
_GRAO = re.compile(r"\b(?:GRAO|N|GRANA) ?:? ?P? ?(\d{2,4})\b")
_POR_EXTENSO = ((re.compile(r"\bDUPL[OA]\b"), 2), (re.compile(r"\bTRIPL[OA]\b"), 3))
# vendido por peça: sem número escrito, é um
_UM_POR_PADRAO = frozenset({"INTERRUPTOR"})

_SERVICO = re.compile(
    r"^\W*(?:PRESTACAO|SERVICOS?|EXECUCAO|INSTALACAO|LOCACAO|MANUTENCAO|CONFECCAO|RECARGA|"
    r"REMOCAO|ASSENTAMENTO|REVISAO|CONSERTO|LIMPEZA|COLOCACAO)\b|"
    r"\bFORNECID[OA] E INSTALAD[OA]|\bFORNECIMENTO E INSTALACAO|\bAF[_ ]\d{2}\s?/\s?\d{4}|"
    r"\bMAO DE OBRA\b|\bIMPRESSAO (?:PERSONALIZADA|\d ?X ?\d)")
_PREFIXO = re.compile(
    r"^(?:\W|\d[\d./)-]*\s|\(\d+\)|(?:LOTE|ITEM|COD(?:IGO)?|REF|CATMAT|SINAPI|COTA)\b[\s.:]*"
    r"(?:RESERVADA|PRINCIPAL|EXCLUSIVA|UNICO|[\dIVX]+)?[\s.:)-]*|"
    r"MATERIA(?:L|IS) DE (?:EXPEDIENTE|CONSTRUCAO|CONSUMO)\s*-\s*|"
    r"(?:AQUISICAO|FORNECIMENTO|COMPRA)\s+(?:FUTURA\s+|DE\s+)*|"
    r"(?:ESPECIFICACAO|DESCRICAO|MATERIAL|PRODUTO)\s*:\s*)+")
# recipiente ou forma de apresentação que antecede o produto
_CONTINENTES = frozenset({"CHAPA", "PLACA", "FOLHA", "ROLO", "PACOTE", "CAIXA", "BARRA",
                          "BOBINA", "RESMA", "SACO", "BALDE", "LATA", "UNIDADE", "JOGO",
                          "TUBO", "FRASCO", "CARTELA", "PAR", "ESTOJO", "GALAO", "FERRAMENTA"})
# "TINTA PARA PINCEL", "SUPORTE DE FITA": vende a peça, não o produto
PECAS = frozenset({"TINTA", "REABASTECEDOR", "REFIL", "SUPORTE", "LAMINA", "CARGA", "TAMPA", "CAPA", "ALMOFADA",
                   "VISOR", "APAGADOR", "DISPENSER", "PORTA", "APLICADOR", "ESPACADOR", "PLACA",
                   "MODULO", "CARREGADOR", "IMPRESSO", "TERMO", "FORMULARIO", "SOQUETE", "PECA", "PONTEIRA", "ADAPTADOR", "KIT",
                   "PISTOLA", "MAQUINA", "PLASTIFICADORA", "IMPRESSORA", "ORGANIZADOR", "BOLSA"})
_CAMPO = re.compile(r"([A-Z][A-Z /()]{2,40}?)\s*:\s*([^:]*?)(?=[,;.]?\s+[A-Z][A-Z /()]{2,40}?\s*:|$)")
_NOMES_DE_CAMPO = re.compile(
    r"\b(?:MATERIAL|TIPO|COR|TAMANHO|LARGURA|COMPRIMENTO|ALTURA|BITOLA|DIAMETRO|APLICACAO|"
    r"CARACTERISTICAS? ADICIONA(?:L|IS)|GRAMATURA|ESPESSURA|TENSAO|POTENCIA|CAPACIDADE|MODELO|"
    r"ACABAMENTO|FORMATO|TRATAMENTO|COMPOSICAO|USO|CLASSE|APRESENTACAO|FINALIDADE|ASPECTO|NOME|"
    r"CORRENTE|QUANTIDADE|DIMENSOES)[A-Z /()]{0,30}\s*:")


@dataclass(frozen=True)
class Perfil:
    texto: str                              # normalizado
    nome: str                               # a parte que nomeia o produto
    cabeca: str                             # palavra que nomeia o produto
    cabecas: frozenset[str]                 # inclui o recipiente ("CHAPA DE …")
    catalogo: bool                          # veio no formato CAMPO: valor
    servico: bool
    presentes: frozenset[str]               # palavras e códigos do texto todo
    raizes: frozenset[str]
    conceitos: dict[str, frozenset[str]] = field(hash=False, default_factory=dict)
    essenciais: tuple[str, ...] = ()        # palavras do nome que distinguem
    complementares: tuple[str, ...] = ()
    cores: tuple[str, ...] = ()
    opcoes: dict[str, frozenset[str]] = field(hash=False, default_factory=dict)
    medidas: Medidas = Medidas()            # essenciais no item
    medidas_todas: Medidas = Medidas()
    contagens: dict[str, frozenset[int]] = field(hash=False, default_factory=dict)
    inicio: tuple[str, ...] = ()            # primeiras palavras significativas
    tipo: frozenset[str] = frozenset()      # palavras do campo TIPO


def _nome(texto: str) -> tuple[str, str]:
    """(nome, o que separa o resto: "especificacao", "campos" ou "")."""
    antes = re.split(r"\bESPECIFICAC(?:AO|OES)\b(?: TECNICAS?)?", texto, maxsplit=1)
    if len(antes) > 1 and len(antes[0].strip(" .:-,")) > 3:
        return antes[0].strip(" .:-,_"), "especificacao"
    campo = _NOMES_DE_CAMPO.search(texto)
    if campo and campo.start() > 2:
        return texto[: campo.start()].strip(" ,;.-"), "campos"
    partes = re.split(r"[,;](?!\d)|:(?!\d)|\.\s", texto.strip(" .:-"), maxsplit=1)
    return partes[0], ""


def _cabecas(texto: str, significativas: list[str]) -> tuple[str, frozenset[str]]:
    """(palavra principal, todas as que podem nomear o produto).

    "CHAPA DE MADERITE" nomeia o maderite; "CAIXA ORGANIZADORA", a caixa. Só o
    recipiente ligado por "DE" cede o lugar, e os dois nomes ficam guardados.
    """
    if not significativas:
        return "", frozenset()
    primeira = significativas[0]
    if primeira not in _CONTINENTES or len(significativas) < 2:
        return primeira, frozenset({primeira})
    segunda = significativas[1]
    ligada = re.search(rf"\b{primeira}(?:S|ES)?\s+(?:DE|EM|COM)\s+{segunda}", texto)
    return (segunda if ligada else primeira), frozenset({primeira, segunda})


_DIMENSAO = re.compile(r"\d\s*X\s*\d")


def _sem_ruido(nome: str) -> str:
    """O nome sem a medida repetida entre parênteses nem a conta da caixa."""
    nome = re.sub(r"\b(?:CAIXA|PACOTE)\s+(?:COM\s+)?\d+\s*X\s*\d+\b", " ", nome)
    fora = re.sub(r"\([^()]*\)", " ", nome)
    if _DIMENSAO.search(fora):
        nome = re.sub(r"\([^()]*\dX\d[^()]*\)", " ", nome)
    return nome


def _palavras_essenciais(nome: str, cabeca: str, conceitos: dict) -> tuple[str, ...]:
    """
    As palavras do nome que distinguem o produto.

    "SEM ABA" não vira exigência de "aba". O que vem depois de PARA é
    aplicação: só é essencial quando nada antes distingue ("ALMOFADA PARA
    CARIMBO") ou quando faz parte do nome de um produto conhecido.
    """
    do_conceito = frozenset().union(*conceitos.values()) if conceitos else frozenset()
    saida: list[str] = []
    depois_de_para = False
    fixas = 0
    anterior = ""
    for p in palavras(nome):
        if p == "PARA":
            depois_de_para, fixas = True, len(saida)
        elif anterior != "SEM" and p != cabeca and p not in saida and (
                p in _CURTAS or len(p) > 2 and p not in VAZIAS and p not in RUIDO
                and p not in CORES) and (not depois_de_para or not fixas or p in do_conceito):
            saida.append(p)
        anterior = p
    return tuple(saida)


_COR_DECLARADA = re.compile(r"\bCOR\b ?:? ?((?!CONF|PADRA|NATURA|TRANSP|INCOLO|IMPRE|TINTA|DIVERS|VARIA)"
                            r"[A-Z]{4,})")
_ACOMPANHA = re.compile(r"[,;] ?COM ([A-Z][A-Z ]+?)(?= PARA\b| DE \d| ?[,;.(\d]|$)")
_CURTAS = frozenset({"AA", "AAA", "AZ"})


def _opcoes(texto: str) -> dict[str, frozenset[str]]:
    saida = {}
    for grupo, opcoes in COMPILADOS.items():
        achadas = frozenset(o for o, padrao in opcoes.items() if padrao.search(texto))
        if achadas:
            saida[grupo] = achadas
    return saida


COMPILADOS = {g: {o: re.compile(p) for o, p in ops.items()} for g, ops in EXCLUSIVOS.items()}
_REVERSAS = {n: (cabecas, re.compile(p)) for n, (cabecas, p) in REVERSAS.items()}


def vale_para(grupo: str, cabeca: str) -> bool:
    return cabeca in _SO_PARA.get(grupo, {cabeca})


_NO_NOME = 80      # "compatível com o item refil", lá no fim, não faz da fonte um refil


def marcas_reversas(item: "Perfil", fonte: "Perfil") -> str | None:
    """O que a fonte tem de próprio e o item não pediu."""
    for nome, (cabecas, padrao) in _REVERSAS.items():
        if cabecas and item.cabeca not in cabecas or padrao.search(item.texto):
            continue
        achado = padrao.search(fonte.texto)
        if achado and (nome != "refil" or achado.start() < _NO_NOME):
            return nome
    return None


def _juntas(forma: frozenset[str], texto: str, cabecas: frozenset[str]) -> bool:
    """As palavras do conceito vêm logo depois da que nomeia o produto? "PAPEL para
    aplicar em MDF, vidro e MADEIRA" não é papel madeira."""
    if len(forma) < 2:
        return True
    ordem = palavras(texto)
    onde = [i for i, p in enumerate(ordem) if p in forma and p in cabecas]
    janela = len(forma) + _DISTANCIA
    return any(forma <= set(ordem[i:i + janela]) for i in onde) or bool(
        forma - set(ordem))      # parte da forma é código (CA50), sem posição


_DISTANCIA = 10


@lru_cache(maxsize=65536)
def perfil(descricao: str) -> Perfil:
    texto = com_rotulos(normalizar(descricao))
    sem_prefixo = _PREFIXO.sub("", texto, count=1) or texto
    nome, separado = _nome(sem_prefixo)
    significativas = [p for p in palavras(sem_prefixo) if len(p) > 1 and p not in VAZIAS]
    do_nome = [p for p in palavras(nome) if len(p) > 1 and p not in VAZIAS]
    continente = do_nome or significativas
    cabeca, cabecas = _cabecas(texto, continente)
    todas = medidas(texto)
    presentes = frozenset(palavras(texto)) | frozenset(todas.codigos)
    if "1 POLO" in texto:
        presentes |= {"1POLO"}
    catalogo = bool(_NOMES_DE_CAMPO.search(texto))
    achados = dicionario.conceitos_em(presentes)
    if not catalogo:
        achados = {id_: forma for id_, conceito in
                   ((i, dicionario.por_id(i)) for i in achados)
                   if (forma := conceito.na(presentes, lambda f, c=conceito:
                                            _juntas(f, texto, c.cabecas)))}
    no_nome = dicionario.conceitos_em(
        frozenset(palavras(nome)) | frozenset(medidas(nome).codigos))
    varias = bool(VARIAS_CORES.search(nome))
    cores = () if varias else tuple(dict.fromkeys(
        CORES[p] for p in do_nome if p in CORES and p != cabeca))
    essenciais = _palavras_essenciais(nome, cabeca, no_nome)
    if separado != "especificacao" and not varias:
        # "TECIDO CETIM, LARGURA 1,50 M, COR ROSÊ": a cor declarada define a compra
        for p in map(singular, _COR_DECLARADA.findall(texto)):
            if p in CORES:
                cores = tuple(dict.fromkeys((*cores, CORES[p])))
            elif p not in essenciais and p not in VAZIAS and p not in RUIDO:
                essenciais += (p,)
    if not separado:
        # "ADAPTADOR PVC, ROSCÁVEL, COM FLANGES E ANEL": sem a palavra
        # ESPECIFICAÇÃO, a parte que acompanha o produto também o define
        for trecho in _ACOMPANHA.findall(sem_prefixo[len(nome):]):
            essenciais += tuple(p for p in dict.fromkeys(palavras(trecho)) if p not in essenciais
                                and len(p) > 2 and p not in VAZIAS and p not in RUIDO
                                and p not in CORES and p != cabeca)
    # "PASTA EM L", "PASTA L": a letra é o tipo
    if cabeca == "PASTA" and re.search(r"\b(?:EM |TIPO )?L\b", nome) and "L" not in essenciais:
        essenciais += ("L",)
    resto = tuple(dict.fromkeys(
        p for p in significativas if p not in essenciais and p != cabeca
        and p not in RUIDO and p not in CORES and len(p) > 2))[:25]
    tipo = re.search(r"\bTIPO:?\s*([^:]*?)(?=[,;]\s*[A-Z][A-Z /]+:|[,;]|$)", texto)
    contagens: dict[str, set[int]] = {}
    contados = _CONTADO.findall(nome if separado else texto)
    contados += [c for c in _CONTADO.findall(texto) if c[1] == "TEMPO"]
    for quantos, o_que in contados:
        contagens.setdefault(_SINONIMO_CONTADO.get(o_que, o_que), set()).add(int(quantos))
    if cabeca == "CABO":
        for n in _FORMACAO.findall(texto):
            contagens.setdefault("CONDUTOR", set()).add(int(n))
    if "LIXA" in presentes:
        for n in _GRAO.findall(texto):
            contagens.setdefault("GRAO", set()).add(int(n))
    if cabeca in _UM_POR_PADRAO:
        quantos = {int(n) for _, n in _SECOES.findall(texto)}
        quantos |= {n for padrao, n in _POR_EXTENSO if padrao.search(texto)}
        contagens["MODULO"] = contagens.get("MODULO", set()) | quantos or {1}
    return Perfil(
        texto=texto, nome=nome, cabeca=cabeca, cabecas=cabecas,
        catalogo=catalogo,
        servico=bool(_SERVICO.search(sem_prefixo)), presentes=presentes,
        raizes=frozenset(raiz(p) for p in presentes),
        conceitos={**achados, **no_nome}, essenciais=essenciais, complementares=resto,
        cores=cores,
        opcoes={g: o for g, o in _opcoes(texto).items()},
        medidas=medidas(_sem_ruido(nome) if separado == "especificacao" else _sem_ruido(texto)), medidas_todas=todas,
        contagens={k: frozenset(v) for k, v in contagens.items()},
        inicio=tuple(significativas[:7]),
        tipo=frozenset(palavras(tipo.group(1))) if tipo else frozenset())
