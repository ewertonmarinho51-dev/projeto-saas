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

from dataclasses import dataclass
from decimal import Decimal

from . import dicionario
from .normalizacao import FORMATOS, Medida, raiz
from .nucleo import (COMPILADOS, CORES, PECAS, VARIAS_CORES, Perfil, marcas_reversas,
                     perfil, vale_para)

ACEITO, REVISAR, REJEITADO = "aceito", "revisar", "rejeitado"
PESO_NUCLEO, PESO_ESSENCIAL, PESO_MEDIDA, PESO_COMPLEMENTAR = 40, 30, 20, 10
FOLGA = Decimal("0.015")        # 162 × 229 e 160 × 230 são o mesmo envelope
_FOLGA_DE = {"comprimento": FOLGA, "polegada": Decimal(0)}
# medida que a fonte costuma omitir sem que mude o produto
_SO_CONTRADIZ = frozenset({"tensao", "resistencia", "curto", "potencia"})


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
def _nucleo(item: Perfil, fonte: Perfil) -> tuple[Motivo, frozenset[str]]:
    """O motivo e as palavras do item já provadas por equivalência."""
    if fonte.servico and not item.servico:
        return Motivo("contradiz", "natureza", "a fonte contrata serviço ou "
                      "instalação, não o produto"), frozenset()
    comuns = [c for c in item.conceitos if c in fonte.conceitos]
    for id_ in comuns:
        conceito = dicionario.por_id(id_)
        abre = set(fonte.inicio[:3]) & conceito.cabecas or fonte.cabeca in conceito.cabecas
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
    return Motivo("contradiz", "produto", f"a fonte vende \"{fonte.nome.lower()[:40]}\", "
                  f"não {item.cabeca.lower()}"), frozenset()


# ---------------------------------------------------------------------------
# Características
# ---------------------------------------------------------------------------
def _palavras(item: Perfil, fonte: Perfil, provadas: frozenset[str]) -> list[Motivo]:
    saida = []
    contexto = item.presentes
    for palavra in item.essenciais:
        if palavra in provadas or any(palavra in f for f in _exclusivas(item)):
            continue
        r = raiz(palavra)
        if r in fonte.raizes or (len(r) >= 6 and r in fonte.texto):
            negada = f"SEM {palavra}" in fonte.texto or f"NAO {palavra}" in fonte.texto
            if negada and f"SEM {palavra}" not in item.texto:
                saida.append(Motivo("contradiz", "característica",
                                    f"a fonte diz que não tem \"{palavra.lower()}\""))
            else:
                saida.append(Motivo("confere", "característica", palavra.lower()))
            continue
        outra = dicionario.atende(palavra, fonte.presentes, contexto)
        if outra:
            saida.append(Motivo("confere", "característica",
                                f"{palavra.lower()} (a fonte escreve \"{outra.lower()}\")"))
        else:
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
            # tubo soldável até 32 mm só existe na linha de água fria
            pequeno = grupo == "aplicação" and minhas == {"água fria"} and any(
                m.valor <= 32 for m in item.medidas.da("comprimento"))
            if pequeno or grupo == "ponta":
                continue
            saida.append(Motivo("falta", grupo, f"a fonte não informa {grupo} ({pedido})"))
        elif minhas & dela and (grupo != "fixação" or minhas == dela):
            saida.append(Motivo("confere", grupo, " e ".join(sorted(minhas & dela))))
        else:
            saida.append(Motivo("contradiz", grupo,
                                f"{grupo}: {dito} na fonte, {pedido} no item"))
    return saida


def _cores(item: Perfil, fonte: Perfil) -> list[Motivo]:
    saida = []
    for cor in item.cores:
        if any(r.startswith(cor) for r in fonte.raizes) or (
                cor == "AMAREL" and "OURO" in fonte.presentes):
            saida.append(Motivo("confere", "cor", cor.lower()))
        elif any(CORES[p] != cor for p in fonte.presentes if p in CORES) \
                and not VARIAS_CORES.search(fonte.texto):
            saida.append(Motivo("contradiz", "cor", "a cor da fonte é outra"))
        else:
            saida.append(Motivo("falta", "cor", "a fonte não informa a cor pedida"))
    return saida


def _contagens(item: Perfil, fonte: Perfil) -> list[Motivo]:
    saida = []
    for o_que, minhas in item.contagens.items():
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
_ESCALAS = tuple(Decimal(10) ** e for e in range(0, 7))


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
    valor = pedida.valor.normalize()
    return any(s and valor in ((s * e).normalize(), (s / e).normalize())
               for s in soltas for e in _ESCALAS[:4])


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
        batem = [m for m in pedidas if _bate(m, tem, dela.sem_unidade)]
        faltando = [m.texto.lower() for m in pedidas if m not in batem]
        if not faltando:
            saida.append(Motivo("confere", dimensao, ", ".join(m.texto.lower() for m in pedidas)))
        elif tem and len({m.valor for m in tem}) >= len(pedidas) or (tem and not batem):
            saida.append(Motivo("contradiz", dimensao,
                                f"{dimensao} {', '.join(sorted({m.texto.lower() or str(m.valor) for m in tem}))[:60]} "
                                f"na fonte, {', '.join(faltando)} no item"))
        elif dimensao not in _SO_CONTRADIZ:
            saida.append(Motivo("falta", dimensao, f"a fonte não informa {', '.join(faltando)}"))
    if minhas.opcoes:
        dims = {m.dimensao for m in minhas.opcoes}
        tem = [m for d in dims for m in dela.da(d)]
        texto = " ou ".join(m.texto.lower() for m in minhas.opcoes)
        if any(_bate(m, tem, dela.sem_unidade) for m in minhas.opcoes):
            saida.append(Motivo("confere", "medida", texto))
        else:
            saida.append(Motivo("contradiz" if tem else "falta", "medida",
                                f"a fonte não traz {texto}"))
    if minhas.sem_unidade:
        valores = [m.valor for m in em_mm + dela.da("polegada")] + list(dela.sem_unidade) \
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
    if minhas.formato:
        lados = [m.valor for m in em_mm] + list(dela.sem_unidade)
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
                                                           for s in dela.sem_unidade}):
            saida.append(Motivo("confere", "número", f"nº {texto}"))
        else:
            saida.append(Motivo("contradiz" if dela.numeracao else "falta", "número",
                                f"nº {'/'.join(dela.numeracao) or 'não informado'} na fonte, "
                                f"nº {texto} no item"))
    for codigo in minhas.codigos:
        if codigo in dela.codigos or codigo in fonte.texto.replace(" ", ""):
            saida.append(Motivo("confere", "código", codigo))
        else:
            prefixo = codigo.rstrip("0123456789")
            outro = [c for c in dela.codigos if c.rstrip("0123456789") == prefixo]
            saida.append(Motivo("contradiz" if outro else "falta", "código",
                                f"{outro[0] if outro else 'nada'} na fonte, {codigo} no item"))
    return saida


def _mesma_grandeza(a: Decimal, b: Decimal) -> bool:
    return any(abs(a * e - b) <= b * FOLGA or abs(a - b * e) <= a * FOLGA
               for e in _ESCALAS[:4])


# ---------------------------------------------------------------------------
# Decisão
# ---------------------------------------------------------------------------
def _barreiras(item: str, fonte: str, unidade_item: str, unidade_fonte: str) -> Motivo | None:
    """O que o motor atual já contradiz continua fora."""
    from .. import atributos, equivalencia

    achado = atributos.conflito(item, fonte, unidade_item=unidade_item,
                                unidade_fonte=unidade_fonte)
    if achado is not None and achado.tipo == atributos.CONTRADIZ:
        return Motivo("contradiz", achado.atributo, achado.motivo)
    classe = equivalencia.classificar(item, fonte, unidade_item=unidade_item or "",
                                      unidade_fonte=unidade_fonte or "")
    if classe is not None and classe.classe == equivalencia.INCOMPATIVEL:
        return Motivo("contradiz", "especificação", "; ".join(classe.divergem))
    if achado is not None:
        return Motivo("falta", achado.atributo, achado.motivo)
    return None


def _fracao(motivos: list[Motivo]) -> float:
    return sum(m.efeito == "confere" for m in motivos) / len(motivos) if motivos else 1.0


def classificar(descricao_item: str, descricao_fonte: str, *, unidade_item: str = "",
                unidade_fonte: str = "") -> Classificacao:
    item, fonte = perfil(descricao_item), perfil(descricao_fonte)
    if not item.cabeca or not fonte.cabeca:
        return Classificacao(REVISAR, 0, (Motivo("falta", "produto", "descrição sem nome "
                                                 "de produto"),))
    nucleo, provadas = _nucleo(item, fonte)
    if nucleo.efeito == "contradiz":
        return Classificacao(REJEITADO, 0, (nucleo,))
    propria = marcas_reversas(item, fonte)
    essenciais = _palavras(item, fonte, provadas) + _opcoes(item, fonte) + _cores(item, fonte)
    if propria:
        essenciais.append(Motivo("contradiz", "tipo", f"a fonte é \"{propria}\", que o item "
                                 "não pede"))
    medidas = _medidas(item, fonte) + _contagens(item, fonte)
    motivos = [nucleo, *essenciais, *medidas]
    if not any(m.efeito == "contradiz" for m in motivos):
        barreira = _barreiras(descricao_item, descricao_fonte, unidade_item, unidade_fonte)
        if barreira:
            motivos.append(barreira)
    comuns = sum(raiz(p) in fonte.raizes for p in item.complementares)
    pontos = round((PESO_NUCLEO if nucleo.efeito == "confere" else PESO_NUCLEO / 2)
                   + PESO_ESSENCIAL * _fracao(essenciais) + PESO_MEDIDA * _fracao(medidas)
                   + PESO_COMPLEMENTAR * (comuns / len(item.complementares)
                                          if item.complementares else 1))
    efeitos = {m.efeito for m in motivos}
    decisao = REJEITADO if "contradiz" in efeitos else REVISAR if "falta" in efeitos else ACEITO
    return Classificacao(decisao, 0 if decisao == REJEITADO else pontos, tuple(motivos))
