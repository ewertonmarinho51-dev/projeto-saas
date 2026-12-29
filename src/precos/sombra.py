"""
Adaptador do motor V2 (pacote de engenharia 2.0, A4 + A5).

ordenar_oficial usa o seletor V2 no fluxo automático. O diagnóstico histórico
continua disponível para testes, sobre CÓPIAS profundas, e devolve só um
diagnóstico. Não muda status, cesta, preço estimado, relatório, Jev nem
nenhum efeito oficial — a prova disso está nos testes do módulo.

Como o diagnóstico histórico funciona:

* forma E (todas as elegíveis com preço na unidade do item), ordena por
  critério TÉCNICO fixado antes do preço (prova documental da origem,
  comparabilidade com o item, escala de quantidade, atualidade, chave canônica) e escolhe B com
  `selecao.selecionar`, que não recebe preço;
* conta as escolhas humanas como fixadas (nunca saem; teto de 5 desconta
  as vagas ocupadas);
* decide as INCLUSÕES NOVAS pela barreira exata de CV < 25% da cesta que
  resultaria; reprovada, a proposta fica retida para análise — nunca
  procura subconjunto "verde";
* compara B com a série elegível inteira (CV_E, centros, composição) só
  como sinal; o segundo corte não é obrigação global;
* confiança numérica: indisponível, com o motivo (sem validação externa
  por cesta).

Estratos: a fonte (portal) de cada referência, com a composição de E como
peso — limitação declarada no diagnóstico (não há composição externa
fixada no protocolo). Comprador sem prova vai para UM grupo comum, nunca
para grupos artificiais independentes.
"""

from __future__ import annotations

import copy
import math
from datetime import date
from decimal import Decimal
from statistics import median

from . import selecao
from .estatistica import cv_abaixo_do_limite

VERSAO = "2026-12-26.sombra.2"
SEM_COMPRADOR = "sem_prova_de_comprador"


def chave_canonica(referencia) -> str:
    """Fonte + id nativo. Nunca valor, hash da linha, posição de chegada
    ou UUID da execução."""
    return f"{referencia.fonte.id}:{referencia.id_externo}"


def _comprador(referencia) -> str:
    bruto = referencia.bruto or {}
    for chave in ("orgao_cnpj", "orgaoCnpj", "cnpjOrgao", "codigoUasg", "uasg",
                  "idUnidadeOrgao"):
        valor = bruto.get(chave)
        if valor not in (None, ""):
            return str(valor)
    orgao = bruto.get("orgaoEntidade")
    if isinstance(orgao, dict) and orgao.get("cnpj"):
        return str(orgao["cnpj"])
    return SEM_COMPRADOR


def _chave_tecnica(referencia, quantidade_item: Decimal | None, percentual: int = 0):
    """Ordem fixada antes do preço: prova documental, comparabilidade com o
    item (em pontos inteiros — diferença menor que isso não é diferença),
    escala, atualidade e a chave canônica.

    Auditoria de 26/12/2026: sem a comparabilidade, toda elegível acima do
    piso valia igual e a escala de quantidade decidia — envelope 229x324
    entrou no lugar do 114x229 pedido, e livro de 200 folhas no de 100."""
    origem = (referencia.origem_valor or {}).get("desfecho")
    prova = 0 if origem in (None, "admissivel") else 1
    escala = Decimal(10 ** 9)
    q = referencia.quantidade_original
    if quantidade_item and q and q > 0 and quantidade_item > 0:
        escala = Decimal(str(abs(math.log(float(q) / float(quantidade_item)))))
    dia = referencia.data_compra or date.min
    return (prova, -percentual, escala, -dia.toordinal(), chave_canonica(referencia))


def _cv(valores: list[Decimal]) -> Decimal | None:
    if len(valores) < 2:
        return None
    media = sum(valores) / len(valores)
    if media <= 0:
        return None
    var = sum((v - media) ** 2 for v in valores) / (len(valores) - 1)
    return (var.sqrt() / media).quantize(Decimal("0.0001"))


def _resumo(valores: list[Decimal]) -> dict:
    if not valores:
        return {"n": 0}
    ordenados = sorted(valores)
    med = median(ordenados)
    desvios = sorted(abs(v - med) for v in ordenados)
    mad = median(desvios)
    return {"n": len(valores), "media": str((sum(valores) / len(valores)).quantize(Decimal("0.01"))),
            "mediana": str(med), "minimo": str(ordenados[0]), "maximo": str(ordenados[-1]),
            "cv": None if _cv(valores) is None else str(_cv(valores)),
            "cv_abaixo_de_25": cv_abaixo_do_limite(valores),
            "mad": str(mad), "mad_zero": mad == 0}


def motivo_de_inelegibilidade(referencia, comparabilidade=None, texto_item: str = ""
                              ) -> str | None:
    """As barreiras TÉCNICAS do fluxo oficial, nenhuma delas por preço:
    preço na unidade do item, natureza comparável (estimativa de origem não
    entra), comparabilidade acima do piso, equivalência elegível sem pessoa,
    produto não contradito, apresentação provada e identidade sem conflito.
    `None` = elegível para o universo E da sombra."""
    from .estatistica import PISO_COMPARABILIDADE, _contradita
    from .modelo import NATUREZAS_COMPARAVEIS

    if getattr(referencia, "valor_unitario_normalizado", None) is None:
        return "sem preço na unidade do item"
    if referencia.natureza_valor not in NATUREZAS_COMPARAVEIS:
        return "natureza não comparável"
    if (referencia.apresentacao or {}).get("decisao") in ("revisao", "veto"):
        return "apresentação sem prova"
    if (referencia.identidade or {}).get("conflito"):
        return "conflito de identidade"
    if comparabilidade is not None:
        if comparabilidade.score < PISO_COMPARABILIDADE:
            return "abaixo do piso de comparabilidade"
        classe = getattr(comparabilidade, "classe_equivalencia", None) or \
            (comparabilidade.equivalencia.classe
             if getattr(comparabilidade, "equivalencia", None) else None)
        if classe in ("similar", "incompativel"):
            return f"equivalência {classe}"
    if _contradita(referencia, comparabilidade, texto_item):
        return "produto contradito pelo item"
    return None


def diagnosticar(elegiveis, *, fixadas=(), quantidade_item=None, teto: int = selecao.TETO,
                 texto_item: str = "", composicao_externa: dict | None = None) -> dict:
    """
    `elegiveis`: referências (`Referencia`) ou pares (`Referencia`,
    `Comparabilidade`) que o fluxo oficial recebeu; são COPIADAS e passam
    pelas barreiras técnicas (`motivo_de_inelegibilidade`) ANTES de formar
    E — a sombra compara o algoritmo de seleção, não outro universo.
    `fixadas`: as escolhidas por pessoa (`Referencia` ou dicts com
    `fonte_id`, `id_externo`, `valor_unitario_normalizado`).
    `composicao_externa`: pesos inteiros por fonte, fixados no protocolo
    ANTES de ver preço. Estrato com peso e sem nenhuma observação em E fica
    sem suporte: a inclusão é retida para análise (busca adicional ou
    restrição declarada do alcance), nunca declarada representativa.
    """
    E = []
    percentuais: dict[str, int] = {}
    fora: dict[str, int] = {}
    for elemento in elegiveis:
        r, comp = elemento if isinstance(elemento, tuple) else (elemento, None)
        motivo = motivo_de_inelegibilidade(r, comp, texto_item)
        if motivo:
            fora[motivo] = fora.get(motivo, 0) + 1
            continue
        E.append(copy.deepcopy(r))
        percentuais[chave_canonica(r)] = _percentual(comp)
    humanas: list[tuple[str, Decimal]] = []
    for f in fixadas:
        if isinstance(f, dict):
            valor = f.get("valor_unitario_normalizado")
            if valor in (None, ""):
                continue
            humanas.append((f"{f.get('fonte_id')}:{f.get('id_externo')}", Decimal(str(valor))))
        elif getattr(f, "valor_unitario_normalizado", None) is not None:
            humanas.append((chave_canonica(f), f.valor_unitario_normalizado))
    ids_humanos = {i for i, _ in humanas}
    ordem, fontes, pesos, sem_suporte, por_id, fixadas_em_e, escolha, externa = _selecionar(
        E, quantidade_item, teto, ids_humanos, composicao_externa, percentuais)

    valores_humanos = [v for i, v in humanas if i not in fixadas_em_e]
    novos_ids = [i for i in escolha.ids if i not in ids_humanos]
    valores_b = [por_id[i].valor_unitario_normalizado for i in escolha.ids] + valores_humanos
    valores_e = [r.valor_unitario_normalizado for r in ordem]
    aprovada = cv_abaixo_do_limite(valores_b)
    if not novos_ids:
        decisao = "sem_inclusao_nova"
    elif sem_suporte:
        decisao = "retida_para_analise"
    elif aprovada:
        decisao = "incluir"
    else:
        decisao = "retida_para_analise"
    divergencia = None
    if len(valores_b) and len(valores_e):
        mb = sum(valores_b) / len(valores_b)
        me = sum(valores_e) / len(valores_e)
        divergencia = str(((mb - me) / me).quantize(Decimal("0.0001"))) if me else None
    return {
        "versao": VERSAO,
        "efeito_oficial": False,
        "selecao": escolha.para_registro(),
        "ordem_tecnica": [chave_canonica(r) for r in ordem],
        "fora_de_e": fora,
        "estratos": {"fontes": fontes, "pesos": pesos,
                     "limitacao": ("composição externa fixada" if externa else
                                   "composição de E (sem composição externa fixada)")},
        "sem_suporte": bool(sem_suporte),
        "estratos_sem_suporte": sem_suporte,
        "compradores_sem_prova": sum(1 for r in ordem if _comprador(r) == SEM_COMPRADOR),
        "humanas_preservadas": sorted(ids_humanos),
        "inclusoes_novas": novos_ids,
        "decisao_inclusoes": decisao,
        "cesta": _resumo(valores_b),
        "serie_elegivel": _resumo(valores_e),
        "divergencia_media_b_e": divergencia,
        "confianca_percentual": None,
        "motivo_confianca": "sem validação externa por cesta — confiança numérica indisponível",
    }


def _percentual(comparabilidade) -> int:
    """A nota em pontos inteiros; sem nota, nenhuma referência se destaca."""
    return 0 if comparabilidade is None else comparabilidade.percentual


def _selecionar(E, quantidade_item, teto, ids_humanos, composicao_externa=None,
                percentuais=None):
    """Núcleo compartilhado pelo diagnóstico histórico e pelo caminho oficial."""
    q_item = Decimal(str(quantidade_item)) if quantidade_item not in (None, "") else None

    notas = percentuais or {}
    ordem = sorted(E, key=lambda r: _chave_tecnica(
        r, q_item, notas.get(chave_canonica(r), 0)))
    externa = {str(f): int(p) for f, p in (composicao_externa or {}).items() if int(p) >= 0}
    fontes = sorted({r.fonte.id for r in ordem} | set(externa))
    estrato = {f: i for i, f in enumerate(fontes)}
    compradores = sorted({_comprador(r) for r in ordem})
    grupo = {g: i for i, g in enumerate(compradores)}
    candidatos = [selecao.Candidato(chave_canonica(r), estrato[r.fonte.id],
                                    grupo[_comprador(r)], i)
                  for i, r in enumerate(ordem)]
    pesos = ([externa.get(f, 0) for f in fontes] if externa
             else [sum(1 for r in ordem if r.fonte.id == f) for f in fontes])
    sem_suporte = sorted(f for f, p in externa.items()
                         if p > 0 and not any(r.fonte.id == f for r in ordem))
    por_id = {chave_canonica(r): r for r in ordem}

    # humanas fora de E entram como fixadas de estrato próprio? Não: só
    # contam as que pertencem a E; as demais ocupam vaga do teto.
    fixadas_em_e = ids_humanos & set(por_id)
    vagas_humanas_fora = len(ids_humanos - fixadas_em_e)
    teto_efetivo = max(0, teto - vagas_humanas_fora)
    escolha = selecao.selecionar(candidatos, pesos, fixadas=frozenset(fixadas_em_e),
                                 teto=teto_efetivo) if teto_efetivo else selecao.Selecao(
        [], None, None, None, None, k=0, situacao="completa_por_fixadas",
        motivos=["escolhas humanas ocupam o teto"])

    return ordem, fontes, pesos, sem_suporte, por_id, fixadas_em_e, escolha, externa


def ordenar_oficial(elegiveis, quantidade_item, vagas):
    """Recebe somente elegíveis da triagem. Vagas já descontam escolhas humanas."""
    pares = {chave_canonica(r): (r, comp) for r, comp in elegiveis}
    if len(pares) != len(elegiveis):
        raise ValueError("IDs repetidos após a deduplicação da cesta")
    ordem, _, _, _, _, _, escolha, _ = _selecionar(
        [r for r, _ in elegiveis], quantidade_item, vagas, set(),
        percentuais={k: _percentual(c) for k, (_, c) in pares.items()})
    ids = set(escolha.ids)
    if escolha.situacao == "insuficiente":
        # Amostra parcial vai à barreira de CV e à revisão. Nunca marca
        # o item como completo. O teto já descontou as escolhas humanas.
        ids = {chave_canonica(r) for r in ordem[:vagas]}
    chaves = [chave_canonica(r) for r in ordem]
    return ([pares[k] for k in chaves if k in ids] +
            [pares[k] for k in chaves if k not in ids], len(ids))
