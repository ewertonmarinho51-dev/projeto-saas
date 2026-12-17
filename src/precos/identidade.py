"""
Identidade da transação, versão e espelhos entre portais.

O defeito (pacote de engenharia 2.0, IDV01–IDV10): `busca._mesma_compra`
identificava a observação por (compra, fornecedor, PREÇO). Dois itens
diferentes da mesma compra, com o mesmo fornecedor e o mesmo preço,
viravam uma linha; a correção do mesmo item com preço diferente virava
duas. O preço não é identidade — é o fato que se quer medir.

Três coisas separadas:

* **evidência** — o registro como o portal publicou (portal, id nativo,
  versão, hash). Todas são preservadas;
* **transação canônica** — compra de origem, item e resultado (ou, quando
  o portal não numera o resultado, o fornecedor como discriminador). Vale
  entre portais só com VÍNCULO comprovado entre os identificadores das
  compras (o `idCompra` no link de origem do PNCP é esse vínculo);
* **versão** — ordem comprovada de publicação. No corte, vale a maior
  versão até ele; cancelada não é observação; versões iguais com preços
  diferentes, sem ordem confiável, são CONFLITO — nunca o maior valor, o
  último recebido ou o primeiro portal.

Sem chave forte não se funde em massa nem se presume independência: o
possível espelho fica em conflito, sem gerar suporte adicional. Decisão
humana sobre a transação (recusa) é preservada: versão nova não a desfaz.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from .origem import ler_valor

VERSAO = "2026-12-17.identidade.1"

COMPROVADO = "comprovado"
INCERTO = "incerto"

VIGENTE = "vigente"
CANCELADO = "cancelado"

RECUSADA = "recusada_sem_reavaliacao"


def _texto(valor) -> str | None:
    if valor is None:
        return None
    texto = str(valor).strip()
    return texto or None


@dataclass(frozen=True)
class Evidencia:
    """Um registro de portal, normalizado das duas formas (plana e aninhada)."""

    portal: str
    compra: str | None
    item: str | None
    resultado: str | None
    fornecedor: str | None
    preco: Decimal | None
    versao: int | None = None
    evento: str = VIGENTE
    id_nativo: str | None = None

    @property
    def rotulo(self) -> str:
        return f"{self.portal}:{self.id_nativo or self.compra}"


def evidencia_de(registro: dict) -> Evidencia:
    """Aceita a forma plana (`numeroItem`, `resultado`) e a aninhada
    (`item.numeroItem`, `resultado.sequencialResultado`), e o id de compra
    de cada portal (`idCompra` no Compras.gov, `idCompraOrigem` no PNCP)."""
    item = registro.get("item")
    numero = (item.get("numeroItem") if isinstance(item, dict)
              else registro.get("numeroItem", registro.get("numeroItemCompra")))
    resultado = registro.get("resultado")
    if isinstance(resultado, dict):
        resultado = resultado.get("sequencialResultado")
    preco = ler_valor(registro.get("preco"))
    versao = registro.get("versao")
    return Evidencia(
        portal=str(registro.get("portal") or ""),
        compra=_texto(registro.get("idCompra", registro.get("idCompraOrigem"))),
        item=_texto(numero), resultado=_texto(resultado),
        fornecedor=_texto(registro.get("fornecedor")),
        preco=preco.valor if preco.valida else None,
        versao=int(versao) if isinstance(versao, int) and not isinstance(versao, bool) else None,
        evento=str(registro.get("evento") or VIGENTE),
        id_nativo=_texto(registro.get("id")))


def chave_da_transacao(ev: Evidencia, *, discriminar_por_fornecedor: bool = False
                       ) -> tuple | None:
    """(compra, item, resultado) — ou, sem número de resultado e com o
    discriminador permitido, (compra, item, fornecedor). `None` = sem chave
    forte. Preço, horário de chegada e hash nunca entram."""
    if not (ev.compra and ev.item):
        return None
    if ev.resultado:
        return ("resultado", ev.compra, ev.item, ev.resultado)
    if discriminar_por_fornecedor and ev.fornecedor:
        return ("fornecedor", ev.compra, ev.item, ev.fornecedor)
    return None


@dataclass
class Observacao:
    chave: tuple
    evidencias: list[Evidencia]
    vigente: Evidencia | None          # a versão válida no corte
    conflito: str = ""
    recusada: bool = False

    @property
    def ativa(self) -> bool:
        return self.vigente is not None and not self.conflito and not self.recusada


@dataclass
class Consolidacao:
    observacoes: list[Observacao] = field(default_factory=list)
    evidencias: int = 0
    conflitos: list[str] = field(default_factory=list)
    sem_chave: list[Evidencia] = field(default_factory=list)

    @property
    def ativas(self) -> list[Observacao]:
        return [o for o in self.observacoes if o.ativa]

    @property
    def conflito(self) -> bool:
        return bool(self.conflitos)


def _vigente_no_corte(evs: list[Evidencia], corte: int | None
                      ) -> tuple[Evidencia | None, str]:
    """A versão que vale no corte e o conflito, se houver. A ordem de
    chegada é ignorada: só a versão comprovada ordena."""
    validas = [e for e in evs if corte is None or e.versao is None or e.versao <= corte]
    if not validas:
        return None, ""
    com_versao = [e for e in validas if e.versao is not None]
    if com_versao and len(com_versao) != len(validas):
        return None, "versões sem ordem comprovada misturadas com versionadas"
    if com_versao:
        maior = max(e.versao for e in com_versao)
        topo = [e for e in com_versao if e.versao == maior]
    else:
        topo = validas
    if any(e.evento == CANCELADO for e in topo):
        return None, ""                           # cancelada não é observação
    precos = {e.preco for e in topo}
    if len(precos) > 1:
        return None, ("mesma transação e mesma versão com preços diferentes "
                      "sem ordem confiável — conflito, sem escolher um portal")
    return topo[0], ""


def consolidar(registros: list[dict] | list[Evidencia], *,
               vinculo: str = COMPROVADO, corte: int | None = None,
               recusas: frozenset = frozenset()) -> Consolidacao:
    """
    Agrupa evidências em observações. `vinculo` diz se a correspondência
    entre os ids de compra dos portais está comprovada; sem ela, portais
    diferentes não se fundem, e o possível espelho fica em conflito.
    `recusas`: chaves de transação recusadas por pessoa.
    """
    evs = [r if isinstance(r, Evidencia) else evidencia_de(r) for r in registros]
    saida = Consolidacao(evidencias=len(evs))
    grupos: dict[tuple, list[Evidencia]] = {}
    for ev in evs:
        # sem vínculo comprovado, o fornecedor não substitui o nº do resultado:
        # a publicação sem resultado vira possível espelho (conflito)
        chave = chave_da_transacao(ev, discriminar_por_fornecedor=vinculo == COMPROVADO)
        if chave is None:
            saida.sem_chave.append(ev)
            continue
        if vinculo != COMPROVADO:
            chave = (ev.portal, *chave)          # sem vínculo, não cruza portal
        grupos.setdefault(chave, []).append(ev)
    for chave, membros in grupos.items():
        vigente, conflito = _vigente_no_corte(membros, corte)
        obs = Observacao(chave, membros, vigente, conflito,
                         recusada=chave in recusas or chave[-4:] in recusas)
        if conflito:
            saida.conflitos.append(conflito)
        saida.observacoes.append(obs)
    # Sem chave forte: não funde e não presume independência. Se há outra
    # evidência da mesma compra com o mesmo fornecedor, é possível espelho
    # — conflito, nenhuma observação nova.
    for ev in saida.sem_chave:
        irmas = [o for o in saida.observacoes
                 if any(e.compra == ev.compra and e.fornecedor == ev.fornecedor
                        and e.portal != ev.portal for e in o.evidencias)]
        if irmas or vinculo != COMPROVADO:
            motivo = ("registro sem item ou resultado identificável e possível "
                      f"espelho de outra publicação da compra {ev.compra} — "
                      "conflito registrado, sem suporte adicional")
            saida.conflitos.append(motivo)
            for o in irmas:
                o.evidencias.append(ev)
            continue
        # isolada e sem chave: fica fora da contagem até haver prova
        saida.conflitos.append(
            f"registro de {ev.portal} sem chave de transação — não conta como "
            "observação independente")
    return saida
