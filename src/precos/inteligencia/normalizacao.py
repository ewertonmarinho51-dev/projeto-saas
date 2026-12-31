"""
Normalização de descrições de produto: caixa, acento, abreviação, plural,
número e medida.

Tudo aqui é determinístico e sem rede. Nada decide equivalência: só reescreve
a mesma informação numa forma única, para que "260MMX360MM", "26 x 36 cm" e
"LARGURA: 260 MM, ALTURA: 360 MM" deixem de parecer coisas diferentes.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache

# ---------------------------------------------------------------------------
# Texto
# ---------------------------------------------------------------------------
_SIMBOLOS = str.maketrans({
    "²": "2", "³": "3", "º": " ", "°": " GRAUS ", "ª": " ", "”": '"', "“": '"',
    "″": '"', "′": "'", "’": "'", "‘": "'", "–": "-", "—": "-", "×": " X ",
    "½": " 1/2", "¼": " 1/4", "¾": " 3/4", "⁄": "/", "*": " ", "_": " ", "Ø": " DN "})
_ENTIDADES = (("&QUOT;", '"'), ("&AMP;", "&"), ("&NBSP;", " "), ("&LT;", "<"),
              ("&GT;", ">"))

# Abreviação → forma escrita. Só as de sentido único em descrição de compra;
# "P" (pequeno, preto, ponto) e "M" (médio, metro) sozinhos ficam de fora.
_ABREVIACOES = (
    (r"(?<![A-Z0-9])C/(?=\s*[A-Z0-9])", " COM "), (r"(?<![A-Z0-9])P/(?=\s*[A-Z])", " PARA "),
    (r"(?<![A-Z0-9])S/(?=\s*[A-Z])", " SEM "), (r"\bE\s*\.\s*V\s*\.\s*A\b\.?", "EVA"),
    (r"\bN\s?[.O]?\s?[.:]?\s*(?=\d)", "N "), (r"\bNR\.?\s*(?=\d)", "N "),
    (r"\bNUMERO\s*[:.]?\s*(?=\d)", "N "),
    (r"\bNUMERACAO(?: AMERICANA)?\s*[:.]?\s*(?:REF\.?\s*)?(?=\d)", "N "),
    (r"\bCXS?\b\.?", "CAIXA"), (r"\bPCTE?S?\b\.?", "PACOTE"), (r"\bPCT\b", "PACOTE"),
    (r"(?<![A-Z])(?:UNDS?|UNIDS?)\b\.?", " UNIDADE"),
    (r"(?<![A-Z])(?:FLS?|FLHS?)\b\.?", " FOLHAS"), (r"\bEMB\b\.", "EMBALAGEM "), (r"\bRL\b\.?", "ROLO"),
    (r"\bPOLEGADAS?\b|\bPOL\b\.?", '"'), (r"\bGALV\b\.?", "GALVANIZADO"),
    (r"(?<=\d)\s?''", '"'), (r"\b([ELCHD])(?=\d+(?:[.,]\d+)? ?(?:MM|CM)\b)", r"\1 "),
    (r"\bGLITTER\b", "GLITER"), (r"\bCLIPS\b", "CLIPE"), (r"\bMAT\.", "MATERIAL "),
    (r"\bDE(?=\d{2,3} ?MM)", "DE "), (r"\bELETR\.", "ELETRICO "), (r"(?<=\d)XL(?=[.,]\d)", "X1"),
    (r"\bAUTO[ -]ADESIV", "AUTOADESIV"),
    (r"\bPOST[ -]IT\b", "POSTIT"), (r"\bMARCA[ -]TEXTOS?\b", "MARCATEXTO"),
    (r"\bDESTACA[ -]TEXTOS?\b", "DESTACATEXTO"), (r"\bSEMI[ -]KRAFT\b", "SEMIKRAFT"),
    (r"\bCA\s?-?\s?(?=(?:50|60)\b)", "CA"), (r"\bE\s?-\s?(?=(?:27|40|14)\b)", "E"),
    (r"\bCP\s?-?\s?(IV|III|II|V|I)\b\s?-?\s?([EFZ])?\s?-?\s?(32|40|25)\b", r"CP\1\2\3"),
    (r"\bAC\s?-?\s?(III|II|I)\b", lambda m: f"AC{len(m.group(1))}"),
    (r"\bAC\s?-?\s?(?=[123]\b)", "AC"), (r"\bRJ\s?-\s?(?=\d)", "RJ"),
    (r"\bA\s?[/-]\s?Z\b", "AZ"),
    (r"\bDOIS TEMPOS\b|\b2\s?T\b", "2 TEMPOS"), (r"\bQUATRO TEMPOS\b|\b4\s?T\b", "4 TEMPOS"),
    (r"\bQUANTIDADE (?:DE )?FOLHAS?\s*:\s*(\d+)", r"\1 FOLHAS"),
)
_ABREVIACOES = tuple((re.compile(p), t) for p, t in _ABREVIACOES)


def limpar(texto) -> str:
    """Maiúsculas, sem acento, símbolos tipográficos na forma simples."""
    bruto = str(texto or "").upper()
    for de, para in _ENTIDADES:
        bruto = bruto.replace(de, para)
    # "N°"/"Nº" antes de o grau virar palavra
    bruto = re.sub(r"\bN\s?[°º]\s*", "N ", bruto)
    bruto = re.sub(r"\b(45|60|90|180)\s?[°º]", r"\1 GRAUS", bruto)
    bruto = unicodedata.normalize("NFKD", bruto.translate(_SIMBOLOS))
    bruto = "".join(c for c in bruto if not unicodedata.combining(c))
    return " ".join(bruto.replace("⁄", "/").split())


@lru_cache(maxsize=65536)
def normalizar(texto: str) -> str:
    """`limpar` e as abreviações de sentido único por extenso."""
    saida = limpar(texto)
    for padrao, troca in _ABREVIACOES:
        saida = padrao.sub(troca, saida)
    return " ".join(saida.split())


# O mesmo catálogo chega de duas formas: "MATERIAL: PVC, TIPO: CAP" e "material pvc,
# tipo cap", esta às vezes com o rótulo colado na palavra anterior ou na seguinte
_ROTULO_SEM_PONTOS = re.compile(
    r", ?(MATERIAL|TIPO ?FIXACAO|TIPO|COR|APLICACAO|TAMANHO|COMPRIMENTO|LARGURA|ALTURA|ESPESSURA|"
    r"DIAMETRO NOMINAL|DIAMETRO|GRAMATURA|TRATAMENTO SUPERFICIAL|FORMATO|MODELO|ACABAMENTO|"
    r"CORRENTE NOMINAL|TENSAO NOMINAL|NUMERO DE FASES|FUNCIONAMENTO|CURVA DE DISPARO|PADRAO|"
    r"NORMAS TECNICAS|CARACTERISTICAS ADICIONAIS|CAPACIDADE|USO|COMPOSICAO|BITOLA) ")


def com_rotulos(texto: str) -> str:
    """Devolve os dois-pontos do catálogo a quem os perdeu. Só mexe quando o
    texto abre com "NOME, RÓTULO …" e traz ao menos três rótulos, um deles
    material ou tipo: "PISO DE CONCRETO, TIPO TIJOLO, ESPESSURA DE 8 CM" é prosa."""
    primeiro = texto.find(",")
    rotulos = _ROTULO_SEM_PONTOS.findall(texto)
    if len(set(rotulos)) < 3 or not {"MATERIAL", "TIPO"} & set(rotulos) or not _ROTULO_SEM_PONTOS.match(texto, primeiro) \
            or re.search(r"\b(?:MATERIAL|TIPO|COR) ?:", texto):
        return texto
    return _ROTULO_SEM_PONTOS.sub(
        lambda m: f", {m.group(1).replace('TIPOFIXACAO', 'TIPO FIXACAO')}: ", texto)


_INVARIAVEIS = frozenset({
    "LAPIS", "PIRES", "TENIS", "ATLAS", "ONIBUS", "GAS", "INOX", "BIAS", "DOIS",
    "TRES", "SEIS", "SIMPLES", "APENAS", "MAIS", "MENOS", "PRESSAS", "JEANS", "VIRUS", "XADREZ"})
_FINS = (("OES", "AO"), ("AES", "AO"), ("EIS", "EL"), ("AIS", "AL"), ("OIS", "OL"),
         ("NS", "M"), ("RES", "R"), ("ZES", "Z"))


@lru_cache(maxsize=65536)
def singular(palavra: str) -> str:
    """Plural regular. Igual nos dois lados da comparação, então o erro raro
    (MARES/MAR) é o mesmo nos dois e não separa o que é igual."""
    if len(palavra) <= 3 or palavra in _INVARIAVEIS or not palavra.endswith("S"):
        return palavra
    for fim, troca in _FINS:
        if palavra.endswith(fim) and len(palavra) >= len(fim) + 2:
            return palavra[: -len(fim)] + troca
    return palavra if palavra.endswith(("SS", "IS", "US")) else palavra[:-1]


# Palavra curta só perde a vogal quando é adjetivo: CAPA não é CAP.
_ADJETIVOS_CURTOS = frozenset({"FINA", "FINO", "LISA", "LISO", "DURA", "DURO", "RASA", "RASO",
                               "OCA", "OCO", "FIXA", "FIXO", "ROXA", "ROXO", "RETA", "RETO"})


@lru_cache(maxsize=65536)
def raiz(palavra: str) -> str:
    """Singular sem a vogal de gênero: BRANCAS, BRANCO → BRANC."""
    base = singular(palavra)
    if base in _ADJETIVOS_CURTOS:
        return base[:-1]
    return base[:-1] if len(base) > 4 and base[-1] in "AOE" else base


def palavras(texto: str) -> list[str]:
    """Palavras (só letras) do texto JÁ normalizado, no singular e em ordem.
    Unidade colada em número ("18MM") é medida, não palavra."""
    return [singular(p) for p in re.findall(r"(?<![A-Z0-9])[A-Z]+(?![0-9])", texto)]


# ---------------------------------------------------------------------------
# Número
# ---------------------------------------------------------------------------
def numero(texto: str) -> Decimal | None:
    """"1.500" é mil e quinhentos; "1.10", "2,20" e "1 1/2" são o que são."""
    texto = texto.strip()
    misto = re.fullmatch(r"(?:(\d+)[ .])?(\d+)/(\d+)", texto)
    if misto:
        inteiro, cima, baixo = misto.groups()
        if int(baixo) == 0:
            return None
        return Decimal(inteiro or 0) + Decimal(cima) / Decimal(baixo)
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", texto) and not texto.startswith("0"):
        texto = texto.replace(".", "")
    try:
        return Decimal(texto.replace(",", "."))
    except InvalidOperation:
        return None


# ---------------------------------------------------------------------------
# Medida
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Medida:
    dimensao: str      # comprimento, volume, massa…
    valor: Decimal     # na unidade base da dimensão
    ate: Decimal | None = None      # faixa "1,2 A 1,8 MM"
    texto: str = ""

    def contem(self, outro: Decimal, folga: Decimal = Decimal(0)) -> bool:
        teto = self.ate if self.ate is not None else self.valor
        return self.valor * (1 - folga) <= outro <= teto * (1 + folga)


# unidade → (dimensão, fator para a base). Bases: mm, mm², g/m², ml, g, A, V…
_UNIDADES: dict[str, tuple[str, str]] = {
    "MM2": ("secao", "1"), "MM": ("comprimento", "1"), "CM": ("comprimento", "10"),
    "MTS": ("comprimento", "1000"), "MT": ("comprimento", "1000"),
    "METROS": ("comprimento", "1000"), "METRO": ("comprimento", "1000"),
    "M": ("comprimento", "1000"), "CENTIMETROS": ("comprimento", "10"),
    "MILIMETROS": ("comprimento", "1"), '"': ("polegada", "1"),
    "G/M2": ("gramatura", "1"), "GR/M2": ("gramatura", "1"), "G/M": ("gramatura", "1"),
    "GRS/M2": ("gramatura", "1"),
    "ML": ("volume", "1"), "LITROS": ("volume", "1000"), "LITRO": ("volume", "1000"),
    "LTS": ("volume", "1000"), "LT": ("volume", "1000"), "L": ("volume", "1000"),
    "KG": ("massa", "1000"), "KGS": ("massa", "1000"), "QUILOS": ("massa", "1000"),
    "GRAMAS": ("massa", "1"), "GRS": ("massa", "1"), "GR": ("massa", "1"),
    "G": ("massa", "1"),
    "KA": ("curto", "1"), "AMPERES": ("corrente", "1"), "AMP": ("corrente", "1"),
    "A": ("corrente", "1"), "VOLTS": ("tensao", "1"), "VCA": ("tensao", "1"),
    "VAC": ("tensao", "1"), "V": ("tensao", "1"), "WATTS": ("potencia", "1"),
    "W": ("potencia", "1"), "MPA": ("resistencia", "1"), "DB": ("ruido", "1"),
    "GRAUS": ("angulo", "1"), "FOLHAS": ("folhas", "1"), "FOLHA": ("folhas", "1"),
    "MICRAS": ("micra", "1"), "MICRA": ("micra", "1"), "MICRONS": ("micra", "1"),
    "MICRON": ("micra", "1"), "MIC": ("micra", "1"),
}
_U = "|".join(re.escape(u) for u in sorted(_UNIDADES, key=len, reverse=True))
# fração só com denominador de polegada: "450/750 V" são duas tensões
_FRACAO = r"\d{1,2}/(?:16|32|64|2|4|8)(?!\d)"
_N = rf"\d{{1,2}}[ .]{_FRACAO}|{_FRACAO}|\d+(?:[.,]\d+)*"
# "2500 A 2800 KGF" é faixa, não 2.500 ampères
_FIM = r"(?![A-Z0-9])(?!(?<=\dA)\s\d|(?<=\d A)\s\d)"
_ANTES = r"(?<![\w.])(?<!\d,)(?<!\d/)"
_COM_UNIDADE = re.compile(
    rf'{_ANTES}({_N})\s*(?:(?:({_U})\s*)?(\bA|\bATE|\bOU|\bX|-)\s*({_N})\s*)?({_U}){_FIM}')
_DUAS_TENSOES = re.compile(r"(?<![\w.,/])(\d{3,4})\s*V?\s*/\s*(\d{3,4})\s*V(?![A-Z0-9])")
_PRODUTO = re.compile(
    rf'{_ANTES}({_N})\s*({_U})?\s*X\s*({_N})\s*({_U})?(?:\s*X\s*({_N})\s*({_U})?)?{_FIM}')
_NUMERACAO = re.compile(r"(?<![A-Z0-9])N\s(\d+(?:/\d+)?)(?![\d.,]*\s*(?:MM|CM|M\b))")
_BARRA_ZERO = re.compile(r"(?<![\d/.,])(\d{1,2}/0)(?![\d/])")
# "DN 40": diâmetro nominal, em milímetros, mesmo sem a unidade
_DN = re.compile(r"\bDN\s*=?\s*(\d{2,3})(?![\d/]|[.,]\d)(?!\s*(?:MM|CM|X))")
# código que nomeia uma variante: S10, E27, RJ45, CA50, AC2, CPIIE32
_CODIGO = re.compile(r"(?<![A-Z0-9/.,-])((?!X\d|MM\d|CM\d|N\d|A\d\b|M\d\b|DN|DE)[A-Z]{1,5}\d{1,3})(?![A-Z0-9])")
_FORMATO = re.compile(r"(?<![A-Z0-9])A-?([0-6])(?![A-Z0-9/])")


def _medida(num: str, unidade: str, ate: str | None = None) -> Medida | None:
    dimensao, fator = _UNIDADES[unidade]
    valor = numero(num)
    teto = numero(ate) if ate else None
    if valor is None or (ate and teto is None):
        return None
    fator = Decimal(fator)
    if dimensao == "micra":
        # 150 micras são 0,15 mm, mas "0,05 MIC" é milímetro mal rotulado
        dimensao, fator = "espessura", (Decimal(1) if valor < 5 else Decimal("0.001"))
    if teto is not None and teto < valor:
        valor, teto = teto, valor
    return Medida(dimensao, valor * fator, teto * fator if teto is not None else None,
                  f"{num}{' a ' + ate if ate else ''} {unidade}")


@dataclass(frozen=True)
class Medidas:
    """As medidas de um texto. `opcoes`: "20 MM OU 25 MM" (basta uma);
    `sem_unidade`: "260X360"; `campos`: "LARGURA: 260", o número com a
    dimensão que o rótulo diz ("" quando o rótulo não diz nenhuma)."""

    exigidas: tuple[Medida, ...] = ()
    opcoes: tuple[Medida, ...] = ()
    sem_unidade: tuple[Decimal, ...] = ()
    numeracao: tuple[str, ...] = ()
    formato: tuple[str, ...] = ()
    codigos: tuple[str, ...] = ()
    campos: tuple[tuple[str, Decimal], ...] = ()
    # as mesmas `opcoes`, uma tupla por "OU": cada uma precisa ser atendida
    alternativas: tuple[tuple[Medida, ...], ...] = ()

    def soltas(self, dimensao: str) -> tuple[Decimal, ...]:
        """Os números sem unidade que podem ser desta dimensão: a LARGURA 40
        não prova um papel de 40 kg."""
        return self.sem_unidade + tuple(
            v for rotulo, v in self.campos if dimensao in _DIMENSOES_DO_CAMPO.get(rotulo, (dimensao,)))

    @property
    def lados(self) -> tuple[Decimal, ...]:
        return self.soltas("comprimento")

    def da(self, dimensao: str) -> list[Medida]:
        return [m for m in self.exigidas + self.opcoes if m.dimensao == dimensao]


_LADO = ("comprimento", "polegada", "espessura")
_DIMENSOES_DO_CAMPO = {
    **{r: _LADO for r in ("COMPRIMENTO", "LARGURA", "ALTURA", "ESPESSURA", "PROFUNDIDADE")},
    "DIAMETRO": _LADO, "BITOLA": (*_LADO, "secao"), "SECAO": ("secao",),
    "GRAMATURA": ("gramatura",), "VOLUME": ("volume",), "PESO": ("massa",),
    "CAPACIDADE": ("volume", "massa", "folhas"), "POTENCIA": ("potencia",),
    "CORRENTE": ("corrente", "curto"), "TENSAO": ("tensao",),
    "VOLTAGEM": ("tensao",)}
_CAMPO_NUMERICO = re.compile(
    rf"\b(COMPRIMENTO|LARGURA|ALTURA|ESPESSURA|DIAMETRO|BITOLA|CAPACIDADE|TAMANHO|"
    rf"PROFUNDIDADE|SECAO|GRAMATURA|VOLUME|PESO|POTENCIA|CORRENTE|TENSAO|VOLTAGEM)"
    rf"[A-Z ]{{0,20}}:\s*({_N})(?=\s*(?:[,;.]|$))")


@lru_cache(maxsize=65536)
def medidas(texto: str) -> Medidas:
    """As medidas escritas no texto JÁ normalizado."""
    exigidas: list[Medida] = []
    opcoes: list[Medida] = []
    alternativas: list[tuple[Medida, ...]] = []
    soltas: list[Decimal] = []
    resto = texto

    def _produto(m: re.Match) -> str:
        nums = [m.group(i) for i in (1, 3, 5) if m.group(i)]
        unids = [m.group(i) for i in (2, 4, 6)][: len(nums)]
        # a unidade escrita só no fim vale para os lados sem unidade
        ultima = next((u for u in reversed(unids) if u), None)
        for num, unidade in zip(nums, unids):
            escrita = unidade is not None
            # …menos "2,44X1,10X6MM", em que a telha não mede 2,44 mm
            if unidade is None and not (ultima in ("MM", "CM") and "," in
                                        num.replace(".", ",") and numero(num) < 10):
                unidade = ultima
            if (unidade is None or unidade != '"' and unidade == ultima and not escrita) \
                    and "/" in num:
                unidade = '"'        # "25 MM X 1/2": fração é polegada
            if unidade is None:
                valor = numero(num)
                if valor is not None:
                    soltas.append(valor)
            else:
                medida = _medida(num, unidade)
                if medida:
                    exigidas.append(medida)
        return " ; "

    def _simples(m: re.Match) -> str:
        num, u1, liga, num2, u2 = m.groups()
        if num2 is None:
            medida = _medida(num, u2)
            if medida:
                exigidas.append(medida)
        elif liga in ("A", "ATE", "-") and (u1 is None or u1 == u2):
            medida = _medida(num, u2, num2)
            if medida:
                exigidas.append(medida)
        else:
            lidas = [x for n, u in ((num, u1 or u2), (num2, u2)) if (x := _medida(n, u))]
            (opcoes if liga == "OU" else exigidas).extend(lidas)
            if liga == "OU" and lidas:
                alternativas.append(tuple(lidas))
        return " ; "

    def _tensoes(m: re.Match) -> str:
        exigidas.extend(filter(None, (_medida(v, "V") for v in m.groups())))
        return " ; "

    def _dn(m: re.Match) -> str:
        exigidas.append(Medida("comprimento", Decimal(m.group(1)), None, f"DN {m.group(1)}"))
        return " ; "

    codigos = tuple(dict.fromkeys(_CODIGO.findall(resto)))
    resto = _DN.sub(_dn, resto)
    resto = _DUAS_TENSOES.sub(_tensoes, resto)
    resto = _PRODUTO.sub(_produto, resto)
    resto = _COM_UNIDADE.sub(_simples, resto)
    campos = []
    for m in _CAMPO_NUMERICO.finditer(resto):
        valor = numero(m.group(2))
        if valor is not None:
            campos.append((m.group(1), valor))
    numeracao = [n.lstrip("0") or "0" for n in _NUMERACAO.findall(resto)]
    numeracao += [n for n in _BARRA_ZERO.findall(resto) if n not in numeracao]
    return Medidas(tuple(dict.fromkeys(exigidas)), tuple(dict.fromkeys(opcoes)),
                   tuple(dict.fromkeys(soltas)), tuple(dict.fromkeys(numeracao)),
                   tuple(dict.fromkeys("A" + f for f in _FORMATO.findall(resto))),
                   codigos, tuple(dict.fromkeys(campos)), tuple(dict.fromkeys(alternativas)))


# ISO 216, em milímetros
FORMATOS = {"A3": (Decimal(297), Decimal(420)), "A4": (Decimal(210), Decimal(297)),
            "A5": (Decimal(148), Decimal(210)), "A2": (Decimal(420), Decimal(594))}
