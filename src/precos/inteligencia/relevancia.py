"""
Classificação do candidato por relevância TÉCNICA, com pontos e motivos.

Três saídas:

* ACEITO    — o núcleo é o mesmo e toda característica essencial está escrita
              na fonte;
* REVISAR   — nada contradiz, mas falta na fonte algo que o item exige;
* REJEITADO — a fonte diz outra coisa.

Preço não entra (nem chega aqui): a função só recebe textos e unidades. As
barreiras que o motor já tem continuam mandando — `atributos.conflito` e
`equivalencia` são consultadas, e o que elas contradizem é rejeitado aqui
também. A pontuação ordena e explica; quem decide é a regra, não a nota.
"""

from __future__ import annotations

import re
from functools import lru_cache
from dataclasses import dataclass, replace
from decimal import Decimal

from . import dicionario
from .normalizacao import FORMATOS, Medida, medidas, normalizar, raiz, singular
from .nucleo import (COMPILADOS, CORES, PECAS, SEM_MISTURA, SO_CONTRADIZEM, VARIAS_CORES, Perfil, marcas_reversas,
                     perfil, vale_para)

ACEITO, REVISAR, REJEITADO = "aceito", "revisar", "rejeitado"
PESO_NUCLEO, PESO_ESSENCIAL, PESO_MEDIDA, PESO_COMPLEMENTAR = 40, 30, 20, 10
FOLGA = Decimal("0.015")        # 162 × 229 e 160 × 230 são o mesmo envelope
_FOLGA_DE = {"comprimento": FOLGA, "polegada": Decimal(0)}
# medida que a fonte costuma omitir sem que mude o produto
_SO_CONTRADIZ = frozenset({"tensao", "resistencia", "curto", "potencia"})


# aqui a tensão separa um modelo do outro
_TENSAO_DEFINE = frozenset({"DISPOSITIVO", "DPS", "BATERIA"})


@dataclass(frozen=True)
class Motivo:
    efeito: str        # "confere" | "falta" | "contradiz"
    atributo: str
    texto: str


@dataclass(frozen=True)
class Classificacao:
    decisao: str
    pontos: int
    motivos: tuple[Motivo, ...]

    @property
    def explicacao(self) -> str:
        """Uma frase para a tela: por que não entrou, ou o que conferiu."""
        efeito = {REJEITADO: "contradiz", REVISAR: "falta"}.get(self.decisao, "confere")
        return "; ".join(m.texto for m in self.motivos if m.efeito == efeito)


# ---------------------------------------------------------------------------
# Núcleo
# ---------------------------------------------------------------------------
@lru_cache(maxsize=4096)
def _padrao(modelo: str, palavra: str) -> re.Pattern:
    """`modelo` com @ no lugar da palavra. Guardado: o cache do `re` tem 512
    vagas e o motor já as disputa, então cada par recompilava tudo."""
    return re.compile(modelo.replace("@", palavra))


def _nomeia(palavra: str, fonte: Perfil) -> bool:
    """Falso para "RISCÁVEL COM CANETA" e para o rótulo "TAMANHO GRAMPO:"."""
    return not _padrao(r"^.*?(?:\b(?:COM|PARA|P|DE)\s+@|(?<!^)\b@(?:S|ES)?\s*:)", palavra).search(
                         fonte.texto[: fonte.texto.find(palavra) + len(palavra) + 4])


def _dois_nomes(a: Perfil, b: Perfil) -> bool:
    """O texto de `a` apresenta o produto com dois nomes e um deles é o de `b`:
    "PILHA - BATERIA", "Porta-canetas / Organizador de mesa", "COLA QUENTE
    GROSSA: bastão de cola". O segundo nome abre um trecho, e tudo que
    distingue `b` precisa estar em `a`."""
    if a.cabeca in PECAS or b.cabeca in PECAS or a.servico != b.servico or not b.cabeca:
        return False
    abre = _padrao(r"(?:(?<= )[-/]|[/:.]) ?@(?:S|ES)?\b(?! ?:)", b.cabeca).search(a.texto[:_ATE])
    if not abre or re.search(r"\b[A-Z]+ ?: ?[^:]*$", a.texto[:abre.start()]) and a.catalogo:
        return False
    return all(raiz(p) in a.raizes for p in b.essenciais)


_ATE = 120


def _nucleo(item: Perfil, fonte: Perfil) -> tuple[Motivo, frozenset[str]]:
    """O motivo e as palavras do item já provadas por equivalência."""
    if fonte.servico and not item.servico:
        return Motivo("contradiz", "natureza", "a fonte contrata serviço ou "
                      "instalação, não o produto"), frozenset()
    comuns = [c for c in item.conceitos if c in fonte.conceitos]
    for id_ in comuns:
        conceito = dicionario.por_id(id_)
        # "FITA ADESIVA, PAPEL MADEIRA" vende a fita; só no grupo guarda-chuva
        # do catálogo o produto pode vir depois do nome
        abre = conceito.cabecas & (fonte.cabecas | (
            {c for c in fonte.inicio[:3] if _nomeia(c, fonte)} if fonte.catalogo else set()))
        peca = fonte.cabeca in PECAS and fonte.cabeca not in conceito.cabecas
        if item.cabeca in conceito.cabecas | item.conceitos[id_] and abre and not peca:
            outra = fonte.conceitos[id_]
            texto = f"mesmo produto ({item.cabeca.lower()})"
            if outra != item.conceitos[id_]:
                texto = (f"\"{' '.join(sorted(outra)).lower()}\" é o mesmo produto "
                         f"que \"{' '.join(sorted(item.conceitos[id_])).lower()}\"")
            return Motivo("confere", "produto", texto), item.conceitos[id_]
    if {raiz(c) for c in item.cabecas} & {raiz(c) for c in fonte.cabecas}:
        return Motivo("confere", "produto", f"mesmo produto ({item.cabeca.lower()})"), frozenset()
    if fonte.catalogo and item.cabeca in fonte.tipo:
        return Motivo("confere", "produto", f"{item.cabeca.lower()} é o tipo informado no "
                      f"grupo \"{fonte.nome.lower()[:40]}\""), frozenset()
    if item.cabeca in fonte.inicio[:3] and fonte.cabeca not in PECAS:
        return Motivo("falta", "produto", f"a fonte cita {item.cabeca.lower()}, mas nomeia "
                      f"\"{fonte.nome.lower()[:40]}\""), frozenset()
    if _dois_nomes(item, fonte) or _dois_nomes(fonte, item):
        return Motivo("falta", "produto", f"\"{fonte.nome.lower()[:40]}\" e {item.cabeca.lower()} "
                      "aparecem como nomes do mesmo produto, sem prova"), frozenset()
    return Motivo("contradiz", "produto", f"a fonte vende \"{fonte.nome.lower()[:40]}\", "
                  f"não {item.cabeca.lower()}"), frozenset()


# ---------------------------------------------------------------------------
# Características
# ---------------------------------------------------------------------------
_MULTIPLO = re.compile(r"\bDUPL[OA]|\bTRIPL[OA]")
_DE_TAMANHO = frozenset({"LARG", "ESTREIT", "FIN", "GROSS", "LONG", "CURT"})
_DE_PESO = frozenset({"PESAD", "LEVE"})


def _palavras(item: Perfil, fonte: Perfil, provadas: frozenset[str]) -> list[Motivo]:
    saida = []
    contexto = item.presentes
    com_espessura = item.medidas.da("espessura") or item.medidas.da("gramatura")
    com_medida = item.medidas.da("comprimento") or item.medidas.sem_unidade
    for palavra in item.essenciais:
        if palavra in provadas or any(
                palavra in f or len(f) > 4 and palavra.startswith(f) for f in _exclusivas(item)):
            continue
        r = raiz(palavra)
        do_nome = [i for i, forma in item.conceitos.items() if palavra in forma
                   and item.cabeca in forma]
        if do_nome and r in fonte.raizes and not fonte.catalogo \
                and not any(i in fonte.conceitos for i in do_nome):
            saida.append(Motivo("falta", "característica", f"a fonte cita \"{palavra.lower()}\" "
                                f"longe de \"{item.cabeca.lower()}\": pode ser outra coisa"))
            continue
        if r in fonte.raizes or (len(r) >= 5 and r in fonte.texto):
            nega = _padrao(r"\b(?:SEM|NAO) (?:[A-Z]+ (?:E|OU|NEM) )?@", palavra)
            if nega.search(fonte.texto) and not nega.search(item.texto):
                saida.append(Motivo("contradiz", "característica",
                                    f"a fonte diz que não tem \"{palavra.lower()}\""))
            else:
                saida.append(Motivo("confere", "característica", palavra.lower()))
            continue
        outra = dicionario.atende(palavra, fonte.presentes, contexto)
        if outra:
            saida.append(Motivo("confere", "característica",
                                f"{palavra.lower()} (a fonte escreve \"{outra.lower()}\")"))
        elif palavra == "SIMPLES" and not _MULTIPLO.search(fonte.texto):
            continue        # só se escreve quando há o duplo
        elif not (com_medida and r in _DE_TAMANHO or com_espessura and r in _DE_PESO):
            # com a medida escrita no item, "larga" ou "pesada" não acrescenta nada
            saida.append(Motivo("falta", "característica",
                                f"a fonte não informa \"{palavra.lower()}\""))
    return saida


def _exclusivas(item: Perfil) -> list[str]:
    """Palavras já tratadas como opção de um grupo (soldável, monopolar…)."""
    achadas = []
    for grupo in item.opcoes:
        if vale_para(grupo, item.cabeca):
            for opcao in item.opcoes[grupo]:
                achadas += [m.group(0) for m in COMPILADOS[grupo][opcao].finditer(item.texto)]
    return achadas


def _opcoes(item: Perfil, fonte: Perfil) -> list[Motivo]:
    saida = []
    for grupo, minhas in item.opcoes.items():
        if not vale_para(grupo, item.cabeca):
            continue
        dela = fonte.opcoes.get(grupo, frozenset())
        pedido, dito = " e ".join(sorted(minhas)), " e ".join(sorted(dela))
        if not dela:
            # tubo soldável até 32 mm, de 60 e de 85 mm só existe na linha de água fria
            pequeno = grupo == "aplicação" and minhas == {"água fria"} and any(
                m.valor <= 32 or m.valor in (60, 85) for m in item.medidas.da("comprimento"))
            if pequeno or grupo in SO_CONTRADIZEM:
                continue
            saida.append(Motivo("falta", grupo, f"a fonte não informa {grupo} ({pedido})"))
        elif grupo == "acionamento" and minhas < dela:
            saida.append(Motivo("falta", grupo, f"a fonte cita {dito}; o item pede só {pedido}"))
        elif grupo in SEM_MISTURA and minhas < dela:
            saida.append(Motivo("falta", grupo, f"a fonte cita {dito}; o item pede {pedido}"))
        elif minhas & dela and (
                grupo != "fixação" or minhas == dela
                # na conexão com bucha de latão, o lado da bucha é o roscável
                or "LATAO" in item.presentes & fonte.presentes
                # …e "25 MM X 3/4"" já diz: lado soldável em milímetro, roscável em polegada
                or minhas < dela and item.medidas.da("polegada") and item.medidas.da("comprimento")):
            saida.append(Motivo("confere", grupo, " e ".join(sorted(minhas & dela))))
        else:
            saida.append(Motivo("contradiz", grupo,
                                f"{grupo}: {dito} na fonte, {pedido} no item"))
    return saida


# no PVC de água fria a cor segue a linha: soldável marrom, roscável branca
_COR_DA_LINHA = {"MARRO": "soldável", "BRANC": "roscável"}


_COR_OU_COR = re.compile(r"\b([A-Z]{4,}) OU ([A-Z]{4,})\b")


def _cores(item: Perfil, fonte: Perfil) -> list[Motivo]:
    saida = []
    opcoes = _COR_OU_COR.search(item.texto)
    if opcoes:
        # "azul ou preto": basta uma das duas
        duas = {CORES.get(singular(p)) for p in opcoes.groups()}
        if None not in duas and duas & {CORES[p] for p in fonte.presentes if p in CORES}:
            return [Motivo("confere", "cor", opcoes.group(0).lower())]
    for cor in item.cores:
        if any(r.startswith(cor) for r in fonte.raizes) or (
                cor == "AMAREL" and "OURO" in fonte.presentes):
            saida.append(Motivo("confere", "cor", cor.lower()))
        elif any(CORES[p] != cor for p in fonte.presentes if p in CORES) \
                and not VARIAS_CORES.search(fonte.texto):
            saida.append(Motivo("contradiz", "cor", "a cor da fonte é outra"))
        elif not (fonte.opcoes.get("aplicação") == {"água fria"}
                  and _COR_DA_LINHA.get(cor, "-") in fonte.opcoes.get("fixação", ())
                  and vale_para("aplicação", item.cabeca)):
            saida.append(Motivo("falta", "cor", "a fonte não informa a cor pedida"))
    if not saida and _TRANSPARENTE.search(item.texto) and not _TRANSPARENTE.search(fonte.texto) \
            and any(p in CORES for p in fonte.presentes):
        saida.append(Motivo("falta", "cor", "o item é transparente e a fonte informa uma cor"))
    return saida


def _cor_da_especificacao(item: Perfil, fonte: Perfil) -> Motivo | None:
    """O nome não traz cor e a especificação traz uma só."""
    if item.cores or VARIAS_CORES.search(item.texto):
        return None
    minha = {CORES[p] for p in item.presentes if p in CORES}
    dela = {CORES[p] for p in fonte.presentes if p in CORES}
    if any(cor in fonte.texto for cor in minha) and not VARIAS_CORES.search(fonte.texto):
        return None
    if len(minha) != 1 or minha & dela and not VARIAS_CORES.search(fonte.texto) \
            or not dela and not VARIAS_CORES.search(fonte.texto):
        return None
    return Motivo("falta", "cor", "a especificação do item pede uma cor e a fonte traz outra")


_MATERIAL = re.compile(r"\b(PVC|POLIPROPILENO|PLASTICO|ALUMINIO|ACO|FERRO|LATAO|COBRE|MADEIRA|"
                       r"VIDRO|CONCRETO|PAPELAO|CARTAO|CARTOLINA|ZINCO|INOX)\b")
_MESMO_MATERIAL = {"PAPELAO": "CARTAO", "CARTOLINA": "CARTAO", "INOX": "ACO"}
_CAMPO_MATERIAL = re.compile(r"\bMATERIAL ?: ?([^:,;]*)")


def _material(item: Perfil, fonte: Perfil) -> Motivo | None:
    """O item só cita um material e o campo MATERIAL da fonte diz outro."""
    meu = {_MESMO_MATERIAL.get(m, m) for m in _MATERIAL.findall(item.texto)}
    campo = _CAMPO_MATERIAL.search(fonte.texto)
    if len(meu) != 1 or not campo:
        return None
    (pedido,) = meu
    dela = {_MESMO_MATERIAL.get(m, m) for m in _MATERIAL.findall(campo.group(1))}
    if not dela or pedido in dela or pedido in fonte.presentes \
            or dicionario.atende(pedido, fonte.presentes, item.presentes):
        return None
    return Motivo("falta", "material", f"material {'/'.join(sorted(dela)).lower()} na fonte, "
                  f"{pedido.lower()} no item")


_TRANSPARENTE = re.compile(r"\bTRANSPAREN|\bINCOLOR|\bCRISTAL\b")


def _contagens(item: Perfil, fonte: Perfil) -> list[Motivo]:
    saida = []
    for o_que, minhas in item.contagens.items():
        if o_que == "POLO" and vale_para("polos", item.cabeca) and "polos" in item.opcoes:
            continue        # já conferido como monopolar, bipolar…
        dela = fonte.contagens.get(o_que)
        texto = f"{'/'.join(map(str, sorted(minhas)))} {o_que.lower()}(s)"
        if dela is None:
            if o_que != "CONDUTOR" or min(minhas) > 1:
                saida.append(Motivo("falta", "quantidade", f"a fonte não informa {texto}"))
        elif minhas & dela:
            saida.append(Motivo("confere", "quantidade", texto))
        else:
            saida.append(Motivo("contradiz", "quantidade",
                                f"{'/'.join(map(str, sorted(dela)))} {o_que.lower()}(s) na "
                                f"fonte, {texto} no item"))
    return saida


# ---------------------------------------------------------------------------
# Medidas
# ---------------------------------------------------------------------------
_ESCALAS = (Decimal(1), Decimal(10), Decimal(1000))
# campo sem unidade → base: "COMPRIMENTO: 330" pode ser mm, cm ou m, nunca décimo de mm
_ESCALAS_DE = {"comprimento": _ESCALAS, "massa": (Decimal(1), Decimal(1000)),
               "volume": (Decimal(1), Decimal(1000)),
               "espessura": (Decimal(1), Decimal("0.001"))}


def _bate(pedida: Medida, dela: list[Medida], soltas: tuple[Decimal, ...]) -> bool:
    folga = _FOLGA_DE.get(pedida.dimensao, Decimal(0))
    if pedida.dimensao == "comprimento" and pedida.valor < 100:
        folga = Decimal(0)
    for m in dela:
        teto = m.ate if m.ate is not None else m.valor
        if pedida.contem(m.valor, folga) and (pedida.ate is None or pedida.contem(teto, folga)):
            return True
        if m.ate is not None and pedida.ate is None and m.contem(pedida.valor):
            return True
    # campo do catálogo sem unidade ("BITOLA: 8"): mesmo número em outra escala
    if pedida.ate is not None and pedida.dimensao not in _FOLGA_DE and any(pedida.contem(s) for s in soltas):
        return True
    valor = pedida.valor.normalize()
    return any(s and valor == (s * e).normalize() for s in soltas
               for e in _ESCALAS_DE.get(pedida.dimensao, (Decimal(1),)))


def _medidas(item: Perfil, fonte: Perfil) -> list[Motivo]:
    saida: list[Motivo] = []
    minhas, dela = item.medidas, fonte.medidas_todas
    formato = {v for f in dela.formato if f in FORMATOS for v in FORMATOS[f]}
    em_mm = [m for m in dela.exigidas + dela.opcoes if m.dimensao == "comprimento"]
    for dimensao in dict.fromkeys(m.dimensao for m in minhas.exigidas):
        pedidas = [m for m in minhas.exigidas if m.dimensao == dimensao]
        tem = dela.da(dimensao)
        if dimensao == "comprimento":
            tem = tem + [Medida("comprimento", v) for v in formato]
        # a faixa pedida ("até 40 A") aceita qualquer valor dentro dela
        batem = [m for m in pedidas if _bate(m, tem, dela.soltas(dimensao))]
        faltando = [m.texto.lower() for m in pedidas if m not in batem]
        do_nome = fonte.medidas.da(dimensao) if not fonte.catalogo else []
        if not faltando and dimensao == "comprimento" and len(do_nome) >= len(pedidas) \
                and not any(_bate(m, medidas(fonte.nome).da(dimensao) or do_nome, ())
                            for m in pedidas):
            saida.append(Motivo("falta", dimensao, "a fonte traz duas medidas: a do nome é outra"))
        elif not faltando:
            saida.append(Motivo("confere", dimensao, ", ".join(m.texto.lower() for m in pedidas)))
        elif tem and len({m.valor for m in tem}) >= len(pedidas) or (tem and not batem):
            saida.append(Motivo("contradiz", dimensao,
                                f"{dimensao} {', '.join(sorted({m.texto.lower() or str(m.valor) for m in tem}))[:60]} "
                                f"na fonte, {', '.join(faltando)} no item"))
        elif dimensao not in _SO_CONTRADIZ or dimensao == "tensao" and \
                item.cabeca in _TENSAO_DEFINE:
            saida.append(Motivo("falta", dimensao, f"a fonte não informa {', '.join(faltando)}"))
    for opcoes in minhas.alternativas:
        dims = {m.dimensao for m in opcoes}
        tem = [m for d in dims for m in dela.da(d)]
        texto = " ou ".join(m.texto.lower() for m in opcoes)
        if any(_bate(m, tem, dela.soltas(m.dimensao)) for m in opcoes):
            saida.append(Motivo("confere", "medida", texto))
        else:
            saida.append(Motivo("contradiz" if tem else "falta", "medida",
                                f"a fonte não traz {texto}"))
    if minhas.sem_unidade:
        valores = [m.valor for m in em_mm + dela.da("polegada")] + list(dela.lados) \
            + list(formato)
        falta = [s for s in minhas.sem_unidade
                 if not any(_mesma_grandeza(s, v) for v in valores)]
        texto = " x ".join(format(s.normalize(), "f") for s in minhas.sem_unidade)
        if not falta:
            saida.append(Motivo("confere", "medida", texto))
        elif len(set(valores)) >= len(minhas.sem_unidade):
            saida.append(Motivo("contradiz", "medida", f"as medidas da fonte não são {texto}"))
        else:
            saida.append(Motivo("falta", "medida", f"a fonte não informa {texto}"))
    if not minhas.formato and not minhas.da("comprimento") and not minhas.sem_unidade \
            and item.medidas_todas.formato and item.cabeca != "PASTA" \
            and "OFICIO" not in item.presentes:
        # "CAPA PARA ENCADERNAÇÃO. ESPECIFICAÇÃO: formato A4": o tamanho está lá.
        # A pasta "para A4" é maior que a folha, e "A4 ou ofício" aceita os dois.
        minhas = replace(minhas, formato=item.medidas_todas.formato)
    if minhas.formato:
        lados = [m.valor for m in em_mm] + list(dela.lados)
        ok = set(minhas.formato) & set(dela.formato) or any(
            f in FORMATOS and all(any(_mesma_grandeza(v, x) for x in lados) for v in FORMATOS[f])
            for f in minhas.formato)
        texto = "/".join(minhas.formato)
        if ok:
            saida.append(Motivo("confere", "formato", texto))
        elif dela.formato or len(set(lados)) >= 2:
            saida.append(Motivo("contradiz", "formato", f"o formato da fonte não é {texto}"))
        else:
            saida.append(Motivo("falta", "formato", f"a fonte não informa o formato {texto}"))
    if minhas.numeracao:
        texto = "/".join(minhas.numeracao)
        if set(minhas.numeracao) & (set(dela.numeracao) | {format(s.normalize(), "f")
                                                           for s in dela.soltas("")}):
            saida.append(Motivo("confere", "número", f"nº {texto}"))
        else:
            saida.append(Motivo("contradiz" if dela.numeracao else "falta", "número",
                                f"nº {'/'.join(dela.numeracao) or 'não informado'} na fonte, "
                                f"nº {texto} no item"))
    for codigo in minhas.codigos:
        prefixo = codigo.rstrip("0123456789")
        outro = [c for c in dela.codigos if c.rstrip("0123456789") == prefixo and c != codigo]
        if codigo in dela.codigos or codigo in fonte.texto.replace(" ", ""):
            if outro and not set(outro) & set(minhas.codigos):
                saida.append(Motivo("falta", "código", f"a fonte cita {codigo} e {outro[0]}"))
            else:
                saida.append(Motivo("confere", "código", codigo))
        else:
            saida.append(Motivo("contradiz" if outro else "falta", "código",
                                f"{outro[0] if outro else 'nada'} na fonte, {codigo} no item"))
    return saida


def _tamanho_da_especificacao(item: Perfil, fonte: Perfil) -> Motivo | None:
    """O nome não traz tamanho e a especificação traz: diferença ali pede
    revisão, não rejeição — a especificação costuma ser aproximada."""
    if any(m.dimensao == "comprimento" for m in item.medidas.exigidas + item.medidas.opcoes) \
            or item.medidas.sem_unidade or item.medidas.formato:
        return None
    meus = [m.valor for m in item.medidas_todas.exigidas if m.dimensao == "comprimento"]
    dela = [m.valor for m in fonte.medidas_todas.exigidas if m.dimensao == "comprimento"] \
        + list(fonte.medidas_todas.lados)
    if len(meus) < 2 or len(dela) < 2:
        return None
    fora = [v for v in meus if not any(abs(v - d * e) <= v * _FOLGA_ESPECIFICACAO
                                       for d in dela for e in _ESCALAS)]
    if not fora:
        return None
    return Motivo("falta", "tamanho", "a especificação do item pede "
                  + " x ".join(f"{v.normalize():f}" for v in meus) + " mm e a fonte é de outro tamanho")


_FOLGA_ESPECIFICACAO = Decimal("0.1")
# o que a especificação mede e que muda o produto entregue
_DEFINEM = ("massa", "volume", "comprimento", "folhas")


def _medida_da_especificacao(item: Perfil, fonte: Perfil) -> list[Motivo]:
    """O nome cala uma dimensão que a especificação informa ("Medida 13mm",
    "rolo com 1 kg", "60 a 100 folhas"): ali ela também é essencial."""
    saida = []
    for dimensao in _DEFINEM:
        minhas = [m for m in item.medidas_todas.exigidas if m.dimensao == dimensao]
        if item.medidas.da(dimensao) or len(minhas) != 1:
            continue
        if dimensao == "comprimento" and (item.medidas.sem_unidade or item.medidas.formato
                                          or item.medidas.da("polegada")):
            continue
        (minha,) = minhas
        dela = fonte.medidas_todas.da(dimensao)
        soltas = fonte.medidas_todas.soltas(dimensao)
        resma = dimensao == "folhas" and minha.valor == 500 and "RESMA" in fonte.presentes
        if resma or _bate(minha, dela, soltas):
            saida.append(Motivo("confere", dimensao, minha.texto.lower()))
        else:
            saida.append(Motivo("falta", dimensao, f"a especificação pede {minha.texto.lower()} "
                                "e a fonte não confirma"))
    return saida


def _mesma_grandeza(a: Decimal, b: Decimal) -> bool:
    return any(abs(a * e - b) <= b * FOLGA or abs(a - b * e) <= a * FOLGA
               for e in _ESCALAS)


# ---------------------------------------------------------------------------
# Decisão
# ---------------------------------------------------------------------------
# é composição do conjunto, conferida em `nucleo`; a regra antiga lê "APENAS" como tipo
_SO_O_MODULO = re.compile(r"\(\s*APENAS\s+M[OÓ]DULO\s*\)", re.I)
_COMO_UNIDADE = {"FOLHA": "UNIDADE", "FL": "UNIDADE", "PEÇA": "UNIDADE"}


def _barreiras(item: str, fonte: str, unidade_item: str, unidade_fonte: str) -> Motivo | None:
    """O que o motor atual já contradiz continua fora."""
    from .. import atributos, equivalencia

    normal = normalizar(fonte)
    item = _SO_O_MODULO.sub(" ", item)
    if "TESOURA" in normal and re.search(r"\bARREDONDAD|\bSEM PONTA", normalizar(item)):
        # na tesoura as duas formas dizem o mesmo; a regra antiga lê "não tem ponta"
        fonte = re.sub(r"\bsem pontas?\b", "ponta arredondada", fonte, flags=re.I)
    texto_da_fonte = (_CAIXA_DE_PAREDE.sub("EMBUTIR", normal)
                      if _CAIXA_DE_PAREDE.search(normal) else fonte)
    unidade = _COMO_UNIDADE.get(unidade_item.upper(), unidade_item)
    achado = atributos.conflito(item, texto_da_fonte, unidade_item=unidade,
                                unidade_fonte=unidade_fonte)
    if achado is not None and achado.tipo != atributos.CONTRADIZ:
        # "falta" pode ser só escrita que a regra antiga não lê ("PASTA A - Z")
        achado = atributos.conflito(normalizar(item), normalizar(texto_da_fonte),
                                    unidade_item=unidade, unidade_fonte=unidade_fonte)
    if achado is not None and achado.tipo == atributos.CONTRADIZ:
        return Motivo("contradiz", achado.atributo, achado.motivo)
    classe = equivalencia.classificar(item, fonte, unidade_item=unidade_item or "",
                                      unidade_fonte=unidade_fonte or "")
    if classe is not None and classe.classe == equivalencia.INCOMPATIVEL:
        return Motivo("contradiz", "especificação", "; ".join(classe.divergem))
    if achado is not None:
        return Motivo("falta", achado.atributo, achado.motivo)
    return None


# item comprado a granel → (nomes da unidade, dimensão que permite converter)
_GRANEL = ((re.compile(r"\b(?:QUILO|KG|KILO)"), "massa"), (re.compile(r"^(?:LITRO|L$|LT)"), "volume"),
           (re.compile(r"^(?:METRO|M$|MT|MTS)(?! ?(?:2|3|QUAD|CUB))"), "comprimento"))


_GRAMPO = re.compile(r"(?<![\d/])(?:(\d{1,2})[-/])?(\d{1,2})/(\d{1,2})(?![\d/])")
_PLASTICOS = re.compile(r"\bACRILIC|\bPOLIESTIRENO|\bPOLIPROPILENO|\bPLASTIC|\bPVC\b|\bABS\b")
_OUTRO_MATERIAL = re.compile(r"\bMETAL|\bARAMAD|\bACO\b|\bMADEIRA|\bMDF\b")


def _tensoes(p: Perfil) -> set[Decimal]:
    return {m.valor for m in p.medidas_todas.da("tensao")} | set(p.medidas_todas.soltas("tensao")
                                                                 if "TENSAO" in p.texto else ())


def _especificacao(item: Perfil, fonte: Perfil) -> list[Motivo]:
    """O que só a especificação do item traz e a fonte contradiz."""
    saida = []
    if item.cabeca in ("GRAMPEADOR", "GRAMPO"):
        meus, dela = ({(a, c) for x, b, c in _GRAMPO.findall(p.texto) for a in (x, b) if a}
                      for p in (item, fonte))
        if meus and dela and not meus & dela:
            saida.append(Motivo("contradiz", "grampo", "grampo "
                                f"{'/'.join(min(dela))} na fonte, {'/'.join(min(meus))} no item"))
    if re.search(r"\bBIVOLT|\b1[12]\dV? ?[X/A-] ?2[23]\d", item.texto) \
            and "BIVOLT" not in fonte.texto and not re.search(
                r"\b1[12]\d ?V? ?(?:[X/A-]|OU|E) ?2[23]\d", fonte.texto):
        dela = {v for v in _tensoes(fonte) if 100 <= v <= 240}
        if len(dela) == 1:
            saida.append(Motivo("contradiz", "tensao", f"só {dela.pop():f} V na fonte, "
                                "o item é bivolt"))
    for dimensao in ("potencia", "corrente"):
        # só contradiz quando os dois lados informam um valor único e diferente
        meus, dela = ({m.valor for m in p.medidas_todas.da(dimensao) if m.ate is None}
                      | set(v for r, v in p.medidas_todas.campos if r == dimensao.upper())
                      for p in (item, fonte))
        if len(meus) == 1 and len(dela) == 1 and meus != dela \
                and not item.medidas.da(dimensao):
            saida.append(Motivo("contradiz", dimensao, f"{dimensao} {dela.pop():f} na fonte, "
                                f"{meus.pop():f} no item"))
    for codigo in set(item.medidas_todas.codigos) - set(item.medidas.codigos):
        prefixo = codigo.rstrip("0123456789")
        outros = [c for c in fonte.medidas_todas.codigos if c.rstrip("0123456789") == prefixo]
        if outros and codigo not in outros:
            saida.append(Motivo("contradiz", "código", f"{outros[0]} na fonte, {codigo} no item"))
    meus, dela = ({n for n in p.medidas_todas.numeracao if n.endswith("/0")} for p in (item, fonte))
    if meus and dela - meus and meus & dela:
        saida.append(Motivo("falta", "número", "a fonte cita dois números: "
                            + " e ".join(sorted(dela))))
    if _PLASTICOS.search(item.texto) and not _OUTRO_MATERIAL.search(item.texto) \
            and _OUTRO_MATERIAL.search(fonte.texto) and not _PLASTICOS.search(fonte.texto):
        saida.append(Motivo("falta", "material", "o item é de plástico e a fonte cita outro material"))
    if _CONJUNTO.search(fonte.texto) and not _CONJUNTO_NO_ITEM.search(item.texto):
        saida.append(Motivo("falta", "unidade", "a fonte vende um conjunto de peças diferentes"))
    if fonte.catalogo and item.cabeca in _CONEXOES:
        outras = _CONEXOES & fonte.presentes - {item.cabeca}
        if outras and not outras & item.presentes:
            saida.append(Motivo("falta", "produto", "a fonte cita também "
                                + ", ".join(sorted(outras)).lower()))
    return saida


_CONJUNTO = re.compile(r"^(?:CONJUNTO|KIT|ESTOJO) (?:DE|COM|PARA)\b")
_CONJUNTO_NO_ITEM = re.compile(r"\bCONJUNTO|\bKIT\b|\bESTOJO|\bJOGO")
_CONEXOES = frozenset({"CAP", "LUVA", "JOELHO", "TE", "CURVA"})


def _com_a_unidade(fonte: str, unidade: str) -> str:
    """"Galão 3.6 L" na unidade informa o volume que a descrição não repete."""
    if "RESMA" in normalizar(unidade) and not perfil(fonte).medidas_todas.da("folhas"):
        return f"{fonte}, resma"
    na_unidade = medidas(normalizar(unidade)).exigidas
    if not na_unidade or perfil(fonte).medidas_todas.da(na_unidade[0].dimensao) \
            or perfil(fonte).medidas_todas.soltas("") and na_unidade[0].dimensao not in (
                "volume", "massa"):
        return fonte
    return f"{fonte}, embalagem com {na_unidade[0].texto}"


def _granel(item: Perfil, fonte: Perfil, unidade_item: str, unidade_fonte: str) -> Motivo | None:
    """Item em quilo, litro ou metro contra preço de frasco, rolo ou tubo:
    sem o conteúdo escrito não há como converter."""
    minha, dela = normalizar(unidade_item), normalizar(unidade_fonte)
    for nome, dimensao in _GRANEL:
        if minha and dela and nome.search(minha) and not nome.search(dela):
            if medidas(dela).da(dimensao) or fonte.medidas_todas.da(dimensao):
                return None
            return Motivo("falta", "unidade", f"o preço é por {dela.lower()} e a fonte não diz "
                          f"quanto isso dá em {minha.lower()}")
    if _AREA.search(minha) and dela and not _AREA.search(dela):
        return Motivo("falta", "unidade", f"o item é em metro quadrado e o preço é por {dela.lower()}")
    if _EMBALAGEM.search(minha) and _PECA_SOLTA.search(dela) \
            and not _EMBALAGEM_NO_TEXTO.search(fonte.texto):
        return Motivo("falta", "unidade", f"o item pede {minha.lower()} e o preço da fonte pode "
                      "ser de uma peça só")
    return None


_AREA = re.compile(r"^(?:METROS? QUADRADOS?|M ?2)")
_EMBALAGEM = re.compile(r"^(?:PACOTE|CAIXA|RESMA|JOGO|KIT)")
_PECA_SOLTA = re.compile(r"^(?:UNIDADE|UND?|UNI|PECA|PC|FOLHAS?)\b[ .-]*(?:UN|UNIDADE)?$")
_EMBALAGEM_NO_TEXTO = re.compile(r"\bPACOTE|\bCAIXA|\bRESMA|\bCOM \d|\bEMBALAGEM|\d ?(?:UNIDADE|FOLHAS)|"
                                 r"\bCARTELA|\bCONJUNTO|\bJOGO|\bKIT|\b\d{1,3} ?X ?1\b")


# "caixa 4 x 2" é a caixa da parede, não embalagem com quatro
_CAIXA_DE_PAREDE = re.compile(r"\bCAIXA(?= ?\d ?\"? ?X ?\d)|\(CAIXA \+[^)]*\)")


_SEM = re.compile(r"\bSEM ([A-Z]{3,})")


def _negadas(item: Perfil, fonte: Perfil) -> list[Motivo]:
    """"SEM ABA" contra "COM ABA", nos dois sentidos. Fonte calada não contradiz."""
    saida = []
    for quem, outro, diz in ((item, fonte, "com"), (fonte, item, "sem")):
        for p in dict.fromkeys(_SEM.findall(quem.nome)):
            tem = _padrao(r"\bCOM (?:[A-Z]+ )?@\b", p).search(outro.texto)
            if tem and not _padrao(r"\bSEM @\b", p).search(outro.texto) \
                    and not _padrao(r"\bCOM (?:[A-Z]+ )?@\b", p).search(quem.texto):
                pede = "sem" if diz == "com" else "com"
                saida.append(Motivo("contradiz", "característica", f"a fonte é {diz} "
                                    f"{p.lower()}, o item pede {pede} {p.lower()}"))
    return saida


def _fracao(motivos: list[Motivo]) -> float:
    return sum(m.efeito == "confere" for m in motivos) / len(motivos) if motivos else 1.0


def classificar(descricao_item: str, descricao_fonte: str, *, unidade_item: str = "",
                unidade_fonte: str = "", com_motor: bool = True) -> Classificacao:
    """`com_motor=False` não repete as barreiras do motor atual: é para quem
    já passou por elas, como a referência que chegou à cesta."""
    descricao_fonte = _com_a_unidade(descricao_fonte, unidade_fonte)
    item, fonte = perfil(descricao_item), perfil(descricao_fonte)
    if not item.cabeca or not fonte.cabeca:
        return Classificacao(REVISAR, 0, (Motivo("falta", "produto", "descrição sem nome "
                                                 "de produto"),))
    nucleo, provadas = _nucleo(item, fonte)
    if nucleo.efeito == "contradiz":
        return Classificacao(REJEITADO, 0, (nucleo,))
    propria = marcas_reversas(item, fonte)
    essenciais = _palavras(item, fonte, provadas) + _opcoes(item, fonte) + _cores(item, fonte) \
        + _negadas(item, fonte)
    if propria:
        essenciais.append(Motivo("contradiz", "tipo", f"a fonte é \"{propria}\", que o item "
                                 "não pede"))
    das_medidas = _medidas(item, fonte) + _contagens(item, fonte) \
        + _especificacao(item, fonte) + _medida_da_especificacao(item, fonte)
    motivos = [nucleo, *essenciais, *das_medidas]
    if not any(m.efeito == "contradiz" for m in motivos):
        barreira = _barreiras(descricao_item, descricao_fonte, unidade_item,
                              unidade_fonte) if com_motor else None
        if barreira and barreira.efeito == "falta" and barreira.atributo in ("tipo", "produto") \
                and not any(m.efeito == "falta" for m in (nucleo, *essenciais)):
            # a regra antiga não reconheceu o nome; aqui o produto e cada
            # característica do nome já foram conferidos, palavra por palavra
            barreira = None
        if barreira and barreira.efeito == "falta" and barreira.atributo == "numeração" \
                and any(m.efeito == "confere" and m.atributo == "número" for m in das_medidas):
            # só lê o número do clipe no campo TAMANHO; aqui "CLIPE 2/0" já conferiu
            barreira = None
        for extra in (barreira, _granel(item, fonte, unidade_item, unidade_fonte),
                      _tamanho_da_especificacao(item, fonte), _cor_da_especificacao(item, fonte),
                      _material(item, fonte)):
            if extra:
                motivos.append(extra)
    comuns = sum(raiz(p) in fonte.raizes for p in item.complementares)
    pontos = round((PESO_NUCLEO if nucleo.efeito == "confere" else PESO_NUCLEO / 2)
                   + PESO_ESSENCIAL * _fracao(essenciais) + PESO_MEDIDA * _fracao(das_medidas)
                   + PESO_COMPLEMENTAR * (comuns / len(item.complementares)
                                          if item.complementares else 1))
    efeitos = {m.efeito for m in motivos}
    decisao = REJEITADO if "contradiz" in efeitos else REVISAR if "falta" in efeitos else ACEITO
    return Classificacao(decisao, 0 if decisao == REJEITADO else pontos, tuple(motivos))


def veto(descricao_item: str, descricao_fonte: str, *, unidade_item: str = "",
         unidade_fonte: str = "") -> Motivo | None:
    """
    Por que uma referência que o motor já aceitou deve sair, ou `None`.

    Só o que a fonte CONTRADIZ veta. O que ela deixa de informar não é erro
    provado: segue na cesta, no máximo com aviso. É o uso indicado ao lado do
    motor; exigir `ACEITO` ali descarta mais referência certa do que errada.
    """
    classe = classificar(descricao_item, descricao_fonte, unidade_item=unidade_item,
                         unidade_fonte=unidade_fonte, com_motor=False)
    if classe.decisao != REJEITADO:
        return None
    return next(m for m in classe.motivos if m.efeito == "contradiz")
