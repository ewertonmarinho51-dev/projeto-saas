"""
Serviço ÚNICO de busca de preços — Banco de Preços (manual) e Pesquisa
Automática usam exatamente este caminho.

    fontes oficiais → coleta → procedência → deduplicação → normalização de
    unidade → comparabilidade (score explicável)

Saem daqui candidatos ranqueados e as contagens que a tela e o relatório
precisam distinguir: o que a fonte devolveu (brutas), o que sobrou depois
de tirar o mesmo registro visto duas vezes (únicas), o que é comparável o
bastante para entrar numa cesta (elegíveis). Cesta, método e estimativa
NÃO moram aqui — moram em `estatistica` e `cesta`, iguais para as duas
modalidades.

Nada aqui chama IA nem grava em banco. Os termos da camada semântica,
quando existem, chegam prontos de quem chama.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from . import identidade, matching, unidades
from . import fontes as fontes_mod
from .fontes import Desfecho, FontePesquisaPreco
from .modelo import (NATUREZAS_COMPARAVEIS, Referencia,
                     conferir_procedencia, deduplicar)


@dataclass
class Coleta:
    """O que a busca encontrou para UM item, antes de qualquer cesta."""

    referencias: list[tuple[Referencia, matching.Comparabilidade]] = field(
        default_factory=list)
    ocorrencias: list[str] = field(default_factory=list)
    desfechos: dict[str, str] = field(default_factory=dict)
    de_preco: frozenset = frozenset()
    brutas: int = 0
    unicas: int = 0
    erro: str = ""
    duracao_s: float = 0.0
    # segundos de CADA fonte nesta coleta (14/12/2026): o lote levava
    # ~19 s por item e a trilha só tinha o total — sem isto não há como
    # saber qual portal segura a fila
    tempos_s: dict[str, float] = field(default_factory=dict)
    # fontes cortadas pelo tempo do lote: voltam na rodada de recuperação
    adiadas: set[str] = field(default_factory=set)
    codigo_confirmado: bool = False
    # chaves que vieram do que o item já tinha gravado (`gravadas`), e não
    # desta busca: contam na cesta, não na decisão de ampliar a busca
    reaproveitadas: frozenset[str] = frozenset()
    _ocorrencias_da_fusao: list[str] = field(default_factory=list, repr=False)

    @property
    def duplicadas(self) -> int:
        return self.brutas - self.unicas

    def elegiveis(self, piso: Decimal) -> int:
        """Quantas a cesta automática aceitaria (ver `pre_selecao`)."""
        return len(self.pre_selecao(piso))

    def elegiveis_da_busca(self, piso: Decimal) -> int:
        """Só o que ESTA busca achou, sem as referências já gravadas."""
        return len(self.pre_selecao(piso) - self.reaproveitadas)

    def valores_elegiveis(self, piso: Decimal) -> list[Decimal]:
        chaves = self.pre_selecao(piso)
        return sorted(ref.valor_unitario_normalizado for ref, _ in self.referencias
                      if ref.chave_dedupe in chaves)

    def pre_selecao(self, piso: Decimal) -> set[str]:
        """
        As chaves que `estatistica.selecionar_cesta` poria na cesta: preço
        normalizado, natureza de preço (não estimativa de outro órgão) e
        comparabilidade ≥ piso. A consulta manual parte da MESMA regra da
        automática; o servidor ajusta a partir daí.
        """
        from .equivalencia import elegivel_automatica

        return {ref.chave_dedupe for ref, comp in self.referencias
                if ref.valor_unitario_normalizado is not None
                and ref.natureza_valor in NATUREZAS_COMPARAVEIS
                and comp.score >= piso
                and elegivel_automatica(getattr(comp, "classe_equivalencia", ""))}

    def por_equivalencia(self) -> dict[str, int]:
        """Candidatos por classe — distingue ganho de cobertura (mais
        equivalentes comprovados) de simples aumento de candidatos."""
        contagem: dict[str, int] = {}
        for _, comp in self.referencias:
            chave = getattr(comp, "classe_equivalencia", "") or "sem_atributos"
            contagem[chave] = contagem.get(chave, 0) + 1
        return contagem


def _transacao(ref: Referencia) -> tuple[str | None, str | None, str | None]:
    """
    (compra de origem, item, fornecedor) da referência — a identidade da
    TRANSAÇÃO, sem o preço (`identidade`, pacote 2.0). O PNCP publica a
    compra do Compras.gov com outro id; o `idCompra` vem no link do sistema
    de origem (`pncp._id_compra_de_origem`) e o número do item vem
    aninhado (`bruto.item.numeroItem`).
    """
    bruto = ref.bruto or {}
    if ref.fonte.id == "pncp":
        compra = bruto.get("idCompraOrigem")
        item = (bruto.get("item") or {}).get("numeroItem") \
            if isinstance(bruto.get("item"), dict) else bruto.get("numeroItem")
    else:
        compra = bruto.get("idCompra")
        item = bruto.get("numeroItemCompra", bruto.get("numeroItem"))
    def txt(v):
        return None if v in (None, "") else str(v).strip() or None
    return txt(compra), txt(item), txt(ref.ni_fornecedor)


def _marcar_conflito(ref: Referencia, motivo: str) -> None:
    ref.identidade = {"versao": identidade.VERSAO, "conflito": motivo}
    ref.com_motivo(f"[identidade — revisão] {motivo}")


def fundir_entre_portais(referencias: list[Referencia],
                         ocorrencias: list[str]) -> list[Referencia]:
    """
    A mesma TRANSAÇÃO vista no Compras.gov E no PNCP conta uma vez (IDX-02),
    e a identidade não usa o preço (pacote 2.0, IDV01–IDV10):

    * compra, item e fornecedor iguais com o mesmo preço — uma observação:
      fica a primeira e a outra vira evidência no motivo;
    * mesma transação com preços diferentes e sem ordem confiável de versão
      — CONFLITO: as duas vão à revisão, sem escolher portal nem valor;
    * itens diferentes da mesma compra são observações distintas, mesmo com
      fornecedor e preço iguais;
    * sem o número do item de um dos lados (possível espelho): mesmo preço
      conta uma vez, com o aviso de diligência; preço diferente é conflito.
    """
    saida: list[Referencia] = []
    fundidas = conflitos = 0
    fortes: dict[tuple, Referencia] = {}
    fracas: dict[tuple, list[Referencia]] = {}
    for ref in referencias:
        compra, item, fornecedor = _transacao(ref)
        if not (compra and fornecedor):
            saida.append(ref)
            continue
        if item:
            chave = (compra, item, fornecedor)
            outra = fortes.get(chave)
            if outra is not None and outra.fonte.id != ref.fonte.id:
                if outra.valor_unitario_original == ref.valor_unitario_original:
                    outra.com_motivo(
                        f"mesma compra também publicada em {ref.fonte.nome} "
                        f"({ref.referencia_externa or ref.id_externo})")
                    fundidas += 1
                    continue
                motivo = (f"a mesma transação (compra {compra}, item {item}) "
                          f"tem preços diferentes em {outra.fonte.nome} e "
                          f"{ref.fonte.nome}, sem ordem confiável de versão")
                for r in (outra, ref):
                    _marcar_conflito(r, motivo)
                conflitos += 1
                saida.append(ref)
                continue
            fortes.setdefault(chave, ref)
        irmas = [r for r in fracas.get((compra, fornecedor), [])
                 if r.fonte.id != ref.fonte.id
                 and not (item and _transacao(r)[1])]   # dois itens: distintos
        espelho = next((r for r in irmas if r.valor_unitario_original
                        == ref.valor_unitario_original), None)
        if espelho is not None:
            espelho.com_motivo(
                f"mesma compra também publicada em {ref.fonte.nome} "
                f"({ref.referencia_externa or ref.id_externo}) — possível "
                "espelho sem número de item para confirmar; contada uma vez")
            fundidas += 1
            continue
        if irmas:
            motivo = (f"possível espelho da compra {compra} em outro portal "
                      "com preço diferente e sem item identificável — "
                      "conflito, sem suporte adicional")
            for r in (*irmas, ref):
                _marcar_conflito(r, motivo)
            conflitos += 1
        fracas.setdefault((compra, fornecedor), []).append(ref)
        saida.append(ref)
    if fundidas:
        ocorrencias.append(
            f"{fundidas} referência(s) era(m) a mesma compra em dois portais "
            "— contada(s) uma vez")
    if conflitos:
        ocorrencias.append(
            f"{conflitos} transação(ões) com preços divergentes entre portais "
            "— em revisão, sem escolher um dos valores")
    return saida


def _decimal(valor) -> Decimal | None:
    if valor in (None, ""):
        return None
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _ranquear(coletadas: list[Referencia], item: dict, filtros: dict,
              coleta: Coleta, pdms_inferidos: set[str]
              ) -> list[tuple[Referencia, matching.Comparabilidade]]:
    """
    Procedência → deduplicação (inclusive entre portais) → unidade →
    comparabilidade. Atualiza `brutas`/`unicas` da coleta; as ocorrências
    da fusão entre portais são registradas por quem chama.
    """
    from .execucao import codigo_de_catalogo

    coleta.brutas = len(coletadas)
    ocorrencias: list[str] = []
    unicas = conferir_procedencia(
        fundir_entre_portais(deduplicar(coletadas), ocorrencias))
    coleta.unicas = len(unicas)
    coleta._ocorrencias_da_fusao = ocorrencias

    unidade = str(item.get("unidade") or "")
    conteudo = unidades.conteudo_declarado(item.get("descricao"))
    normalizadas = [unidades.normalizar(
        r, unidade, conteudo,
        descricao_do_processo=str(item.get("descricao") or ""),
        politica_apresentacao=item.get("politica_apresentacao"),
        prova_textual_homologada=bool(item.get("prova_textual_homologada")))
        for r in unicas]

    data_base = filtros.get("data_base")
    if isinstance(data_base, str):
        data_base = date.fromisoformat(data_base[:10])

    # O código do item só serve de prova de identidade quando é MESMO de
    # catálogo: tipo declarado, ou a própria fonte confirmou que ele traz
    # preços. Código interno do município (6 dígitos na planilha real de
    # 210 itens) zerava a identidade de TODAS as referências — medido em
    # 15/10/2026: 0 de 10 itens concluídos.
    codigo = codigo_de_catalogo(item)
    if codigo and not (item.get("tipo_catalogo") or coleta.codigo_confirmado):
        codigo = None

    return matching.ordenar_por_comparabilidade(
        normalizadas,
        descricao=str(item.get("descricao") or ""),
        codigo_catalogo=codigo,
        quantidade=_decimal(item.get("quantidade")),
        uf=filtros.get("uf") or None,
        data_base=data_base,
        pdms_item=frozenset(pdms_inferidos),
        unidade=unidade or None,
    )


def coletar(item: dict, fontes: list[FontePesquisaPreco], *,
            filtros: dict | None = None,
            termos: tuple[str, ...] = (),
            politica=None, gravadas=None) -> Coleta:
    """
    Coleta, depura e ranqueia as referências de um item.

    **Falha de fonte não derruba a busca** (§37): cada adapter roda no
    seu `try`. Se TODAS as fontes de preço falharem, `erro` diz que é
    falha técnica — não "o mercado não tem o item".

    **Toda fonte configurada é consultada**, sempre. Amostra farta num
    portal não autoriza deixar de olhar os outros: a pesquisa que para no
    primeiro que "basta" vira pesquisa de um portal só, e a cesta perde a
    diversidade de fontes que a Administração precisa demonstrar.

    `politica` (`estatistica.PoliticaAmostraAutomatica`, só na cotação
    automática) reduz QUANTO se pede a cada fonte (`limite_por_fonte`,
    `limite_por_grupo`) — nunca QUAIS fontes são consultadas.

    `gravadas`: `(consulta, fontes, ocorrencias) -> referências` que o item já
    tinha, relidas da fonte (`gravadas.reler`). Entram depois das desta busca
    e são ranqueadas junto; a mesma referência conta uma vez.
    """
    from .execucao import consulta_do_item

    filtros = dict(filtros or {})
    if politica is not None:
        filtros.setdefault("limite", politica.limite_por_fonte)
        filtros.setdefault("limite_grupo", politica.limite_por_grupo)
    inicio = time.monotonic()
    coleta = Coleta()
    consulta = consulta_do_item(item, filtros, termos)

    coletadas: list[Referencia] = []
    pdms_inferidos: set[str] = set()
    de_preco: set[str] = set()
    for fonte in fontes:
        fid = getattr(getattr(fonte, "fonte", None), "id", "") or repr(fonte)
        nome = getattr(getattr(fonte, "fonte", None), "nome", "fonte")
        if fontes_mod.fornece_preco(fonte):
            de_preco.add(fid)
        comeco = time.monotonic()
        try:
            busca = fonte.pesquisar(consulta)
        except Exception as exc:  # noqa: BLE001 — adapter nenhum derruba a busca
            coleta.tempos_s[fid] = round(time.monotonic() - comeco, 3)
            coleta.desfechos[fid] = Desfecho.FALHA.value
            coleta.ocorrencias.append(
                f"{nome}: indisponível no momento ({type(exc).__name__})")
            continue
        coleta.tempos_s[fid] = round(time.monotonic() - comeco, 3)
        coleta.desfechos[fid] = busca.desfecho.value
        if getattr(busca, "adiada", False):
            coleta.adiadas.add(fid)
        coletadas.extend(busca.referencias)
        pdms_inferidos.update(getattr(busca, "pdms_inferidos", None) or ())
        coleta.codigo_confirmado |= bool(
            getattr(busca, "codigo_confirmado", False))
        coleta.ocorrencias.extend(busca.ocorrencias)
    coleta.de_preco = frozenset(de_preco)

    falharam = [fid for fid in de_preco
                if coleta.desfechos.get(fid) == Desfecho.FALHA.value]
    if de_preco and len(falharam) == len(de_preco):
        coleta.erro = (
            "as fontes de preço não responderam "
            f"({', '.join(sorted(falharam))}) — isto é falha técnica, não "
            "ausência de preço no mercado; o item volta para a fila")
    elif not de_preco:
        coleta.erro = ("nenhuma fonte capaz de fornecer preço foi "
                       "configurada para esta pesquisa")
    if coleta.erro:
        coleta.duracao_s = time.monotonic() - inicio
        return coleta

    # Procedência ANTES de tudo; depois o mesmo registro visto em dois
    # caminhos (ou duas fontes) vira um só (§55, "não somar espelhados").
    if gravadas is not None:
        vistas = {ref.chave_dedupe for ref in coletadas}
        extras = [ref for ref in gravadas(consulta, set(coleta.desfechos),
                                          coleta.ocorrencias)
                  if ref.chave_dedupe not in vistas]
        coleta.reaproveitadas = frozenset(ref.chave_dedupe for ref in extras)
        coletadas.extend(extras)
    coleta.referencias = _ranquear(coletadas, item, filtros, coleta,
                                   pdms_inferidos)
    coleta.ocorrencias.extend(coleta._ocorrencias_da_fusao)
    coleta.duracao_s = time.monotonic() - inicio
    return coleta
