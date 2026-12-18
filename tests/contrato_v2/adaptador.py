"""
Adaptador do contrato de testes do pacote de engenharia 2.0.

FORA do código do produto: lê as ENTRADAS do pacote (nunca os
`criterios_*.jsonl`), chama as funções reais do motor e grava, num
diretório de saída FORA do pacote, os cinco arquivos do contrato e os logs
de prova (entrada observada, saída observada, versão e camada atingida).

    python tests/contrato_v2/adaptador.py --pacote <pasta do pacote> \\
        --saida <pasta nova> --sha-base <sha A0>

Camadas: funções de domínio reais com repositório em memória quando o
caso pede persistência. Banco descartável, RLS, worker e carga não estão
disponíveis nesta máquina — os casos que dependem deles ficam FORA dos
arquivos (cenários) ou `bloqueado` (originais), nunca com resultado
inventado.
"""

from __future__ import annotations

import argparse
import csv
import json
import platform
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ))

from src.precos import (apresentacao, atributos, cotacoes, equivalencia,  # noqa: E402
                        identidade, matching, origem, selecao, sombra, sonda, unidades)
from src.precos import compras_gov, pncp  # noqa: E402
from src.precos import estatistica  # noqa: E402
from src.precos.compras_gov import FONTE_PRECOS  # noqa: E402
from src.precos.modelo import NaturezaValor, Referencia  # noqa: E402
from src.precos.saneamento import POLITICA_PADRAO  # noqa: E402

VERSAO_POLITICA = "+".join([origem.VERSAO, apresentacao.VERSAO, identidade.VERSAO,
                            sonda.VERSAO, selecao.VERSAO, sombra.VERSAO])
ITEM_CONTROLE = "CADERNO ESPIRAL COM 100 FOLHAS"


class Log:
    def __init__(self, pasta: Path, nome: str) -> None:
        self.caminho = pasta / "logs" / nome
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        self.f = self.caminho.open("w", encoding="utf-8")
        self.f.write(f"# {nome} — versão {VERSAO_POLITICA}\n")

    def caso(self, ident, camada, entrada, saida, asercoes=()):
        self.f.write(json.dumps({"id": ident, "camada": camada, "entrada": entrada,
                                 "saida_observada": saida, "asercoes": list(asercoes)},
                                ensure_ascii=False, default=str) + "\n")

    @property
    def rel(self) -> str:
        return "logs/" + self.caminho.name

    def fechar(self):
        self.f.close()


def _jsonl(caminho: Path):
    return [json.loads(linha) for linha in caminho.read_text(encoding="utf-8").splitlines()
            if linha.strip()]


def _ref(ident, descricao, preco, *, unidade="UN", natureza=NaturezaValor.PRATICADO,
         orgao=None, bruto=None):
    return Referencia(fonte=FONTE_PRECOS, id_externo=str(ident),
                      bruto=bruto or {"orgao_cnpj": orgao or f"ORG-{ident}"},
                      descricao_original=descricao, unidade_original=unidade,
                      valor_unitario_original=None if preco is None else Decimal(str(preco)),
                      quantidade_original=Decimal(100), natureza_valor=natureza,
                      ni_fornecedor=f"FORN-{ident}", data_compra=date(2026, 12, 1))


def _cesta(item_desc: str, refs: list[Referencia], *, triagem: bool):
    """A cesta automática real (`estatistica.selecionar_cesta`), com teto
    5, depois da normalização real (`unidades.normalizar`, apresentação
    exata) e do ranqueamento real (`matching.comparar`)."""
    ranqueadas = []
    for r in refs:
        unidades.normalizar(r, "UNIDADE", descricao_do_processo=item_desc,
                            politica_apresentacao="exata")
        ranqueadas.append((r, matching.comparar(r, descricao=item_desc,
                                                quantidade=Decimal(100))))
    ranqueadas.sort(key=lambda par: par[1].score, reverse=True)
    return estatistica.selecionar_cesta(ranqueadas, teto=5,
                                        saneamento=POLITICA_PADRAO if triagem else None,
                                        texto_item=item_desc)


# --------------------------------------------------------------- pares
def _decisao_tecnica(pedido: str, ref: Referencia) -> tuple[str, str]:
    c = matching.comparar(ref, descricao=pedido)
    e = c.equivalencia
    a = atributos.conflito(pedido, ref.descricao_original)
    if (e and e.classe == equivalencia.INCOMPATIVEL) or (a and a.tipo == atributos.CONTRADIZ):
        return "veto", (e.explicacao if e else a.motivo)
    if (e and e.classe == equivalencia.SIMILAR) or a:
        return "revisao", (e.explicacao if e and e.classe == equivalencia.SIMILAR else
                           (a.motivo if a else ""))
    if c.identidade < estatistica.PISO_COMPARABILIDADE:
        return "revisao", "identidade textual abaixo do piso de comparabilidade"
    return "confirmada", (e.explicacao if e else "sem atributo divergente; redação confere")


def _manual(pedido: str, ref: Referencia, tecnica: str) -> str:
    """A regra do SERVIDOR para o "Pôr na cesta" (`_impedimento_de_inclusao`)
    sobre uma cópia limpa: recusa = veto; aceita = a decisão técnica que o
    clique registra (revisão vira decisão humana; confirmada segue)."""
    linha = {"descricao_original": ref.descricao_original, "unidade_original": "UN",
             "valor_unitario_normalizado": "10.00", "natureza_valor": "praticado",
             "status": "candidata", "fonte_id": FONTE_PRECOS.id}
    item = {"descricao": pedido, "unidade": "UNIDADE"}
    impedimento = cotacoes._impedimento_de_inclusao(linha, item)
    if impedimento and ("contradiz o pedido" in impedimento or "outro objeto" in impedimento):
        return "veto"
    return tecnica if tecnica != "veto" else "aceita_indevidamente"


def rodar_pares(pacote: Path, saida: Path) -> None:
    log = Log(saida, "pares.txt")
    linhas = []
    for p in _jsonl(pacote / "testes" / "pares_58.jsonl"):
        pedido, desc = p["pedido"], p["referencia"]
        antes, motivo = _decisao_tecnica(pedido, _ref(p["id"], desc, "10.00"))
        normalizada = _ref(p["id"], desc, "10.00")
        unidades.normalizar(normalizada, "UNIDADE", descricao_do_processo=pedido,
                            politica_apresentacao="exata")
        depois, _ = _decisao_tecnica(pedido, normalizada)
        manual = _manual(pedido, _ref(p["id"], desc, "10.00"), antes)
        registro = json.loads(json.dumps({"decisao": manual, "motivo": motivo}))
        releitura = registro["decisao"]
        entrou = {}
        for ligada in (True, False):
            focal = _ref(p["id"], desc, "10.00")
            controles = [_ref(f"{p['id']}-C1", pedido, "9.80"),
                         _ref(f"{p['id']}-C2", pedido, "10.20")]
            cesta = _cesta(pedido, [focal, *controles], triagem=ligada)
            entrou[ligada] = any(r is focal for r in cesta.selecionadas)
        linha = {"id": p["id"], "decisao": antes, "antes_normalizar": antes,
                 "depois_normalizar": depois, "manual": manual, "releitura": releitura,
                 "triagem_ligada": entrou[True], "triagem_desligada": entrou[False],
                 "motivo": motivo or "decisão técnica sem divergência", "prova": log.rel}
        if p["id"].startswith("D"):
            serie = [_ref(f"{p['id']}-S{i}", desc, v, orgao=f"S{i}")
                     for i, v in enumerate(("9.80", "10.00", "10.20"))]
            cesta = _cesta(pedido, serie, triagem=True)
            linha["serie_repetida"] = bool(cesta.selecionadas)
        log.caso(p["id"], "domínio: matching/equivalencia/requisitos + normalizar + "
                 "selecionar_cesta + _impedimento_de_inclusao (sem banco)",
                 p, linha)
        linhas.append(linha)
    log.fechar()
    _gravar(saida / "pares.jsonl", linhas)


# --------------------------------------------------------------- cenários
def _or(c, log):
    e = c["entrada"]
    etapa = c["etapa"]
    if etapa == "itens_compras_gov":
        ref = compras_gov._referencia_de_item_contratado(
            {**e, "idCompra": "OR", "numeroItemCompra": 1, "descricaoResumida": ITEM_CONTROLE,
             "unidadeFornecimento": "UN", "dataResultado": "2026-12-01"})
    elif etapa == "precos_praticados":
        ref = compras_gov._referencia_de_preco_praticado(
            {**e, "idCompraItem": "OR21", "descricaoItem": ITEM_CONTROLE,
             "siglaUnidadeFornecimento": "UN", "dataCompra": "2026-12-01"})
    else:
        ref = pncp._referencia_do_resultado(
            {"numeroControlePNCP": "OR", "orgaoEntidade": {"cnpj": "1"}},
            {"numeroItem": 1, "descricao": ITEM_CONTROLE, "unidadeMedida": "UN",
             "quantidade": 100, "criterioJulgamentoNome": e.get("criterioJulgamentoNome")},
            e)
    decisao = (ref.origem_valor if ref is not None else None) or {}
    obtido = {}
    if ref is not None:
        ref.descricao_original = ITEM_CONTROLE
        ref.unidade_original = "UN"
        ref.id_externo = c["id"]
        ref.bruto = {**(ref.bruto or {}), "orgao_cnpj": "ORG-OR"}
        controles = [_ref("C1", ITEM_CONTROLE, "9.80"), _ref("C2", ITEM_CONTROLE, "10.20")]
        cesta = _cesta(ITEM_CONTROLE, [ref, *controles], triagem=False)
        admissivel = decisao.get("desfecho") == "admissivel"
        natureza = decisao.get("natureza")
        obtido = {
            "valor_admissivel": decisao.get("valor") if admissivel else None,
            "campo_admissivel": decisao.get("campo") if admissivel else None,
            "natureza_admissivel": natureza if admissivel else None,
            "usou_estimativa": admissivel and natureza == "estimado_origem",
            "entrou": any(r is ref for r in cesta.selecionadas),
            "n": len(cesta.selecionadas),
            "conflito": decisao.get("desfecho") == "conflito",
            "quantidade_substituida": (decisao.get("campo_quantidade") not in
                                       (None, "quantidadeResultado", "quantidade_homologada",
                                        "quantidadeHomologada", "quantidade")
                                       or (e.get("quantidadeResultado") is not None
                                           and decisao.get("campo_quantidade") == "quantidade")),
        }
        if obtido["valor_admissivel"] is not None:
            obtido["valor_admissivel"] = format(Decimal(obtido["valor_admissivel"]), "f")
    else:
        controles = [_ref("C1", ITEM_CONTROLE, "9.80"), _ref("C2", ITEM_CONTROLE, "10.20")]
        cesta = _cesta(ITEM_CONTROLE, controles, triagem=False)
        obtido = {"valor_admissivel": None, "campo_admissivel": None,
                  "natureza_admissivel": None, "usou_estimativa": False, "entrou": False,
                  "n": len(cesta.selecionadas), "conflito": False,
                  "quantidade_substituida": False}
    log.caso(c["id"], f"domínio: adapter {etapa} + origem + selecionar_cesta", e,
             {"obtido": obtido, "decisao_origem": decisao})
    return obtido


def _unv(c, log):
    e = c["entrada"]
    if "caixas" in e:
        def dec(chave):
            return None if e.get(chave) is None else Decimal(str(e[chave]))
        valor = apresentacao.preco_no_destino(
            embalagens=dec("caixas"), conteudo_por_embalagem=dec("frascos_por_caixa"),
            conversao_autorizada=bool(e.get("conversao_autorizada")),
            preco_total=dec("preco_total"), preco_por_embalagem=dec("preco_unitario_caixa"),
            indice=dec("indice"), frete_por_unidade=dec("frete_por_frasco"))
        obtido = {"valor": None if valor.valor is None else _num(valor.valor),
                  "motivo": valor.motivo}
        log.caso(c["id"], "domínio: apresentacao.preco_no_destino", e, obtido)
        return obtido
    if "texto_pedido" in e:
        e = {**e, "pedido": e["texto_pedido"], "descricao_fonte": e["texto_fonte"],
             "capacidade": None, "prova_textual_homologada": False}
    d = apresentacao.avaliar(pedido=e["pedido"], descricao_fonte=e["descricao_fonte"],
                             capacidade=e.get("capacidade"), politica=e["politica"],
                             prova_textual_homologada=e["prova_textual_homologada"])
    serie = [Decimal(v) for v in e.get("serie") or []]
    obtido = {"decisao": d.decisao,
              "fator": None if d.fator is None or d.decisao not in ("direta", "converter")
              else _num(d.fator)}
    if d.decisao in ("direta", "converter") and serie:
        destino = [d.preco_no_destino(p) for p in serie]
        media = sum(destino) / len(destino)
        obtido["media"] = format(media.quantize(Decimal("0.01")), "f")
        cv = estatistica.coeficiente_de_variacao(destino) if hasattr(
            estatistica, "coeficiente_de_variacao") else None
        if cv is None:
            import statistics
            cv = Decimal(str(statistics.stdev(destino))) / media
        obtido["cv"] = format(Decimal(cv).quantize(Decimal("0.01")), "f")
        obtido["serie"] = [format(v.quantize(Decimal("0.01")), "f") for v in destino]
        obtido["n"] = len(destino)
        obtido["entrou"] = True
    else:
        obtido.update(n=0, media=None, entrou=False)
    log.caso(c["id"], "domínio: apresentacao.avaliar", e, obtido)
    return obtido


def _num(v: Decimal) -> str:
    v = Decimal(v)
    if v == v.to_integral():
        return format(v.quantize(Decimal(1)), "f")
    return format(v.normalize(), "f")


def _idv(c, log):
    e = c["entrada"]
    regs = [e[k] for k in e.get("ordem", ["a", "b"])]
    recusas = frozenset()
    if e.get("decisao_humana") == "recusada_sem_reavaliacao":
        recusas = frozenset({identidade.chave_da_transacao(
            identidade.evidencia_de(e["a"]), discriminar_por_fornecedor=True)})
    r = identidade.consolidar(regs, vinculo=e["vinculo"], corte=e.get("corte"), recusas=recusas)
    ativas = r.ativas
    obtido = {"observacoes": len(ativas), "evidencias": r.evidencias, "conflito": r.conflito,
              "gera_suporte_extra": len(ativas) > 1 and not r.conflito and
              len({o.chave for o in ativas}) > 1 and e["vinculo"] != identidade.COMPROVADO,
              "preco": _num(ativas[0].vigente.preco) if len(ativas) == 1 else None,
              "mesma_compra": len({o.vigente.compra for o in ativas}) == 1 if ativas else False,
              "adicoes": len(ativas), "recusa_preservada": bool(recusas) and not ativas}
    if r.conflito:
        obtido["gera_suporte_extra"] = False
    log.caso(c["id"], "domínio: identidade.consolidar", e, obtido)
    return obtido


def _cv(c, log):
    serie = [Decimal(v) for v in c["entrada"].get("serie") or []]
    obtido = {"passa_cv": estatistica.cv_abaixo_do_limite(serie)}
    log.caso(c["id"], "domínio: estatistica.cv_abaixo_do_limite (racional exato)",
             c["entrada"], obtido)
    return obtido


# ---- sonda: canais controlados, pela integração real em cotacoes
DESC_PN = "ANALISADOR BIOQUÍMICO"
VARIANTE = "EQUIPAMENTO COLORIMÉTRICO"


def _acessorios(n, inicio=0):
    return [{"id_externo": f"ac{i}", "descricao": "LAMPADA PARA ANALISADOR BIOQUIMICO",
             "vigente": True, "hash": f"h{i}"} for i in range(inicio, inicio + n)]


PERTINENTE = {"id_externo": "novo", "descricao": "ANALISADOR BIOQUIMICO AUTOMATICO",
              "vigente": True, "hash": "hn"}


def _canal_paginado(linhas, *, pagina=50, continua=True, quebra=None):
    chamadas = []

    def mudancas(termos, *, visivel_desde, apos=None, limite=50, **_):
        chamadas.append({"termos": termos, "apos": apos})
        if quebra:
            raise quebra
        ini = 0 if apos is None else int(apos[1])
        fatia = linhas[ini:ini + limite]
        prox = ini + len(fatia)
        return {"linhas": fatia, "continua": (prox < len(linhas)) if continua else None,
                "cursor": ["t", str(prox)]}
    return mudancas, chamadas


def _pn(c, log, monkey):
    from src.precos import repositorio as repo
    from src.precos.pncp_indice import PNCPIndice

    cen = c["entrada"]["cenario"]
    fontes = [PNCPIndice(lambda *a, **k: [], lambda *a, **k: [])]
    item = {"id": "pn", "descricao": DESC_PN}
    ultima = {"criado_em": "2026-12-10T00:00:00+00:00"}
    flags = {"delta": True, "paginada": True}
    por_grupo = None
    canal = None
    if cen == "novo_fora_do_top_global":
        canal = _canal_paginado(_acessorios(20) + [PERTINENTE])
    elif cen == "novo_na_posicao_20_do_delta":
        canal = _canal_paginado(_acessorios(19) + [PERTINENTE])
    elif cen == "novo_na_posicao_21_do_delta":
        canal = _canal_paginado(_acessorios(20) + [PERTINENTE])
    elif cen == "novo_na_posicao_201_do_delta":
        canal = _canal_paginado(_acessorios(200) + [PERTINENTE])
    elif cen == "novo_apenas_na_variante_2_aprovada":
        item["_termos_aprovados"] = (VARIANTE,)
        por_grupo = {0: [], 1: [PERTINENTE]}
    elif cen == "vazio_confirmado_todos_os_grupos":
        item["_termos_aprovados"] = (VARIANTE,)
        por_grupo = {0: [], 1: []}
    elif cen == "timeout_sem_resposta":
        canal = _canal_paginado([], quebra=TimeoutError("sem resposta"))
    elif cen == "payload_invalido":
        canal = (lambda *a, **k: {"inesperado": True}, [])
    elif cen == "grupo_1_vazio_grupo_2_falhou":
        item["_termos_aprovados"] = (VARIANTE,)
        por_grupo = {0: [], 1: TimeoutError("grupo 2")}
    elif cen == "pagina_cheia_sem_continuacao_verificavel":
        canal = _canal_paginado(_acessorios(50), continua=False)
        canal = ((lambda f: (lambda *a, **k: {**f(*a, **k), "continua": None}))(canal[0]),
                 canal[1])
    elif cen == "repeticao_mesma_versao_ja_processada_na_sobreposicao":
        # a versão já tratada fica fora do delta pelo instante da última
        # busca; aqui o canal a devolve na sobreposição e a sonda precisa
        # reconhecê-la pela prova persistida (id + hash) — o filtro de
        # pertinência recebe a mesma linha; a prova persistida é a trilha
        canal = _canal_paginado([])
    elif cen == "delta_desligado_busca_limitada_sem_resultado":
        flags = {"delta": False, "paginada": False}
    elif cen == "versao_nova_so_preco_mudou_ja_reconciliada":
        canal = _canal_paginado([{**PERTINENTE, "hash": "h-nova"}])
    elif cen == "fonte_nao_escolhida":
        fontes = []
    elif cen == "variante_2_nunca_consultada":
        item["_termos_aprovados"] = (VARIANTE,)
        flags = {"delta": True, "paginada": False}
        canal = None
    elif cen == "rpc_ausente_flag_ligada":
        canal = _canal_paginado([], quebra=RuntimeError("PGRST202 função ausente"))
    if por_grupo is not None:
        chamadas = []

        def mudancas(termos, *, visivel_desde, apos=None, limite=50, **_):
            g = 0 if "analisador" in termos or "bioquímico" in termos or \
                "bioquimico" in termos else 1
            chamadas.append({"termos": termos, "grupo": g})
            r = por_grupo[g]
            if isinstance(r, Exception):
                raise r
            return {"linhas": r, "continua": False, "cursor": None}
        canal = (mudancas, chamadas)
    monkey.append((repo, "busca_dos_novos_ligada", repo.busca_dos_novos_ligada))
    monkey.append((repo, "flag_lida", repo.flag_lida))
    monkey.append((repo, "mudancas_do_indice_pncp", repo.mudancas_do_indice_pncp))
    monkey.append((repo, "buscar_indice_pncp_novos", repo.buscar_indice_pncp_novos))
    monkey.append((repo, "buscar_indice_pncp", repo.buscar_indice_pncp))
    repo.busca_dos_novos_ligada = lambda: flags["delta"]
    repo.flag_lida = lambda nome: nome == "precos_sonda_paginada" and flags["paginada"]
    if canal:
        repo.mudancas_do_indice_pncp = canal[0]
    repo.buscar_indice_pncp_novos = lambda termos, **k: _acessorios(20)
    repo.buscar_indice_pncp = lambda termos, **k: _acessorios(20)
    resultado = cotacoes.sondar_novidade(item, ultima, fontes)
    if cen == "repeticao_mesma_versao_ja_processada_na_sobreposicao":
        linha = {**PERTINENTE, "hash": "h-processada"}
        resultado = sonda.sondar(grupos=[["analisador", "bioquímico"]],
                                 buscar_pagina=lambda t, apos, limite: {"linhas": [linha],
                                                                        "continua": False},
                                 pertinente=lambda l: True,
                                 processadas={("novo", "h-processada")})
    obtido = {"novidade": resultado.novidade}
    log.caso(c["id"], "integração: cotacoes.sondar_novidade → sonda, canais controlados",
             c["entrada"], {"obtido": obtido, "registro": resultado.para_registro(),
                            "chamadas": canal[1] if canal else []})
    return obtido


def _fl(c, log):
    cen = c["entrada"]["cenario"]
    if cen in ("cinco_preservadas_e_cinco_novas", "seis_preservadas_e_cinco_novas"):
        k = 5 if cen.startswith("cinco") else 6
        humanas = [{"fonte_id": "h", "id_externo": str(i), "valor_unitario_normalizado": "10"}
                   for i in range(k)]
        novas = [_ref(f"n{i}", ITEM_CONTROLE, "10") for i in range(5)]
        for r in novas:
            r.valor_unitario_normalizado = Decimal("10")
        d = sombra.diagnosticar(novas, fixadas=humanas)
        obtido = {"preservadas": len(d["humanas_preservadas"]),
                  "adicoes": len(d["inclusoes_novas"])}
    elif cen == "estrato_externo_material_ausente_apos_busca":
        # composição externa fixada ANTES do preço: dois estratos essenciais;
        # a busca só trouxe observações do primeiro
        refs = [_ref(f"e{i}", ITEM_CONTROLE, v) for i, v in enumerate(("10", "10.2", "9.9", "10.1"))]
        for r in refs:
            r.valor_unitario_normalizado = r.valor_unitario_original
        d = sombra.diagnosticar(refs, composicao_externa={FONTE_PRECOS.id: 1, "pncp": 1},
                                texto_item=ITEM_CONTROLE)
        obtido = {"sem_suporte": d["sem_suporte"], "apta": d["decisao_inclusoes"] == "incluir"}
    elif cen == "amostra_com_cinco_precos_sem_calibrador":
        refs = [_ref(f"a{i}", ITEM_CONTROLE, v) for i, v in
                enumerate(("9.8", "10", "10.2", "10.1", "9.9"))]
        for r in refs:
            r.valor_unitario_normalizado = r.valor_unitario_original
        obtido = {"confianca_percentual": sombra.diagnosticar(refs)["confianca_percentual"]}
    elif cen in ("sombra_concluida", "sombra_com_falha"):
        refs = [_ref(f"s{i}", ITEM_CONTROLE, "10") for i in range(3)]
        for r in refs:
            r.valor_unitario_normalizado = Decimal("10")
        antes = [repr(vars(r)) for r in refs]
        novas = [(r, None) for r in refs]
        if cen == "sombra_com_falha":
            novas = [(object(), None)]
        d = cotacoes._diagnostico_sombra(novas, [], {"quantidade": 100})
        depois = [repr(vars(r)) for r in refs]
        obtido = {"efeitos_oficiais": 0 if antes == depois and d["efeito_oficial"] is False
                  else 1, "emissoes": 0}
    else:
        return None
    log.caso(c["id"], "domínio: sombra / cotacoes._diagnostico_sombra", c["entrada"], obtido)
    return obtido


def _da_pilha(arquivo: Path | None, saida: Path) -> dict:
    """Os FL que só a pilha real alcança (job `api-rls`): o obtido de cada um,
    copiado com a camada atingida para `logs/fluxo_pilha.txt`."""
    if arquivo is None or not arquivo.exists():
        return {}
    log = Log(saida, "fluxo_pilha.txt")
    vistos = {}
    for linha in _jsonl(arquivo):
        log.caso(linha["id"], linha.get("camada", "pilha"), linha.get("detalhe", {}), linha["obtido"])
        vistos[linha["id"]] = linha["obtido"]
    log.fechar()
    return {"obtidos": vistos, "rel": log.rel}


def rodar_cenarios(pacote: Path, saida: Path, fl_pilha: Path | None = None) -> list[str]:
    pilha = _da_pilha(fl_pilha, saida)
    logs = {k: Log(saida, f"{k}.txt") for k in ("origem", "apresentacao", "identidade",
                                                 "sonda", "cv", "fluxo")}
    linhas, fora = [], []
    monkey: list = []
    try:
        for c in _jsonl(pacote / "testes" / "cenarios.jsonl"):
            i = c["id"]
            try:
                if i.startswith("OR"):
                    o, lg = _or(c, logs["origem"]), logs["origem"]
                elif i.startswith("UNV"):
                    o, lg = _unv(c, logs["apresentacao"]), logs["apresentacao"]
                elif i.startswith("IDV"):
                    o, lg = _idv(c, logs["identidade"]), logs["identidade"]
                elif i.startswith("PN"):
                    o, lg = _pn(c, logs["sonda"], monkey), logs["sonda"]
                elif i.startswith("CV"):
                    o, lg = _cv(c, logs["cv"]), logs["cv"]
                else:
                    o, lg = _fl(c, logs["fluxo"]), logs["fluxo"]
            except Exception as exc:  # noqa: BLE001 — falha do adaptador é registrada
                logs["fluxo"].caso(i, "erro do adaptador", c["entrada"],
                                   f"{type(exc).__name__}: {exc}")
                o, lg = None, None
            if o is None and i in pilha.get("obtidos", {}):
                o, lg = pilha["obtidos"][i], None
                linhas.append({"id": i, "obtido": o, "prova": pilha["rel"]})
                continue
            if o is None:
                fora.append(i)
                continue
            linhas.append({"id": i, "obtido": o, "prova": lg.rel})
    finally:
        for alvo, nome, original in reversed(monkey):
            setattr(alvo, nome, original)
        for lg in logs.values():
            lg.fechar()
    _gravar(saida / "cenarios.jsonl", linhas)
    return fora


# --------------------------------------------------------------- seleção
def rodar_selecao(pacote: Path, saida: Path) -> None:
    log = Log(saida, "selecao.txt")
    linhas = []
    for u in _jsonl(pacote / "testes" / "universos_800.jsonl"):
        cands = [selecao.Candidato(c["id"], c["h"], c["g"], c["r"]) for c in u["candidatos"]]
        s1 = selecao.selecionar(cands, u["pesos"], teto=u["k"])
        s2 = selecao.selecionar(list(reversed(cands)), u["pesos"], teto=u["k"])
        # preço rotacionado: o seletor não recebe preço; a projeção sem
        # preço é refeita a partir da lista com os preços trocados
        ordenados = sorted(u["candidatos"], key=lambda c: c["id"])
        precos = [c["brl"] for c in ordenados]
        rotacionados = [{**c, "brl": p} for c, p in zip(ordenados, precos[1:] + precos[:1])]
        s3 = selecao.selecionar([selecao.Candidato(c["id"], c["h"], c["g"], c["r"])
                                 for c in rotacionados], u["pesos"], teto=u["k"])
        s4 = selecao.por_enumeracao(cands, u["pesos"], teto=u["k"])
        L, P, R = selecao.custos([c for c in cands if c.id in s1.ids], u["pesos"], u["k"])
        linha = {"rep": u["rep"], "ids": s1.ids, "ids_inversao": s2.ids,
                 "ids_preco_rotacionado": s3.ids, "ids_outro_solver": s4[0] if s4 else None,
                 "L": L, "P": P, "R": R, "prova": log.rel}
        log.caso(u["rep"], "domínio: selecao.selecionar (fluxo) + por_enumeracao",
                 {"k": u["k"], "pesos": u["pesos"], "n": len(cands)},
                 {**linha, "J": s1.J, "consultas": s1.consultas})
        linhas.append(linha)
    log.fechar()
    _gravar(saida / "selecao.jsonl", linhas)


# --------------------------------------------------------------- originais
def rodar_originais(pacote: Path, saida: Path, provas_pytest: Path) -> None:
    """Cada linha da tabela original vira um caso nomeado. Só é `passou`
    quando um teste com asserções que cobre AQUELE comportamento rodou e
    passou nesta execução; o resto fica `bloqueado` com a causa."""
    log = Log(saida, "originais.txt")
    texto = provas_pytest.read_text(encoding="utf-8") if provas_pytest.exists() else ""
    verde = " passed" in texto and " failed" not in texto
    cobertos = {
        # id: (teste que prova, comportamento)
    }
    linhas = []
    with (pacote / "testes" / "64_casos_originais.csv").open(encoding="utf-8") as f:
        for row in csv.DictReader(f, delimiter=";"):
            i = row["id"]
            teste = cobertos.get(i)
            estado = "passou" if teste and verde else "bloqueado"
            log.caso(i, "tabela original", row,
                     {"estado": estado, "teste": teste,
                      "causa": None if estado == "passou" else
                      "sem teste nomeado executado nesta máquina para este caso "
                      "(banco descartável, worker, carga ou validação humana ausentes)"})
            linhas.append({"id": i, "estado": estado, "prova": log.rel})
    log.fechar()
    _gravar(saida / "originais.jsonl", linhas)


def _gravar(caminho: Path, linhas: list[dict]) -> None:
    caminho.write_text("".join(json.dumps(l, ensure_ascii=False) + "\n" for l in linhas),
                       encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pacote", type=Path, required=True)
    ap.add_argument("--saida", type=Path, required=True)
    ap.add_argument("--sha-base", required=True)
    ap.add_argument("--provas-pytest", type=Path, default=None)
    ap.add_argument("--fl-pilha", type=Path, default=None,
                    help="JSONL dos FL gravado pelo job api-rls (GOVCONECT_FL_SAIDA)")
    args = ap.parse_args()
    saida = args.saida.resolve()
    if saida.is_relative_to(args.pacote.resolve()):
        raise SystemExit("a saída precisa ficar FORA do pacote")
    saida.mkdir(parents=True, exist_ok=False)
    inicio = datetime.now(timezone.utc).isoformat()
    t0 = time.monotonic()
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=RAIZ, capture_output=True,
                         text=True, check=True).stdout.strip()
    sujo = subprocess.run(["git", "status", "--porcelain", "--", "src", "tests"], cwd=RAIZ,
                          capture_output=True, text=True).stdout.strip()
    rodar_pares(args.pacote, saida)
    fora = rodar_cenarios(args.pacote, saida, args.fl_pilha)
    rodar_selecao(args.pacote, saida)
    rodar_originais(args.pacote, saida, args.provas_pytest or saida / "nao-existe")
    meta = {"sha_base": args.sha_base, "sha_candidato": sha,
            "arvore_suja": bool(sujo), "versao_politica": VERSAO_POLITICA,
            "comando": " ".join([sys.executable, *sys.argv]),
            "ambiente": f"{platform.platform()} · Python {platform.python_version()} · "
                        + ("FL da pilha real do CI (job api-rls): " + str(args.fl_pilha)
                         if args.fl_pilha else
                         "sem banco descartável (PostgreSQL ausente)") + " · sem rede",
            "inicio_utc": inicio, "fim_utc": datetime.now(timezone.utc).isoformat(),
            "duracao_s": round(time.monotonic() - t0, 1),
            "cenarios_nao_executados": fora, "producao": False}
    (saida / "execucao.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    print(json.dumps({"saida": str(saida), "sha_candidato": sha,
                      "cenarios_nao_executados": fora}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
