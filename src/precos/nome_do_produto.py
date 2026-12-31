"""
A fonte OFERECE o produto do item, ou só o cita?

Medido nas cestas de produção (27/12/2026): cor, volume ou diâmetro iguais
bastavam para provar equivalência quando o nome do item aparecia em qualquer
canto da fonte. Tinta "indicada para superfícies de reboco, massa acrílica"
virou preço de massa acrílica; luva, joelho e registro "para tubo soldável"
viraram preço de tubo; emenda "para forro PVC", preço de forro.

O nome citado como APLICAÇÃO ("para tubo") ou como ACESSÓRIO ("com tampa")
não nomeia o que está à venda. Sem o nome, a referência não some: vai para a
revisão, porque pode ser sinônimo que o sistema não conhece.
"""

from __future__ import annotations

import re
import unicodedata

_LIGACAO = r"(?:(?:USO|USAR|UTILIZACAO|APLICACAO)\s+(?:EM|NO|NA|DE)\s+)?(?:(?:O|A|OS|AS|DE)\s+)?"
# "para tubo", "p/ tubos e conexões", "com tampa"
_CITADO = re.compile(
    rf"(?<![A-Z])(?:PARA\s+|P/\s*|COM\s+|C/\s*){_LIGACAO}[A-Z]+(?:\s+(?:E|OU)\s+[A-Z]+)?")
# "indicado para pintura de superfícies … de reboco, massa acrílica, texturas"
# "PINTURA" fica: é o nome do item quando se contrata a pintura de paredes
_INDICACAO = re.compile(
    r"(?:(?<![A-Z])INDICAD[OA]S?\s+(?:PARA|EM)|(?<![A-Z])RECOMENDAD[OA]S?\s+(?:PARA|EM)|"
    r"(?<=PINTURA)\s+(?:DE|EM|SOBRE)|(?<=PINTURAS)\s+(?:DE|EM|SOBRE))(?![A-Z])[^.;:\n]*")
# o que vem antes do nome no texto de compra ("Fornecimento e instalação de…")
_ABERTURA = re.compile(
    r"^[\W\d]*(?:(?:AQUISICAO|FORNECIMENTO|INSTALACAO|COMPRA|REGISTRO DE PRECOS?)"
    r"(?:\s+(?:E|COM|DE|DO|DA|PARA))*\s+)+")
# item que começa pela embalagem, pelo ato ou por palavra genérica: a primeira
# palavra não é o nome do produto, e a fonte não precisa repeti-la
_NAO_E_NOME = frozenset({
    "CAIXA", "PACOTE", "KIT", "CONJUNTO", "ROLO", "RESMA", "FRASCO", "BALDE",
    "LATA", "GALAO", "GARRAFAO", "SACO", "JOGO", "PAR", "BLOCO", "UNIDADE",
    "MATERIAL", "PRODUTO", "ITEM", "AQUISICAO", "FORNECIMENTO", "COMPRA",
    "CONTRATACAO", "LOCACAO", "ALUGUEL", "SERVICO", "SERVICOS", "PRESTACAO",
    "MANUTENCAO", "EXECUCAO", "INSTALACAO", "EQUIPAMENTO", "APARELHO"})
_VAZIAS = frozenset({"DE", "DA", "DO", "DAS", "DOS", "PARA", "COM", "SEM", "EM",
                     "TIPO", "ESPECIFICACAO", "COR", "NOVO", "NOVA"})
# "PORTA DE VIDRO" comprada como "vidro temperado … para portas". Só material:
# "PORTA CANETA" não é caneta, nem "RODA FORRO" é forro.
_MATERIAIS = frozenset({"VIDRO", "PLASTICO", "PLASTICA", "PAPEL", "MADEIRA"})
# o mesmo bem com outro nome (as demais famílias vêm de `expansao.FAMILIAS`)
_IRMAOS = (("PILHA", "BATERIA"), ("LUBRIFICANTE", "OLEO"),
           ("BACIA SANITARIA", "VASO SANITARIO"),
           # planilha de obra × catálogo (cotação de 383 itens, 27/12/2026)
           ("DPS", "PROTETOR CONTRA SURTO", "PROTETOR DE SURTO"),
           ("BLOQUETE", "BLOQUETO", "PAVER", "INTERTRAVADO", "INTERTRAVADOS"),
           ("MADERITE", "MADEIRITE"))


def _norm(texto) -> str:
    base = unicodedata.normalize("NFKD", str(texto or "").upper())
    return "".join(c for c in base if not unicodedata.combining(c))


def _palavras(texto: str) -> list[str]:
    return [p for p in re.findall(r"[A-Z0-9]+", texto)
            if len(p) > 2 and p.isalpha() and p not in _VAZIAS]


_PLURAIS = (("OES", "AO"), ("AES", "AO"), ("RES", "R"), ("ZES", "Z"), ("SES", "S"),
            ("EIS", "EL"), ("AIS", "AL"), ("OIS", "OL"), ("IS", "IL"), ("NS", "M"),
            ("S", ""))


def _formas(palavra: str) -> set[str]:
    """A palavra e os singulares possíveis: MOTORES → MOTOR, ANEIS → ANEL."""
    return {palavra} | {palavra[:-len(fim)] + troca for fim, troca in _PLURAIS
                        if len(palavra) > 3 and palavra.endswith(fim)}


def _mesmo(a: str, b: str) -> bool:
    if _formas(a) & _formas(b):
        return True
    a, b = sorted((min(_formas(a), key=len), min(_formas(b), key=len)), key=len)
    if len(a) < 6:
        return False
    # "DISJUNTO" (planilha real) e "DISJUNTOR"; "AUTOMÁTICO" e "AUTOMÁTICA"
    return (b.startswith(a) and len(b) - len(a) <= 2) or (
        len(a) == len(b) and a[:-1] == b[:-1])


def _da_mesma_familia(item: str, fonte: str) -> bool:
    from . import expansao

    for familia in (*expansao.FAMILIAS, *_IRMAOS):
        tem = [any(expansao._com_palavra(t, nome) for nome in familia)  # noqa: SLF001
               for t in (item, fonte)]
        if all(tem):
            return True
    return False


def nome(descricao_item) -> str:
    """A primeira palavra do item, quando ela nomeia o produto; senão ""."""
    palavras = _palavras(_norm(descricao_item))
    return palavras[0] if palavras and palavras[0] not in _NAO_E_NOME else ""


def oferecido(descricao_item, descricao_fonte) -> bool:
    """A fonte nomeia o produto do item como aquilo que ela vende?"""
    procurado = nome(descricao_item)
    if not procurado:
        return True
    item, fonte = _norm(descricao_item), _norm(descricao_fonte)
    a_venda = _CITADO.sub(" ; ", _INDICACAO.sub(" ; ", fonte))
    palavras = _palavras(a_venda)
    # a tinta que cita a massa como superfície ("em reboco, repintura e massa")
    # virou preço de massa acrílica (28/12/2026)
    if {procurado, *_palavras(_ABERTURA.sub("", fonte))[:1]} == {"MASSA", "TINTA"}:
        return False
    # "BLOQUETE/PISO INTERTRAVADO": os dois nomes valem
    inicio = re.match(r"\W*([A-Z]+(?:\s*/\s*[A-Z]+)+)", item)
    nomes = _palavras(inicio.group(1)) if inicio else [procurado]
    if any(_mesmo(n, p) for n in nomes for p in palavras):
        return True
    # "CONTRACAPA" escrita "contra capa"
    if len(procurado) >= 8 and any(a + b == procurado
                                   for a, b in zip(palavras, palavras[1:])):
        return True
    # "POUCH PLÁSTICO para plastificação" × "Plástico para plastificação";
    # "PORTA DE VIDRO" × "Fornecimento e instalação de vidro … para portas"
    segundo = _palavras(re.split(r"(?<![A-Z])PARA(?![A-Z])", item)[0])[1:2]
    abertura = _palavras(_ABERTURA.sub("", fonte))[:1]
    if segundo and segundo[0] in _MATERIAIS and abertura and _mesmo(segundo[0], abertura[0]):
        return True
    return _da_mesma_familia(item, a_venda)
