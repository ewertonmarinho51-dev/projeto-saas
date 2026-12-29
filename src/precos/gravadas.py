"""
Referências já gravadas no item voltam a concorrer na nova busca (28/12/2026).

Medido em produção na nova busca dos 383 itens: cinco itens perderam o preço
sem que nenhum dado tivesse mudado — as 5.845 referências do PNCP gravadas
continuavam vigentes e com o mesmo valor no índice. A cesta era montada só
com o que AQUELA busca devolveu; a tomada "apenas módulo" fechou a primeira
fase com 3 comparáveis, a fase das variantes (que antes trazia as outras 22)
não rodou, e as referências boas saíram da cesta por não terem sido vistas.

Aqui nada é reaproveitado como estava: cada referência é refeita a partir da
FONTE e passa de novo por unidade, comparabilidade, barreira por atributo,
triagem e CV, com as regras de hoje.

* **PNCP** — relida no índice pela chave. A que deixou de ser vigente (ou não
  se confere mais) não volta;
* **Compras.gov (preços praticados)** — refeita do registro bruto guardado, e
  só se a chave e o valor saírem iguais aos gravados;
* fora da janela de datas ou da UF da consulta, não volta;
* fonte que não foi consultada nesta busca não volta;
* cotação direta e decisão de pessoa não passam por aqui.
"""

from __future__ import annotations

from collections.abc import Callable

from .fontes import Consulta
from .modelo import Referencia


def _na_consulta(ref: Referencia, consulta: Consulta) -> bool:
    if consulta.uf and str(ref.uf or "").upper() != str(consulta.uf).upper():
        return False
    data = ref.data_compra or ref.data_resultado
    if data is None:
        return False
    return ((consulta.data_inicial is None or data >= consulta.data_inicial)
            and (consulta.data_final is None or data <= consulta.data_final))


def _do_indice(ids: list[str], ler_indice: Callable[[list[str]], list[dict]]
               ) -> list[Referencia]:
    from .pncp_indice import referencia_da_linha

    return [ref for linha in ler_indice(ids)
            if linha.get("vigente") is not False
            and (ref := referencia_da_linha(linha)) is not None]


def _do_compras_gov(linhas: list[dict]) -> list[Referencia]:
    from .cesta import _decimal
    from .compras_gov import _referencia_de_preco_praticado

    refeitas = []
    for linha in linhas:
        bruto = linha.get("bruto")
        if not isinstance(bruto, dict) or not bruto:
            continue
        ref = _referencia_de_preco_praticado(dict(bruto))
        if (ref.id_externo == str(linha.get("id_externo") or "")
                and ref.valor_unitario_original is not None
                and ref.valor_unitario_original
                == _decimal(linha.get("valor_unitario_original"))):
            refeitas.append(ref)
    return refeitas


def reler(linhas: list[dict], consulta: Consulta, fontes: set[str],
          ler_indice: Callable[[list[str]], list[dict]],
          ocorrencias: list[str]) -> list[Referencia]:
    """
    As referências gravadas do item, refeitas da fonte. Falha de leitura não
    derruba a busca: fica registrada, e a cesta sai só com o que a busca trouxe.
    """
    from .compras_gov import FONTE_PRECOS
    from .pncp import FONTE_PNCP

    por_fonte: dict[str, list[dict]] = {}
    for linha in linhas:
        fid = str(linha.get("fonte_id") or "")
        if fid in fontes and linha.get("id_externo"):
            por_fonte.setdefault(fid, []).append(linha)
    refeitas = _do_compras_gov(por_fonte.get(FONTE_PRECOS.id, []))
    ids = [str(l["id_externo"]) for l in por_fonte.get(FONTE_PNCP.id, [])]
    if ids:
        try:
            refeitas += _do_indice(ids, ler_indice)
        except Exception as erro:  # noqa: BLE001 — a busca segue sem elas
            ocorrencias.append(
                "PNCP: as referências já gravadas deste item não puderam ser "
                f"relidas agora ({type(erro).__name__})")
    return [ref for ref in refeitas if _na_consulta(ref, consulta)]
